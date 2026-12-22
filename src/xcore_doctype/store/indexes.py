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

from sqlalchemy import Index, Table, bindparam, literal, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex
from sqlalchemy.types import JSON

from xcore_doctype.core.builder import Filter
from xcore_doctype.core.schema import DocTypeDef
from xcore_doctype.core.schema.index_def import SYSTEM_INDEXABLE
from xcore_doctype.store.tables import DOCUMENT_TABLE, LIST_INDEX, build_system_tables

DECLARED = "xdx_"
LINKS_INDEX = "ix_xdt_document_links"
# Posés par une version antérieure : l'un dans un ordre que PostgreSQL ne lit pas pour la liste, l'autre jamais lu par aucune requête.
RETIRED = ("ix_xdt_document_list", "ix_xdt_document_data_gin")
_DIALECTS = {"postgresql": postgresql, "sqlite": sqlite}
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


class IndexKeeper:
    """Accorde les index de la base aux DocTypes chargés : pose ceux qui manquent, retire ceux qu'un type CHARGÉ ne déclare plus.

    Les index d'un type absent restent : son plugin est peut-être en panne ou en attente d'un frère, et ses documents sont toujours là.
    `request()` part après chaque chargement ; les demandes rapprochées n'en font qu'une."""

    def __init__(self, db: Any, dialect: str, types: Callable[[], Iterable[DocTypeDef]], logger: Any = None, *, delay: float = 1.0) -> None:
        self._db, self._dialect, self._types, self._log, self._delay = db, dialect, types, logger, delay
        self._task: asyncio.Task[None] | None = None
        self._again = False

    def request(self) -> None:
        if self._task is not None and not self._task.done():
            self._again = True
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            return  # hors boucle (outil en ligne de commande, test synchrone) : pas de base à accorder

    async def settled(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.wait([self._task])

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait([self._task])

    async def _run(self) -> None:
        while True:
            self._again = False
            await asyncio.sleep(self._delay)
            if self._again:
                continue
            try:
                await self.apply()
            except Exception as error:
                self._warn("document indexes not checked", error)
            if not self._again:
                return

    async def apply(self) -> tuple[list[str], list[str]]:
        """Rend `(posés, retirés)`. Une transaction par index : la base ne reste pas verrouillée le temps de tous, un refus n'annule que le sien."""
        table = build_system_tables().documents  # à part : un `Index` s'attache à sa table, il entrerait dans les métadonnées du moteur
        types = [d for d in self._types() if not d.istable and d.source is None]
        wanted = self._engine_indexes(table)
        for defn in types:
            wanted |= declared(table, defn, self._dialect)
        have = await self._existing()
        owned = tuple(owner_prefix(d.name) for d in types)
        created = [n for n, ddl in wanted.items() if n not in have and await self._execute(n, ddl)]
        replaced = LIST_INDEX in have or LIST_INDEX in created  # l'ancien index de la liste ne part qu'une fois le nouveau en place
        stale = [n for n in have if n not in wanted and (n.startswith(owned) or (n in RETIRED and replaced))]
        dropped = [n for n in stale if await self._execute(n, f"DROP INDEX IF EXISTS {n}")]
        # Sans statistiques sur ces expressions, la base ne sait pas qu'un index est sélectif. PostgreSQL les tient ensuite à jour lui-même ;
        # SQLite ne le fait jamais : on les refait à chaque passage, sur un échantillon (moins d'une milliseconde).
        if self._dialect == "sqlite":
            await self._execute(DOCUMENT_TABLE, "PRAGMA analysis_limit = 400", f"ANALYZE {DOCUMENT_TABLE}")
        elif created:
            await self._execute(DOCUMENT_TABLE, f"ANALYZE {DOCUMENT_TABLE}")
        if (created or dropped) and self._log is not None:
            self._log.info("document indexes updated", created=created, dropped=dropped)
        return created, dropped

    def _engine_indexes(self, table: Table) -> dict[str, str]:
        recent = next(i for i in table.indexes if i.name == LIST_INDEX)
        out = {LIST_INDEX: str(CreateIndex(recent, if_not_exists=True).compile(dialect=_DIALECTS[self._dialect].dialect()))}
        if self._dialect == "postgresql":
            # « Qui cite ce document ? », jusque dans les lignes des tables (`_points_to`) : la contenance JSONB. SQLite n'a pas d'équivalent.
            out[LINKS_INDEX] = f"CREATE INDEX IF NOT EXISTS {LINKS_INDEX} ON {DOCUMENT_TABLE} USING gin (data jsonb_path_ops)"
        return out

    async def _existing(self) -> set[str]:
        query = (
            "SELECT indexname FROM pg_indexes WHERE tablename = :t AND schemaname = current_schema()"
            if self._dialect == "postgresql"
            else "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"
        )
        async with self._db.session() as session:
            return set((await session.execute(text(query), {"t": DOCUMENT_TABLE})).scalars())

    async def _execute(self, name: str, *statements: str) -> bool:
        try:
            async with self._db.session() as session:
                if self._dialect == "postgresql":
                    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})
                    # Poser un index attend les écritures en cours, et les suivantes attendent derrière lui : plutôt renoncer que figer la saisie.
                    await session.execute(text("SET LOCAL lock_timeout = '10s'"))
                connection = await session.connection()
                for statement in statements:
                    await connection.exec_driver_sql(statement)
            return True
        except Exception as error:
            self._warn("document index not updated", error, index=name)
            return False

    def _warn(self, message: str, error: Exception, **fields: Any) -> None:
        if self._log is not None:
            self._log.warning(message, error=f"{type(error).__name__}: {str(error)[:300]}", **fields)
