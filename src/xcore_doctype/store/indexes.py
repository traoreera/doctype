"""Les index de la table des documents : ce que les DocTypes déclarent (`indexes:`), et ceux dont le moteur se sert pour tous.

Un champ vit dans `data` (JSON). Une base ne se sert d'un index sur une EXPRESSION que si l'instruction porte exactement cette expression,
chemin écrit en toutes lettres : un chemin passé en paramètre lié n'est pas reconnu. `field_node` et `is_doctype` écrivent donc le champ et
le type en littéral, pour les seuls champs déclarés ; `Query` et la création des index passent par elles, elles ne peuvent pas diverger.

Rien ici ne décide d'une réponse : un index absent, en retard ou refusé par la base rend une lecture lente, jamais fausse. C'est pourquoi il se
pose en tâche de fond, sans catalogue ni verrou d'application, et qu'un échec se journalise sans rien arrêter.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import Index, Table, bindparam, literal, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex
from sqlalchemy.types import JSON

from xcore_doctype.core.builder import Filter
from xcore_doctype.core.schema import DocTypeDef
from xcore_doctype.core.schema.index_def import SYSTEM_INDEXABLE
from xcore_doctype.store.tables import DOCUMENT_TABLE, LIST_INDEX, TENANT_DOCTYPE, build_system_tables

DECLARED = "xdx_"
LINKS_INDEX = "ix_xdt_document_links"
# Posés par une version antérieure : l'un dans un ordre que PostgreSQL ne lit pas pour la liste, l'autre jamais lu par aucune requête.
RETIRED = ("ix_xdt_document_list", "ix_xdt_document_data_gin")
_DIALECTS = {"postgresql": postgresql, "sqlite": sqlite}
_BUSY = ("locknotavailable", "deadlock", "database is locked", "database table is locked")
MAX_RETRY = 3600.0
STATISTICS_EVERY = 3600.0  # SQLite ne refait jamais ses statistiques lui-même
YIELD = 0.25
_LOCK = 7_318_204_511  # un seul processus pose des index à la fois (PostgreSQL)


def is_doctype(table: Any, defn: DocTypeDef) -> Any:
    """`doctype = …` : en littéral pour un type qui a des index, partiels sur cette condition."""
    return table.c.doctype == (literal(defn.name, literal_execute=True) if defn.indexes else defn.name)


def picks_by_index(defn: DocTypeDef, filters: Mapping[str, Any]) -> bool:
    """Un filtre fixe-t-il le PREMIER champ d'un index déclaré (une valeur, ou une liste de valeurs) ?"""
    fixed = {f for f, v in filters.items() if v is not None and (not isinstance(v, Filter) or v.op in ("=", "in"))}
    return any(fields[0] in fixed for fields in defn.indexes)


def citing_type(table: Any, doctype: str, dialect: str) -> Any:
    """`doctype = …` pour chercher QUI CITE un document, sans la définition du type citant : en littéral sous SQLite, où ses index déclarés
    servent cette recherche ; lié sous PostgreSQL, où l'index des liens la sert pour tous les types."""
    return table.c.doctype == (literal(doctype, literal_execute=True) if dialect == "sqlite" else doctype)


def field_node(table: Any, defn: DocTypeDef, fieldname: str) -> Any:
    """Le champ dans `data` : son chemin en littéral s'il est indexé (le nom vient de la définition, `[a-z0-9_]` seulement)."""
    return table.c.data[literal_path(fieldname) if any(fieldname in fields for fields in defn.indexes) else fieldname]


def literal_path(fieldname: str) -> Any:
    return bindparam(None, fieldname, type_=JSON.JSONStrIndexType(), literal_execute=True)


def _mark(text_: str) -> str:
    return hashlib.sha256(text_.encode()).hexdigest()[:10]


def owner_prefix(doctype: str) -> str:
    return f"{DECLARED}{_mark(doctype)}_"


def declared(table: Table, defn: DocTypeDef, dialect: str) -> dict[str, str]:
    """Nom et instruction de création de chaque index déclaré. Le nom porte l'empreinte de l'instruction : une déclaration qui change est un AUTRE
    index, l'ancien se retire."""
    out = {}
    for fields in defn.indexes:
        columns = [table.c[f] if f in SYSTEM_INDEXABLE else table.c.data[f].as_string() for f in fields]
        if dialect == "sqlite":
            # À égalité de champs fixés, et sans statistiques (une base neuve), SQLite prend l'index qui rend déjà l'ordre : la clé primaire,
            # donc TOUT le type, pour deux écritures d'une pièce lues par nom. Avec le nom à la fin, le nôtre rend cet ordre aussi.
            columns.append(table.c.name)
        where = table.c.doctype == defn.name
        index = Index("xdx", table.c.tenant_id, *columns, postgresql_where=where, sqlite_where=where)
        ddl = str(CreateIndex(index, if_not_exists=True).compile(dialect=_DIALECTS[dialect].dialect()))
        name = f"{owner_prefix(defn.name)}{_mark(ddl)}_{'_'.join(fields)}"[:63]
        out[name] = ddl.replace(" xdx ON ", f" {name} ON ", 1)
    return out


async def document_indexes(session: Any) -> set[str]:
    """Les index de la table des documents, dans le schéma où elle est VRAIMENT (pas forcément le premier du `search_path`)."""
    query = (
        "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE i.indrelid = to_regclass(:t)"
        if session.get_bind().dialect.name == "postgresql"
        else "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"
    )
    return set((await session.execute(text(query), {"t": DOCUMENT_TABLE})).scalars())


async def drop_declared(session: Any, doctypes: Iterable[str]) -> list[str]:
    """Retire, dans CETTE transaction, les index déclarés de ces types : pour une reprise de données que l'un d'eux refuse. Le gardien les repose."""
    prefixes = tuple({owner_prefix(d) for d in doctypes})
    names = sorted(n for n in await document_indexes(session) if n.startswith(prefixes))
    for name in names:
        await session.execute(text(f"DROP INDEX IF EXISTS {name}"))
    return names


class IndexKeeper:
    """Accorde les index de la base aux DocTypes chargés : pose ceux qui manquent, retire ceux qu'un type CHARGÉ ne déclare plus.

    Les index d'un type absent restent : son plugin est peut-être en panne ou en attente d'un frère, et ses documents sont toujours là.
    Sauf si une organisation a repris ce nom pour un type à elle : ses valeurs n'ont pas à tenir dans l'index d'un autre.
    `request()` part après chaque chargement ; les demandes rapprochées n'en font qu'une. Sous RLS, PostgreSQL ne lit aucun index sur du JSON :
    on n'en pose pas, et on retire ceux d'avant."""

    def __init__(
        self, db: Any, dialect: str, types: Callable[[], Iterable[DocTypeDef]], logger: Any = None, *,
        rls: bool = False, delay: float = 1.0, retry: float = 30.0, hold: float = 0.0,
    ) -> None:  # fmt: skip
        self._db, self._dialect, self._types, self._log, self._rls, self._delay, self._retry = db, dialect, types, logger, rls, delay, retry
        self._task: asyncio.Task[None] | None = None
        self._asked = asyncio.Event()
        self._closed = False
        self._hold, self._booted = hold, not hold
        self._statistics: asyncio.Task[None] | None = None
        self._unfinished = False

    def request(self) -> None:
        self._asked.set()
        if self._closed or (self._task is not None and not self._task.done()):
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            return  # hors boucle (outil en ligne de commande, test synchrone) : pas de base à accorder

    async def booted(self, _event: Any = None) -> None:
        """L'hôte a fini de charger ses plugins (`xcore.plugins.booted`)."""
        self._booted = True
        self._asked.set()

    async def settled(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.wait([self._task])

    async def close(self) -> None:
        self._closed = True
        for task in (self._task, self._statistics):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait([task])

    async def _run(self) -> None:
        # Pendant le démarrage, d'autres plugins migrent LEURS tables : un index en cours de pose tient la base (SQLite n'a qu'un écrivain), leur
        # migration renonce et ils ne se chargent pas. On attend que l'hôte ait fini ; au rechargement de ce seul plugin, rien ne l'annonce : le calme.
        while not self._booted:
            self._asked.clear()
            try:
                await asyncio.wait_for(self._asked.wait(), self._hold)
            except TimeoutError:
                self._booted = True
        tries = 0
        while True:
            self._asked.clear()
            await asyncio.sleep(self._delay)
            if self._asked.is_set():
                continue
            self._unfinished = True
            try:
                await self.apply()
            except Exception as error:
                self._warn("document indexes not checked", error)
            if self._asked.is_set():
                continue
            if not self._unfinished:
                if self._dialect == "sqlite" and self._statistics is None:
                    self._statistics = asyncio.get_running_loop().create_task(self._keep_statistics())
                return
            # Un index à RETIRER qui reste peut faire refuser une valeur désormais permise : on y revient, de plus en plus rarement.
            try:
                await asyncio.wait_for(self._asked.wait(), min(self._retry * 2**tries, MAX_RETRY))
                tries = 0
            except TimeoutError:
                tries += 1

    async def apply(self) -> tuple[list[str], list[str]]:
        """Rend `(posés, retirés)`. Une transaction par index : la base ne reste pas verrouillée le temps de tous, un refus n'annule que le sien."""
        table = build_system_tables().documents  # à part : un `Index` s'attache à sa table, il entrerait dans les métadonnées du moteur
        types = [d for d in self._types() if not d.istable and d.source is None]
        wanted = self._engine_indexes(table)
        for defn in () if self._rls else types:
            wanted |= declared(table, defn, self._dialect)
        have = await self._existing()
        self._unfinished = False
        owned = (DECLARED,) if self._rls else tuple(owner_prefix(n) for n in {d.name for d in types} | await self._organisations_own())
        created = [n for n, ddl in wanted.items() if n not in have and await self._execute(n, ddl)]
        replaced = LIST_INDEX in have or LIST_INDEX in created  # l'ancien index de la liste ne part qu'une fois le nouveau en place
        gone = (*RETIRED, LINKS_INDEX) if self._rls else RETIRED
        stale = [n for n in have if n not in wanted and (n.startswith(owned) or (n in gone and replaced))]
        dropped = [n for n in stale if await self._execute(n, f"DROP INDEX IF EXISTS {n}")]
        # Sans statistiques sur ces expressions, la base ne sait pas qu'un index est sélectif. PostgreSQL les tient ensuite à jour lui-même.
        if self._dialect == "sqlite":
            await self._analyze()
        elif created:
            await self._execute(DOCUMENT_TABLE, f"ANALYZE {DOCUMENT_TABLE}")
        if (created or dropped) and self._log is not None:
            self._log.info("document indexes updated", created=created, dropped=dropped)
        return created, dropped

    async def _analyze(self) -> None:
        await self._execute(DOCUMENT_TABLE, "PRAGMA analysis_limit = 400", f"ANALYZE {DOCUMENT_TABLE}")  # un échantillon : une milliseconde

    async def _keep_statistics(self) -> None:
        """Une base neuve se remplit sans que le serveur redémarre : des statistiques prises sur une table vide font préférer tout le type."""
        while True:
            await asyncio.sleep(STATISTICS_EVERY)
            await self._analyze()

    def _engine_indexes(self, table: Table) -> dict[str, str]:
        recent = next(i for i in table.indexes if i.name == LIST_INDEX)
        out = {LIST_INDEX: str(CreateIndex(recent, if_not_exists=True).compile(dialect=_DIALECTS[self._dialect].dialect()))}
        if self._dialect == "postgresql" and not self._rls:
            # « Qui cite ce document ? », jusque dans les lignes des tables (`_points_to`) : la contenance JSONB. SQLite n'a pas d'équivalent.
            out[LINKS_INDEX] = f"CREATE INDEX IF NOT EXISTS {LINKS_INDEX} ON {DOCUMENT_TABLE} USING gin (data jsonb_path_ops)"
        return out

    async def _organisations_own(self) -> set[str]:
        """Les noms des types qu'une organisation a créés à l'écran, toutes organisations confondues : des noms, aucune donnée."""
        t = build_system_tables().overrides
        async with self._db.session() as session:
            return set((await session.execute(select(t.c.target).where(t.c.kind == TENANT_DOCTYPE).distinct())).scalars())

    async def _existing(self) -> set[str]:
        async with self._db.session() as session:
            return await document_indexes(session)

    async def _execute(self, name: str, *statements: str) -> bool:
        try:
            async with self._db.session() as session:
                if self._dialect == "postgresql":
                    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})
                    # Tout ce qui arrive attend DERRIÈRE une instruction qui attend son verrou : les écritures derrière une pose, et jusqu'aux
                    # lectures derrière un retrait, qu'une longue lecture suffit à retenir. On renonce donc vite, et on revient plus tard.
                    wait = "300ms" if statements[0].startswith("DROP") else "2s"
                    await session.execute(text(f"SET LOCAL lock_timeout = '{wait}'"))
                connection = await session.connection()
                for statement in statements:
                    await connection.exec_driver_sql(statement)
            if self._dialect == "sqlite" and statements[0].startswith("CREATE"):
                await asyncio.sleep(YIELD)  # un écrivain qui attend la base n'y revient que tous les dixièmes de seconde : lui laisser son tour
            return True
        except Exception as error:
            # Un refus de la base sur la CRÉATION se répéterait à l'identique, au prix d'une construction à chaque essai ; un verrou, non.
            if statements[0].startswith("DROP") or any(sign in str(error).lower() for sign in _BUSY):
                self._unfinished = True
            self._warn("document index not updated", error, index=name)
            return False

    def _warn(self, message: str, error: Exception, **fields: Any) -> None:
        if self._log is not None:
            self._log.warning(message, error=f"{type(error).__name__}: {str(error)[:300]}", **fields)
