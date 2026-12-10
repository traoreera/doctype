"""Couche de requêtes unique (D3, annexe A). Aucune requête ne se construit ailleurs.

Règles (process/doctype.md, annexe A) :
- le seul constructeur est `Query(session, ctx, tables)` ; le tenant vient de `ctx`, jamais d'un argument ;
- toute instruction passe par `_scope()`, qui impose `tenant_id` et le périmètre de permission (`Scope`) ;
- `scope` est un paramètre OBLIGATOIRE des lectures, mises à jour et suppressions : l'oublier est une
  erreur, jamais un accès sans restriction (`Scope.everything(...)` est explicite) ;
- tout opérateur propre à un dialecte reste ici.

Chaque méthode publique doit avoir un scénario dans `tests/unit/test_query_leak.py`
(le test échoue si une méthode publique n'est pas couverte).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Collection, Mapping, Sequence

from sqlalchemy import JSON, Integer, SmallInteger, String, and_, case, cast, column, delete, exists, false, func, insert, literal, literal_column, null, or_, select, true, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from xcore_doctype.features.aggregation import BUCKET_WIDTH, SYSTEM_CATEGORIES, SYSTEM_TIMES, Group, Metric
from xcore_doctype.core.builder import FILTER_OPS, SYSTEM_FILTERS, Filter, RowFilter
from xcore_doctype.core.decimals import MAX_DIGITS
from xcore_doctype.security.context import RequestContext
from xcore_doctype.store.tables import SystemTables
from xcore_doctype.core.errors import AlreadyExists, DocumentLocked, InvalidDocStatus, NotFound, ValidationFailed, VersionConflict
from xcore_doctype.features.files.files import ATTACHMENT_FIELD
from xcore_doctype.security.permissions import USER_PERMISSION, Facts, Scope
from xcore_doctype.core.schema import DECIMAL_TYPES, DocTypeDef
from xcore_doctype.features.tags import TAG_FILTER
from xcore_doctype.core.versions import KEPT_ACTIONS

# Colonnes système triables. Les champs d'un DocType s'y ajoutent, jamais l'inverse
# (leurs noms réservés interdisent toute collision, voir schema.RESERVED_FIELDNAMES).
SYSTEM_SORTABLE = ("name", "creation", "modified", "owner", "docstatus", "workflow_state")

# États d'un document soumettable (colonne `docstatus`).
DRAFT, SUBMITTED, CANCELLED = 0, 1, 2
STATUS_WORDS = {DRAFT: "un brouillon", SUBMITTED: "soumis", CANCELLED: "annulé"}


class UniqueViolation(Exception):
    """Une valeur `unique` est déjà portée par un autre document : `field` dit lequel de ses champs."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def _typed(ftype: str, value: Any) -> Any:
    """Un filtre Decimal arrive en chaîne canonique (la forme stockée) mais se compare en NUMERIC : il faut un `Decimal` à lier."""
    if ftype not in DECIMAL_TYPES or value is None:
        return value
    if isinstance(value, Filter):
        operand = [Decimal(v) for v in value.value] if value.op == "in" else Decimal(value.value)
        return Filter(value.op, operand)
    return Decimal(value)


def _utc(dt: datetime) -> datetime:
    # SQLite restitue des datetimes naïfs : on les relit comme de l'UTC.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class StoredDoc:
    doctype: str
    name: str
    data: dict[str, Any]
    owner: str
    creation: datetime
    modified: datetime
    version: int
    docstatus: int = DRAFT
    amended_from: str | None = None
    workflow_state: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "doctype": self.doctype,
            "name": self.name,
            "owner": self.owner,
            "creation": self.creation.isoformat(),
            "modified": self.modified.isoformat(),
            "version": self.version,
            "docstatus": self.docstatus,
            "amended_from": self.amended_from,
            **({"workflow_state": self.workflow_state} if self.workflow_state is not None else {}),
            "data": self.data,
        }


# Ce sur quoi l'écran « Fichiers » trie : la date de dépôt, le nom, la taille (le nom suit la collation de chaque base, comme tout tri de texte).
FILE_SORTABLE = ("creation", "filename", "size")
# Termes d'une UNION ALL par instruction composée (`Query._union`) : sous la limite de SQLite (500), quel que soit le nombre de places à fichiers.
UNION_CHUNK = 200


@dataclass(frozen=True, slots=True)
class FileCiters:
    """Où l'appelant peut voir des fichiers dans UN DocType (`Query.cited_files`) : ses champs Image/Attach et ses pièces jointes, jugés sur le
    document qui les cite. `read` / `write` : les périmètres de l'appelant sur ce type (`write` ne sert qu'à dire s'il pourra les détacher).
    Un DocType VIRTUEL (ses documents ne sont pas dans `xdt_document`) donne à la place les noms des documents que sa source lui laisse lire (`names`) et
    écrire (`writable`)."""

    doctype: str
    read: Scope
    write: Scope
    fields: tuple[str, ...] = ()
    attachments: bool = True
    names: frozenset[str] | None = None
    writable: frozenset[str] = frozenset()


class Query:
    def __init__(self, session: AsyncSession, ctx: RequestContext, tables: SystemTables) -> None:
        if not isinstance(ctx, RequestContext):
            raise TypeError("Query exige un RequestContext")
        self._session = session
        self._tenant = ctx.tenant_id
        self._owner = ctx.owner_id
        self._t = tables.documents
        self._naming = tables.naming
        self._versions = tables.versions
        self._files = tables.files
        self._views = tables.saved_views
        self._overrides = tables.overrides
        self._comments = tables.comments
        self._assignments = tables.assignments
        self._attachments = tables.attachments
        self._uniques = tables.uniques
        self._tags = tables.tags
        self._shares = tables.shares
        self._trash = tables.trash
        # Les types dont CETTE transaction a écrit un document (création, modification). Le service s'en sert APRÈS le commit pour
        # noter la présence de l'organisation (presence.py) : rien n'est noté pour une écriture annulée.
        self.touched: set[str] = set()
        # Les cibles des permissions utilisateur de chaque utilisateur que cette transaction a jugé : `(allow, applies_to ou "")`, lues UNE
        # fois (`_know_restrictions`). `_restriction_conds` ne bâtit la clause que pour elles : sans ce savoir, chaque instruction portait deux
        # sous-requêtes par champ Lien du type, même pour qui n'a aucune restriction — la plupart des utilisateurs.
        self._restrictions: dict[str, frozenset[tuple[str, str]]] = {}

    # ── Lecture ───────────────────────────────────────────────
    async def get(self, doctype: str, name: str, *, scope: Scope, lock: bool = False) -> StoredDoc | None:
        """`lock` : `SELECT … FOR UPDATE`, la ligne est à nous jusqu'au commit (PostgreSQL ; voir `begin_exclusive` pour SQLite).

        Un lecteur qui va écrire d'après ce qu'il lit (le solde d'un stock) verrouille : une lecture simple laisserait deux
        transactions partir de la même valeur. READ COMMITTED : celle qui attend relit la valeur validée par l'autre.
        """
        await self._know_restrictions(scope)
        stmt = select(self._t).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.name == name, scope=scope)
        )
        if lock:
            stmt = stmt.with_for_update()
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return self._doc(row) if row is not None else None

    async def list(
        self,
        defn: DocTypeDef,
        *,
        filters: Mapping[str, Any],
        order_by: str,
        descending: bool,
        limit: int,
        offset: int,
        scope: Scope,
        lock: bool = False,
    ) -> tuple[list[StoredDoc], int]:
        """Une PAGE et le nombre de documents qui répondent aux filtres (la liste du Desk). `filters` : déjà validés par type (voir
        `CompiledDocType.coerce_filter`). `lock` : `FOR UPDATE` sur les lignes de la page (PostgreSQL).

        Lire tout un type page après page coûte le carré de sa taille : chaque page recompte tout et relit ce qui la précède (OFFSET). Qui
        veut TOUT ce qui répond lit `find`, en une passe.
        """
        docs = await self.find(defn, filters=filters, order_by=order_by, descending=descending, limit=limit, offset=offset, scope=scope, lock=lock)
        total = select(func.count()).select_from(self._t).where(self._scope(*self._filter_conds(defn, filters), scope=scope))
        return docs, (await self._session.execute(total)).scalar_one()

    async def find(
        self,
        defn: DocTypeDef,
        *,
        filters: Mapping[str, Any],
        order_by: str,
        descending: bool,
        limit: int,
        scope: Scope,
        offset: int = 0,
        lock: bool = False,
    ) -> list[StoredDoc]:
        """Les documents qui répondent aux filtres, dans l'ordre demandé, au plus `limit` : UNE instruction, sans compte (`tx.find`, et la
        lecture en une passe des plugins, `DocumentService.find`). `lock` : `FOR UPDATE` sur les lignes lues (PostgreSQL) — un hook qui lit
        puis écrit d'après ce qu'il a lu.
        """
        await self._know_restrictions(scope)
        conds = self._filter_conds(defn, filters)
        sort = self._sort_expr(defn, order_by)
        sort = sort.desc().nulls_last() if descending else sort.asc().nulls_last()
        stmt = (
            select(self._t)
            .where(self._scope(*conds, scope=scope))
            # `name` départage les ex æquo : sans lui la pagination peut dupliquer ou perdre des lignes.
            .order_by(sort, self._t.c.name.asc())
            .limit(limit)
        )
        if offset:
            stmt = stmt.offset(offset)
        if lock:
            stmt = stmt.with_for_update()
        return [self._doc(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def field_values(self, defn: DocTypeDef, fieldname: str, *, filters: Mapping[str, Any], scope: Scope) -> list[Any]:
        """Les valeurs BRUTES d'un champ (le JSON stocké, une chaîne décimale pour un Decimal) des documents qui répondent aux filtres.

        Pour une somme EXACTE faite par l'appelant en `decimal.Decimal` (`tx.sum`) : le SUM du SQL passe par un double sous SQLite,
        où 0,1 + 0,2 ne fait pas 0,3 — inacceptable pour de l'argent. Le champ a été validé contre la définition avant d'arriver ici.
        """
        await self._know_restrictions(scope)
        conds = self._filter_conds(defn, filters)
        stmt = select(self._t.c.data[fieldname].as_string()).where(self._scope(*conds, scope=scope))
        return [r[0] for r in (await self._session.execute(stmt)).all()]

    async def grouped_values(
        self, defn: DocTypeDef, fieldname: str, by: str, *, filters: Mapping[str, Any], scope: Scope,
    ) -> list[tuple[Any, Any]]:
        """Les paires (clé, valeur BRUTE) des documents qui répondent aux filtres : la valeur du champ `by` (une chaîne JSON, lue de la
        même façon sur les deux bases ; `None` quand le document n'en a pas) et celle de `fieldname` (le JSON stocké, une chaîne
        décimale pour un Decimal).

        Pour une somme exacte REGROUPÉE faite par l'appelant en `decimal.Decimal` (`tx.sum(…, by=)`) : une seule lecture rend le total
        de chaque clé — le solde de chaque compte d'un grand livre. Pas de GROUP BY ni de SUM en SQL : sous SQLite, le SUM passe par
        un double. Les champs ont été validés contre la définition avant d'arriver ici."""
        await self._know_restrictions(scope)
        conds = self._filter_conds(defn, filters)
        stmt = select(self._t.c.data[by].as_string(), self._t.c.data[fieldname].as_string()).where(self._scope(*conds, scope=scope))
        return [(r[0], r[1]) for r in (await self._session.execute(stmt)).all()]

    async def aggregate(
        self,
        defn: DocTypeDef,
        *,
        filters: Mapping[str, Any],
        group: Group | None,
        metrics: Sequence[Metric],
        keys: Sequence[str] | None,
        limit: int,
        scope: Scope,
    ) -> tuple[list[tuple[Any, ...]], bool]:
        """Compte ou additionne les documents du périmètre `scope`, regroupés ou non. Retourne `(lignes, tronqué)`.

        Une ligne est `(clé, *mesures)` avec un regroupement, `(*mesures)` sans. `keys` : la fenêtre de temps (ses clés bornent un
        regroupement par date, voir `aggregation.window`). Les filtres sont ceux de la liste. Le périmètre de lecture de l'appelant
        s'applique comme à la liste : on ne compte que ce qu'il pourrait ouvrir.

        Un regroupement par date lit la clé comme une chaîne (`2026-10`) : la même expression sert au SELECT, au GROUP BY, au WHERE et
        au tri, c'est ce qui permet à PostgreSQL de reconnaître le groupe (des paramètres liés différents n'y seraient pas égaux).
        """
        await self._know_restrictions(scope)
        conds = self._filter_conds(defn, filters)
        cols = [self._metric_expr(defn, m) for m in metrics]
        if group is None:
            stmt = select(*cols).where(self._scope(*conds, scope=scope))
            row = (await self._session.execute(stmt)).one()
            return [tuple(row)], False

        key = self._group_expr(defn, group)
        if group.is_time:
            conds.append(key.is_not(None))  # un document sans date n'a pas de place sur une ligne de temps
            if keys:
                conds.append(key.between(keys[0], keys[-1]))
        stmt = select(key, *cols).where(self._scope(*conds, scope=scope)).group_by(key)
        if group.is_time:
            stmt = stmt.order_by(key.desc())  # tronquer garde les périodes les plus récentes
        else:
            stmt = stmt.order_by(cols[0].desc().nulls_last(), key.asc().nulls_last())  # les plus gros groupes d'abord
        rows = [tuple(r) for r in (await self._session.execute(stmt.limit(limit + 1))).all()]
        return rows[:limit], len(rows) > limit

    async def search(self, defn: DocTypeDef, q: str, *, limit: int, scope: Scope, docstatus: Collection[int] | None = None, filters: Mapping[str, Any] | None = None) -> list[StoredDoc]:
        """Documents dont le nom ou le `title_field` CONTIENT `q` (sans casse), pour l'autocomplétion d'un champ Link.

        `filters` : déjà validés par type (comme pour `list`), par exemple les `link_filters` du champ qu'on complète (D29).
        `filters` are validated Link filters; `docstatus` limits the target states accepted by the Link.
        """
        await self._know_restrictions(scope)
        pattern = "%" + self._like_escape(q) + "%"
        match = [self._t.c.name.ilike(pattern, escape="\\")]
        order: list[Any] = []
        if defn.title_field is not None:
            title = self._json_expr(defn, defn.title_field)
            match.append(title.ilike(pattern, escape="\\"))
            order.append(title.asc().nulls_last())
        states = [self._t.c.docstatus.in_(sorted(docstatus))] if docstatus is not None else []
        stmt = (
            select(self._t)
            .where(self._scope(self._t.c.doctype == defn.name, or_(*match), *states, *self._filter_conds(defn, filters or {}), scope=scope))
            .order_by(*order, self._t.c.name.asc())
            .limit(limit)
        )
        return [self._doc(r) for r in (await self._session.execute(stmt)).mappings().all()]

    # ── Écriture ──────────────────────────────────────────────
    async def insert(
        self, doctype: str, name: str, data: dict[str, Any], *, amended_from: str | None = None, workflow_state: str | None = None,
        owner: str | None = None,
    ) -> StoredDoc:
        """`owner` : un propriétaire IMPOSÉ — seulement la restauration d'un document de la corbeille, qui le rend à qui il était."""
        values = self._new_row(doctype, name, data, amended_from, workflow_state)
        if owner is not None:
            values["owner"] = owner
        try:
            await self._session.execute(insert(self._t).values(**values))
        except IntegrityError as e:
            raise AlreadyExists(f"{doctype} {name!r} existe déjà") from e
        self.touched.add(doctype)
        self._restrictions_changed(doctype)
        return self._doc(values)

    async def insert_if_absent(self, doctype: str, name: str, data: dict[str, Any]) -> bool:
        """Crée le document s'il n'existe pas (`ON CONFLICT DO NOTHING`), et dit si c'est ce appel qui l'a créé.

        Une seule instruction, donc sûre sous concurrence : deux transactions qui créent le même document ensemble (le solde d'un
        article jamais reçu) ne se heurtent pas à une erreur d'unicité, la seconde attend le commit de la première (verrou de
        l'index unique) puis ne fait rien. Une ligne existante n'est jamais modifiée.
        """
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = insert_for(self._t).values(**self._new_row(doctype, name, data, None)).on_conflict_do_nothing(
            index_elements=[self._t.c.tenant_id, self._t.c.doctype, self._t.c.name]
        )
        created = (await self._session.execute(stmt)).rowcount > 0
        if created:
            self.touched.add(doctype)
            self._restrictions_changed(doctype)
        return created

    def _new_row(self, doctype: str, name: str, data: dict[str, Any], amended_from: str | None, workflow_state: str | None = None) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "tenant_id": self._tenant,
            "doctype": doctype,
            "name": name,
            "data": data,
            "owner": self._owner,
            "creation": now,
            "modified": now,
            "version": 1,
            "docstatus": DRAFT,
            "amended_from": amended_from,
            "workflow_state": workflow_state,
        }

    async def update(
        self, doctype: str, name: str, data: dict[str, Any], expected_version: int, *, scope: Scope, docstatus: int = DRAFT
    ) -> StoredDoc:
        """Remplace `data` si `version` et `scope` correspondent (D15). `UPDATE` conditionnel, pas de contrôle en Python.

        `scope` est le périmètre d'ÉCRITURE sur la ligne actuelle ; la valeur écrite est vérifiée par l'appelant.
        `docstatus` : l'état dans lequel le document doit être (un brouillon par défaut ; `SUBMITTED` pour les champs `allow_on_submit` d'un document soumis).
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.docstatus == docstatus,  # un document soumis ou annulé est figé : aucune course ne l'écrit
                    scope=scope,
                )
            )
            .values(data=data, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._explain_miss(doctype, name, expected_version, locked=True, expected_status=docstatus)
        self.touched.add(doctype)
        self._restrictions_changed(doctype)
        return await self._reload(doctype, name)

    async def workflow_transition(
        self,
        doctype: str,
        name: str,
        *,
        source_state: str | None,
        target_state: str,
        target_status: int,
        expected_version: int,
        scope: Scope,
    ) -> StoredDoc:
        """Fait passer le document d'un état de workflow à l'autre, `data` inchangé (process/programme.md §3.2).

        Même principe que `transition` pour la soumission : UN `UPDATE` conditionnel sur l'ÉTAT et la version. C'est lui qui rend
        la transition unique — deux personnes qui approuvent en même temps, une seule passe, l'autre voit le document déjà
        approuvé — et sur SQLite c'est cette écriture qui prend le verrou de la base avant que les hooks ne lisent quoi que ce
        soit. `target_status` suit l'état : un seul automate, les deux bougent ensemble.
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.workflow_state.is_(None) if source_state is None else self._t.c.workflow_state == source_state,
                    scope=scope,
                )
            )
            .values(workflow_state=target_state, docstatus=target_status, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        if (await self._session.execute(stmt)).rowcount == 0:
            found = await self.get(doctype, name, scope=scope)
            if found is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            if found.version != expected_version:
                raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {expected_version})")
            raise InvalidDocStatus(f"{doctype} {name!r} est dans l'état {found.workflow_state!r}")
        doc = await self.get(doctype, name, scope=scope)
        assert doc is not None
        return doc

    async def transition(
        self, doctype: str, name: str, *, source: int, target: int, expected_version: int, scope: Scope
    ) -> StoredDoc:
        """Fait passer le document de l'état `source` à `target` (soumission, annulation), `data` inchangé.

        Un seul `UPDATE` conditionnel sur l'état ET la version : deux soumissions simultanées du même brouillon n'en
        passent qu'une, l'autre trouve le document déjà soumis. C'est aussi ce qui rend la soumission idempotente. Appelé EN
        PREMIER dans la transaction : sur SQLite cette écriture prend le verrou de la base pour tout le reste.
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.docstatus == source,
                    scope=scope,
                )
            )
            .values(docstatus=target, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        if (await self._session.execute(stmt)).rowcount == 0:
            await self._explain_miss(doctype, name, expected_version, expected_status=source)
        return await self._reload(doctype, name)

    async def _reload(self, doctype: str, name: str) -> StoredDoc:
        doc = await self.get(doctype, name, scope=Scope.everything("read"))
        assert doc is not None  # la ligne vient d'être écrite dans cette transaction
        return doc

    async def _explain_miss(
        self, doctype: str, name: str, expected_version: int, *, locked: bool = False, expected_status: int = DRAFT
    ) -> None:
        """Un UPDATE conditionnel n'a rien touché : absent, figé / dans un autre état, ou version périmée (même tenant)."""
        found = await self.get(doctype, name, scope=Scope.everything("read"))
        if found is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        if found.docstatus != expected_status:
            if locked:
                raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[found.docstatus]} : il n'est plus modifiable")
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[found.docstatus]}")
        raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {expected_version})")

    async def delete(self, doctype: str, name: str, *, scope: Scope) -> bool:
        await self._know_restrictions(scope)
        stmt = delete(self._t).where(
            # Seul un brouillon se supprime : soumis ou annulé, un document reste (et sa trace avec lui).
            self._scope(self._t.c.doctype == doctype, self._t.c.name == name, self._t.c.docstatus == DRAFT, scope=scope)
        )
        deleted = (await self._session.execute(stmt)).rowcount > 0
        if deleted:
            self._restrictions_changed(doctype)
        return deleted

    # ── Corbeille ─────────────────────────────────────────────
    async def put_trash(self, doc: StoredDoc, *, deleted_by: str, files: Collection[str]) -> str:
        """Le document supprimé, tel qu'il était, dans la corbeille (même transaction que la suppression). Rend son identifiant."""
        trash_id = secrets.token_hex(16)
        await self._session.execute(insert(self._trash).values(
            tenant_id=self._tenant, id=trash_id, doctype=doc.doctype, name=doc.name, data=doc.data, owner=doc.owner,
            workflow_state=doc.workflow_state, creation=doc.creation, deleted_by=deleted_by, deleted_at=datetime.now(UTC),
            files=sorted(files),
        ))
        return trash_id

    async def trash_page(self, doctype: str, *, scope: Scope, offset: int = 0, limit: int = 20) -> tuple[list[dict[str, Any]], int]:
        """Les documents de ce type à la corbeille que `scope` permet de lire (jugé sur le document tel qu'il était), plus récents d'abord."""
        await self._know_restrictions(scope)
        where = self._trscope(self._trash.c.doctype == doctype, scope=scope)
        total = (await self._session.execute(select(func.count()).select_from(self._trash).where(where))).scalar_one()
        rows = (await self._session.execute(
            select(self._trash).where(where).order_by(self._trash.c.deleted_at.desc(), self._trash.c.id).offset(offset).limit(limit)
        )).mappings().all()
        return [self._trashed(r) for r in rows], int(total)

    async def trash_get(self, doctype: str, trash_id: str, *, scope: Scope, lock: bool = False) -> dict[str, Any] | None:
        await self._know_restrictions(scope)
        stmt = select(self._trash).where(self._trscope(self._trash.c.doctype == doctype, self._trash.c.id == trash_id, scope=scope))
        if lock:
            stmt = stmt.with_for_update()
        row = (await self._session.execute(stmt)).mappings().first()
        return self._trashed(row) if row is not None else None

    async def trash_newer(self, doctype: str, name: str, deleted_at: datetime) -> bool:
        """Un document du MÊME nom est-il arrivé dans la corbeille après celui-ci ? (sans périmètre : c'est une règle d'ordre, pas une lecture)"""
        stmt = select(self._trash.c.id).where(
            self._trscope(self._trash.c.doctype == doctype, self._trash.c.name == name, self._trash.c.deleted_at > deleted_at)
        ).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def trash_remove(self, doctype: str, trash_id: str) -> bool:
        stmt = delete(self._trash).where(self._trscope(self._trash.c.doctype == doctype, self._trash.c.id == trash_id))
        return (await self._session.execute(stmt)).rowcount > 0

    async def purge_trash_before(self, before: datetime, *, doctype: str | None = None) -> list[dict[str, Any]]:
        """Action opérateur (`ops.trash.purge`) : vide la corbeille du tenant de ce qui y est depuis avant `before`. Rend ce qui est
        parti (type et fichiers), pour que l'appelant libère les fichiers APRÈS le commit."""
        conds = [self._trash.c.deleted_at < before] + ([self._trash.c.doctype == doctype] if doctype else [])
        rows = (await self._session.execute(
            select(self._trash.c.id, self._trash.c.doctype, self._trash.c.files).where(self._trscope(*conds))
        )).mappings().all()
        if rows:
            await self._session.execute(delete(self._trash).where(self._trscope(self._trash.c.id.in_([r["id"] for r in rows]))))
        return [{"doctype": r["doctype"], "files": list(r["files"] or [])} for r in rows]

    @staticmethod
    def _trashed(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "doctype": row["doctype"], "name": row["name"], "data": dict(row["data"]), "owner": row["owner"],
            "workflow_state": row["workflow_state"], "creation": row["creation"], "deleted_by": row["deleted_by"],
            "deleted_at": row["deleted_at"], "files": list(row["files"] or []),
        }

    async def existing_names(self, doctype: str, names: Collection[str], *, scope: Scope, lock: bool = False) -> set[str]:
        """Parmi `names`, ceux qui existent ET que `scope` permet de lire (contrôle des champs Link à l'écriture).

        `lock` verrouille les lignes trouvées en « partage de clé » (`FOR KEY SHARE` sur PostgreSQL ; SQLite n'a pas de
        verrou de ligne et sérialise déjà ses écritures) : une suppression concurrente de la cible doit attendre la fin de
        cette transaction, puis voit le nouveau document qui la référence (voir `references_to`). Une modification ordinaire
        de la cible n'est pas bloquée.
        """
        if not names:
            return set()
        await self._know_restrictions(scope)
        stmt = select(self._t.c.name).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.name.in_(sorted(names)), scope=scope)
        )
        if lock:
            stmt = stmt.with_for_update(read=True, key_share=True)
        return set((await self._session.execute(stmt)).scalars())

    async def existing_docstatus(self, doctype: str, names: Collection[str], *, scope: Scope, lock: bool = False) -> dict[str, int]:
        """Parmi `names`, les documents lisibles par `scope` AVEC leur `docstatus` (contrôle de l'état d'une cible de lien, D23).

        Même lecture que `existing_names` (existence + périmètre, verrou `lock` identique) : le champ en plus permet de refuser
        un lien vers un document annulé, par exemple.
        """
        if not names:
            return {}
        await self._know_restrictions(scope)
        stmt = select(self._t.c.name, self._t.c.docstatus).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.name.in_(sorted(names)), scope=scope)
        )
        if lock:
            stmt = stmt.with_for_update(read=True, key_share=True)
        return {row[0]: row[1] for row in (await self._session.execute(stmt)).all()}

    async def lock_for_delete(self, doctype: str, name: str) -> None:
        """Prend le verrou exclusif de la ligne avant de chercher ses références (`FOR UPDATE`, sans effet sur SQLite)."""
        stmt = select(self._t.c.name).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.name == name, scope=Scope.everything("delete"))
        )
        await self._session.execute(stmt.with_for_update())

    async def references_to(
        self, target: str, name: str, referrers: Sequence[tuple[Any, ...]], *, docstatus: int | None = None
    ) -> list[tuple[Any, ...]]:
        """Les références parmi `referrers` dont au moins un document pointe vers `target`/`name`.

        Une référence est `(doctype, champ, table)` ou, pour un champ DynamicLink, `(doctype, champ, table, champ_type)` : le champ_type dit
        DANS quel DocType chercher, il doit valoir `target`. `table` est le champ Table dont les LIGNES portent le Link (`None` : le Link est dans le
        document lui-même). La réponse reprend les références telles qu'elles ont été données. `docstatus` : seuls les documents citants
        dans cet état comptent (une annulation n'est bloquée que par une pièce SOUMISE).
        VOLONTAIREMENT sans périmètre de permission : une référence que l'utilisateur ne peut pas lire empêche quand
        même la suppression, sinon il laisserait un lien orphelin. Le tenant, lui, reste imposé par `_scope`.
        """
        used = []
        for ref in referrers:
            doctype, fieldname, table, *rest = ref
            cond = self._points_to(fieldname, name, table, rest[0] if rest else None, target)
            conds = [self._t.c.doctype == doctype, cond]
            if doctype == target:
                conds.append(self._t.c.name != name)  # un document qui se cite lui-même ne se bloque pas
            if docstatus is not None:
                conds.append(self._t.c.docstatus == docstatus)
            stmt = select(literal(1)).where(self._scope(*conds)).limit(1)
            if (await self._session.execute(stmt)).first() is not None:
                used.append(ref)
        return used

    async def cited_rows(self, doctype: str, table: str, field: str, name: str, *, limit: int) -> list[list[Any]]:
        """Les LIGNES de `table` des documents de `doctype` dont au moins une ligne a `field == name`, les annulées exclues.

        C'est la matière du « reste à faire » du mapper (process/mapper.md §5) : ce qui a déjà été émis pour une source. La somme
        se fait en Python, avec `Decimal`, parce qu'elle doit rester EXACTE : PostgreSQL ne sait tester la contenance d'un
        tableau JSONB que par `@>` (une existence, pas une somme), et côté SQLite une somme de `Decimal` passerait par des
        doubles. Les documents qui citent UNE source étant peu nombreux, on les lit et on somme soi-même.

        VOLONTAIREMENT sans périmètre de permission, comme `references_to` : un document cible que l'appelant ne peut pas
        lire a tout de même consommé la quantité, et l'ignorer ferait préremplir — donc livrer — deux fois. Rien de ce qui
        est lu ici ne ressort : l'appelant n'obtient qu'une quantité, jamais la liste des documents. Le tenant, lui, reste
        imposé par `_scope`.

        `limit` borne la lecture : au-delà, l'appelant doit refuser de prétendre connaître le reste plutôt que d'en annoncer
        un faux (voir `MAX_MAPPING_SOURCES`). On en lit un de plus pour que le dépassement soit détectable.
        """
        stmt = (
            select(self._t.c.data[table].as_json())
            .where(self._scope(self._t.c.doctype == doctype, self._points_to(field, name, table), self._t.c.docstatus != CANCELLED))
            .order_by(self._t.c.name)  # déterministe : le plafond doit couper toujours au même endroit
            .limit(limit + 1)
        )
        return [rows if isinstance(rows, list) else [] for (rows,) in (await self._session.execute(stmt)).all()]

    async def connections(
        self, target: str, name: str, referrers: Sequence[tuple[Any, ...]], scopes: Mapping[str, Scope]
    ) -> list[tuple[Any, ...]]:
        """Pour chaque référence de `referrers` (même forme que `references_to`) : combien de documents LISIBLES par l'appelant citent `target`/`name`.

        Contrairement à `references_to` (qui protège l'intégrité et ne regarde donc aucun périmètre), c'est une réponse faite à un utilisateur :
        chaque DocType est compté dans SON périmètre de lecture (`scopes[doctype]`), un document hors de portée n'existe pas. Rend
        `(doctype, champ, table, compte)` pour les seules références dont le compte n'est pas nul.
        """
        found = []
        await self._know_restrictions(*scopes.values())
        for ref in referrers:
            doctype, fieldname, table, *rest = ref
            conds = [self._t.c.doctype == doctype, self._points_to(fieldname, name, table, rest[0] if rest else None, target)]
            if doctype == target:
                conds.append(self._t.c.name != name)
            stmt = select(func.count()).select_from(self._t).where(self._scope(*conds, scope=scopes[doctype]))
            if count := (await self._session.execute(stmt)).scalar_one():
                found.append((doctype, fieldname, table, count))
        return found

    def _points_to(self, fieldname: str, name: str, table: str | None, type_field: str | None = None, target: str | None = None) -> Any:
        """Le document (ou une ligne de sa table `table`) a `fieldname == name` ; pour un DynamicLink (`type_field`), son champ de type vaut aussi `target`. Opérateurs JSON propres à chaque base."""
        if table is None:
            cond = self._t.c.data[fieldname].as_string() == name
            return cond if type_field is None else and_(cond, self._t.c.data[type_field].as_string() == target)
        if self._session.get_bind().dialect.name == "postgresql":
            # Contenance JSONB : `data -> 'items' @> '[{"item": "X"}]'`. Les noms de champs viennent d'une définition validée.
            wanted = {fieldname: name, **({type_field: target} if type_field else {})}
            return cast(self._t.c.data[table].as_json(), JSONB).contains([wanted])
        rows = func.json_each(self._t.c.data, f"$.{table}").table_valued("value", joins_implicitly=True)
        match = [func.json_extract(rows.c.value, f"$.{fieldname}") == name]
        if type_field:
            match.append(func.json_extract(rows.c.value, f"$.{type_field}") == target)
        return exists(select(literal(1)).select_from(rows).where(and_(*match)))

    # ── Unicité (`unique: true`) ──────────────────────────────
    async def sync_unique(self, doctype: str, name: str, wanted: Mapping[str, str]) -> None:
        """Fait en sorte que les valeurs `unique` de ce document soient EXACTEMENT `wanted` (`{champ: valeur}`) : retire ce qui a changé, réserve le nouveau.

        La clé primaire de `xdt_unique` est la garantie : si une autre transaction tient la même valeur, l'insertion échoue (`UniqueViolation`), sans course possible
        entre « lire » et « écrire ». À appeler DANS la transaction du document : tout se défait avec lui.
        """
        t = self._uniques
        held = {(r["fieldname"], r["value"]) for r in (await self._session.execute(select(t.c.fieldname, t.c.value).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == name)))).mappings().all()}
        want = set(wanted.items())
        for field, value in sorted(held - want):
            await self._session.execute(delete(t).where(self._cscope(t, t.c.doctype == doctype, t.c.fieldname == field, t.c.value == value, t.c.docname == name)))
        for field, value in sorted(want - held):
            try:
                await self._session.execute(insert(t).values(tenant_id=self._tenant, doctype=doctype, fieldname=field, value=value, docname=name))
            except IntegrityError:
                raise UniqueViolation(field) from None

    async def drop_unique(self, doctype: str, name: str) -> None:
        """Le document disparaît (ou est annulé) : ses valeurs redeviennent libres."""
        t = self._uniques
        await self._session.execute(delete(t).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == name)))

    # ── Renommer ──────────────────────────────────────────────
    async def rename(self, doctype: str, old: str, new: str, *, scope: Scope) -> StoredDoc:
        """Change le NOM d'un brouillon : le document, son historique, ses commentaires, assignations, pièces jointes et valeurs uniques le suivent.

        Un nom déjà pris est un conflit (`AlreadyExists`). Les documents qui le CITENT se réécrivent à part (`referrers_of`, `relink`).
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(self._scope(self._t.c.doctype == doctype, self._t.c.name == old, self._t.c.docstatus == DRAFT, scope=scope))
            .values(name=new, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        try:
            result = await self._session.execute(stmt)
        except IntegrityError:
            raise AlreadyExists(f"{doctype} {new!r} existe déjà") from None
        if result.rowcount == 0:
            found = await self.get(doctype, old, scope=Scope.everything("read"))
            if found is None:
                raise NotFound("document_not_found", f"{doctype} {old!r} introuvable")
            raise DocumentLocked(f"{doctype} {old!r} est {STATUS_WORDS[found.docstatus]} : il ne se renomme plus") if found.docstatus != DRAFT else NotFound("document_not_found", f"{doctype} {old!r} introuvable")
        for table in (self._comments, self._assignments, self._attachments, self._uniques, self._tags, self._shares):
            await self._session.execute(update(table).where(self._cscope(table, table.c.doctype == doctype, table.c.docname == old)).values(docname=new))
        await self._move_history(doctype, old, new)
        return await self._reload(doctype, new)

    async def _move_history(self, doctype: str, old: str, new: str) -> None:
        """L'historique suit le document renommé : sa génération VIVANTE seulement (celles des homonymes supprimés restent à l'ancien nom,
        qui les montre comme avant). Si le nouveau nom a déjà servi, ses générations closes peuvent être plus récentes que les entrées du
        document : celles-ci sont recopiées APRÈS elles (ids croissants, dans leur ordre), pour rester « après la dernière suppression »
        du nom qu'elles rejoignent (`versions`)."""
        v = self._versions
        mine = self._vscope(v.c.doctype == doctype, v.c.docname == old, *await self._generation(doctype, old, closed=False))
        if not await self._deletions(doctype, new):  # le nouveau nom n'a jamais servi : un simple changement de nom
            await self._session.execute(update(v).where(mine).values(docname=new))
            return
        rows = (await self._session.execute(select(v).where(mine).order_by(v.c.id))).mappings().all()
        for row in rows:  # une à une, dans l'ordre : les ids suivent (la rétention borne leur nombre)
            await self._session.execute(insert(v).values({c.name: row[c.name] for c in v.columns if c.name != "id"} | {"docname": new}))
        await self._session.execute(delete(v).where(mine))

    async def referrers_of(self, target: str, name: str, referrers: Sequence[tuple[Any, ...]]) -> list[StoredDoc]:
        """Les documents du tenant qui citent `target`/`name` par l'une des références `referrers` (même forme que `references_to`), SANS périmètre de permission."""
        found: dict[tuple[str, str], StoredDoc] = {}
        for doctype, fieldname, table, *rest in referrers:
            conds = [self._t.c.doctype == doctype, self._points_to(fieldname, name, table, rest[0] if rest else None, target)]
            if doctype == target:
                conds.append(self._t.c.name != name)
            for row in (await self._session.execute(select(self._t).where(self._scope(*conds)))).mappings().all():
                doc = self._doc(row)
                found[(doc.doctype, doc.name)] = doc
        return list(found.values())

    async def relink(self, doctype: str, name: str, data: dict[str, Any]) -> StoredDoc:
        """Réécrit le contenu d'un document dont un Link vient d'être renommé, QUEL QUE SOIT son état (un document soumis cite lui aussi l'ancien nom). Réservé à `rename`."""
        stmt = update(self._t).where(self._scope(self._t.c.doctype == doctype, self._t.c.name == name)).values(data=data, modified=datetime.now(UTC), version=self._t.c.version + 1)
        if (await self._session.execute(stmt)).rowcount == 0:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return await self._reload(doctype, name)

    async def add_version(
        self, doctype: str, docname: str, *, version: int, action: str, user: str, doc_owner: str, changes: Mapping[str, Any]
    ) -> None:
        """Ajoute une entrée d'historique. Dans la transaction du document : tout ou rien (voir `versions.py`)."""
        await self._session.execute(
            insert(self._versions).values(
                tenant_id=self._tenant, doctype=doctype, docname=docname, version=version, action=action, changed_by=user,
                doc_owner=doc_owner, creation=datetime.now(UTC), changes=dict(changes),
            )
        )

    async def versions(
        self, doctype: str, docname: str, *, limit: int, offset: int, deleted: bool = False
    ) -> tuple[list[dict[str, Any]], int]:
        """Les entrées d'UNE génération du nom, la plus récente d'abord, et leur nombre total. Les droits se jugent AVANT, sur le document.

        Un nom se réutilise (un document supprimé, puis un autre du même nom) : chaque suppression clôt une génération, et un document ne
        montre jamais l'historique d'un homonyme disparu. `deleted=False` : le document qui existe, soit les entrées postérieures à la
        dernière suppression de ce nom. `deleted=True` : le document supprimé, soit la dernière génération close (jusqu'à sa suppression).
        """
        v = self._versions
        where = self._vscope(v.c.doctype == doctype, v.c.docname == docname, *await self._generation(doctype, docname, closed=deleted))
        page = select(v).where(where).order_by(v.c.id.desc()).limit(limit).offset(offset)
        total = (await self._session.execute(select(func.count()).select_from(v).where(where))).scalar_one()
        rows = (await self._session.execute(page)).mappings().all()
        return [self._version(r) for r in rows], total

    async def _deletions(self, doctype: str, docname: str) -> list[int]:
        """Les ids des deux dernières entrées de suppression du nom, la plus récente d'abord : ce qui borne ses générations.

        Une suppression que la corbeille a DÉFAITE (l'entrée suivante du nom est un `restore`) ne borne rien : le document restauré
        retrouve son historique d'avant. La restauration n'est permise que pour la plus récente suppression d'un nom
        (`trash_superseded`), ce qui rend « l'entrée suivante » exacte."""
        v = self._versions
        after = self._versions.alias("after_delete")
        following = (
            select(after.c.action)
            .where(after.c.tenant_id == v.c.tenant_id, after.c.doctype == v.c.doctype, after.c.docname == v.c.docname, after.c.id > v.c.id)
            .order_by(after.c.id)
            .limit(1)
            .scalar_subquery()
        )
        stmt = (
            select(v.c.id)
            .where(self._vscope(v.c.doctype == doctype, v.c.docname == docname, v.c.action == "delete", func.coalesce(following, "") != "restore"))
            .order_by(v.c.id.desc())
            .limit(2)
        )
        return list((await self._session.execute(stmt)).scalars())

    async def _generation(self, doctype: str, docname: str, *, closed: bool) -> list[Any]:
        """Les bornes (conditions sur `id`) d'une génération du nom : la vivante (après la dernière suppression), ou `closed` la dernière
        close (après l'avant-dernière suppression, jusqu'à la dernière comprise). Les ids croissent avec le temps : ils ordonnent les générations."""
        v = self._versions
        ends = await self._deletions(doctype, docname)
        if not closed:
            return [v.c.id > ends[0]] if ends else []
        return ([v.c.id <= ends[0]] if ends else []) + ([v.c.id > ends[1]] if len(ends) > 1 else [])

    async def last_deletion(self, doctype: str, docname: str) -> dict[str, Any] | None:
        """L'entrée de suppression d'un document, si elle existe : de quoi juger si on pouvait le lire avant qu'il disparaisse."""
        v = self._versions
        stmt = select(v).where(self._vscope(v.c.doctype == doctype, v.c.docname == docname, v.c.action == "delete")).order_by(v.c.id.desc()).limit(1)
        row = (await self._session.execute(stmt)).mappings().first()
        return self._version(row) if row is not None else None

    async def purge_versions(self, doctype: str, docname: str, *, keep: int, ended: bool = False) -> int:
        """Rétention d'historique : ne garde que les `keep` entrées les plus récentes de CE document, purge le reste (D24).

        Les entrées de soumission et d'annulation (`versions.KEPT_ACTIONS`) survivent à la purge, même plus vieilles : un document
        garde donc au plus `keep` + 2 entrées. À appeler DANS la transaction du document, juste après `add_version` : la
        conservation est un effet immédiat de l'écriture, pas d'un entretien de nuit. Renvoie le nombre d'entrées supprimées.
        Seule la génération du document se compte et se purge (voir `versions`) : celle d'un homonyme supprimé n'est purgée que par
        l'âge (`purge_versions_before`). `ended` : l'écriture était la suppression du document, sa génération est celle qu'elle clôt.
        """
        v = self._versions
        base = self._vscope(v.c.doctype == doctype, v.c.docname == docname, *await self._generation(doctype, docname, closed=ended))
        kept = select(v.c.id).where(base).order_by(v.c.id.desc()).limit(keep)
        return (await self._session.execute(delete(v).where(base, v.c.action.not_in(KEPT_ACTIONS), v.c.id.not_in(kept)))).rowcount

    async def purge_versions_before(self, before: datetime, *, doctype: str | None = None) -> int:
        """Les entrées d'historique du tenant PLUS VIEILLES que `before` (d'un seul DocType si on le nomme).

        Action opérateur (`ops.history.purge`) : la rétention par document (`purge_versions`) ne voit que le document qu'on écrit,
        jamais celui qu'on n'écrit plus ni celui qu'on a supprimé. Renvoie le nombre d'entrées supprimées.
        """
        v = self._versions
        # SQLite range les dates SANS fuseau (l'heure UTC de l'entrée) et lie une date en ignorant le sien : une date en +05:00 comparée
        # telle quelle purgerait des entrées plus récentes qu'elle. On compare donc l'instant ramené en UTC (une date naïve en est déjà).
        conds: list[Any] = [v.c.creation < _utc(before).astimezone(UTC)]
        if doctype is not None:
            conds.append(v.c.doctype == doctype)
        return (await self._session.execute(delete(v).where(self._vscope(*conds)))).rowcount

    # ── Vues sauvegardées (phase C) ───────────────────────────
    async def saved_views(self, doctype: str, owner: str) -> list[dict[str, Any]]:
        """Les vues sauvegardées d'UN propriétaire. Toujours borné au tenant ET au propriétaire (jamais ceux d'un autre)."""
        v = self._views
        stmt = (
            select(v)
            .where(self._svscope(v.c.doctype == doctype, v.c.owner == owner))
            .order_by(v.c.is_default.desc(), v.c.label.asc())
        )
        return [self._saved_view(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def get_saved_view(self, doctype: str, name: str, owner: str) -> dict[str, Any] | None:
        v = self._views
        stmt = select(v).where(self._svscope(v.c.doctype == doctype, v.c.name == name, v.c.owner == owner))
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return self._saved_view(row) if row is not None else None

    async def put_saved_view(
        self, doctype: str, name: str, *, owner: str, label: str, kind: str, config: Mapping[str, Any], is_default: bool
    ) -> dict[str, Any]:
        """Crée ou remplace une vue (même tenant, même propriétaire). Une vue par défaut désarme les autres du même propriétaire."""
        v = self._views
        if is_default:
            await self._session.execute(
                update(v)
                .where(self._svscope(v.c.doctype == doctype, v.c.owner == owner, v.c.name != name))
                .values(is_default=False)
            )
        now = datetime.now(UTC)
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = (
            insert_for(v)
            .values(
                tenant_id=self._tenant, doctype=doctype, name=name, owner=owner, label=label, kind=kind,
                config=dict(config), is_default=is_default, creation=now, modified=now,
            )
            .on_conflict_do_update(
                index_elements=[v.c.tenant_id, v.c.doctype, v.c.name],
                set_={"label": label, "kind": kind, "config": dict(config), "is_default": is_default, "modified": now},
            )
        )
        await self._session.execute(stmt)
        found = await self.get_saved_view(doctype, name, owner)
        assert found is not None
        return found

    async def delete_saved_view(self, doctype: str, name: str, owner: str) -> bool:
        v = self._views
        stmt = delete(v).where(self._svscope(v.c.doctype == doctype, v.c.name == name, v.c.owner == owner))
        return (await self._session.execute(stmt)).rowcount > 0

    # ── Habillages (overrides d'espace / de formulaire, phase C) ─────────
    async def get_override(self, kind: str, target: str) -> dict[str, Any] | None:
        """L'habillage d'un espace ou d'un type pour le tenant courant, s'il existe. Jamais celui d'un autre tenant."""
        o = self._overrides
        stmt = select(o).where(self._ovscope(o.c.kind == kind, o.c.target == target))
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return self._override(row) if row is not None else None

    async def overrides(self, kind: str, *, suffix: str | None = None) -> list[dict[str, Any]]:
        """Tous les habillages d'un genre (ex. tous les espaces) pour le tenant courant. `suffix` : seulement ceux dont la cible s'y termine
        (`@<empreinte>` : les habillages personnels d'UN utilisateur ; l'empreinte est hexadécimale, aucun caractère joker n'y figure)."""
        o = self._overrides
        conds = [o.c.kind == kind]
        if suffix is not None:
            conds.append(o.c.target.like(f"%{suffix}"))
        stmt = select(o).where(self._ovscope(*conds)).order_by(o.c.target.asc())
        return [self._override(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def put_override(self, kind: str, target: str, *, owner: str, config: Mapping[str, Any]) -> dict[str, Any]:
        o = self._overrides
        now = datetime.now(UTC)
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = (
            insert_for(o)
            .values(tenant_id=self._tenant, kind=kind, target=target, owner=owner, config=dict(config), creation=now, modified=now)
            .on_conflict_do_update(
                index_elements=[o.c.tenant_id, o.c.kind, o.c.target],
                set_={"owner": owner, "config": dict(config), "modified": now},
            )
        )
        await self._session.execute(stmt)
        found = await self.get_override(kind, target)
        assert found is not None
        return found

    async def delete_override(self, kind: str, target: str) -> bool:
        o = self._overrides
        stmt = delete(o).where(self._ovscope(o.c.kind == kind, o.c.target == target))
        return (await self._session.execute(stmt)).rowcount > 0

    # ── Fichiers (files.py) ───────────────────────────────────
    async def add_file(
        self, file_id: str, *, doctype: str, fieldname: str, filename: str, content_type: str, size: int, namespace: str, blob_id: str, stored_name: str
    ) -> None:
        await self._session.execute(
            insert(self._files).values(
                tenant_id=self._tenant, id=file_id, doctype=doctype, fieldname=fieldname, filename=filename, content_type=content_type,
                size=size, namespace=namespace, blob_id=blob_id, stored_name=stored_name, owner=self._owner, creation=datetime.now(UTC),
            )
        )

    async def get_files(self, ids: Collection[str]) -> dict[str, dict[str, Any]]:
        """Les lignes de ces fichiers DANS CE TENANT (un identifiant d'un autre tenant est simplement absent)."""
        if not ids:
            return {}
        f = self._files
        stmt = select(f).where(and_(f.c.tenant_id == self._tenant, f.c.id.in_(sorted(ids))))
        return {r["id"]: dict(r) for r in (await self._session.execute(stmt)).mappings().all()}

    async def file_cited(self, doctype: str, fieldname: str, file_id: str, *, scope: Scope) -> bool:
        """Un document que `scope` permet de lire cite-t-il ce fichier dans ce champ ? C'est ce qui donne le droit de le lire."""
        await self._know_restrictions(scope)
        stmt = select(literal(1)).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.data[fieldname].as_string() == file_id, scope=scope)
        ).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def remove_files(self, ids: Collection[str]) -> int:
        if not ids:
            return 0
        f = self._files
        result = await self._session.execute(delete(f).where(and_(f.c.tenant_id == self._tenant, f.c.id.in_(sorted(ids)))))
        return result.rowcount

    # ── L'écran « Fichiers » (file_library.py) ────────────────
    async def cited_files(
        self, citers: Sequence[FileCiters], *, doctype: str | None, search: str | None, order_by: str, descending: bool, limit: int, offset: int
    ) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
        """Les fichiers que des documents LISIBLES citent : une ligne par citation (un fichier cité par deux documents en donne deux).

        Le droit se juge sur le document citant, dans le SQL (jamais de filtrage après coup) : chaque `FileCiters` apporte le périmètre de lecture de
        l'appelant sur SON DocType, appliqué à la ligne de `xdt_document` qui cite le fichier, par un champ Image/Attach (`data[champ] = id`) ou par une pièce
        jointe (`xdt_attachment`). Un fichier qu'aucun document lisible ne cite n'existe pas ici, ni dans le total, ni dans les comptes par type.
        `doctype` restreint la page et le total ; les comptes par DocType (de quoi proposer le filtre) ne suivent que la recherche. Rend `(page, total, comptes)`.
        """
        counts: dict[str, int] = {}
        await self._know_restrictions(*(c.read for c in citers), *(c.write for c in citers))
        places = await self._file_places()
        parts = self._citations(citers, search, places)
        if parts:
            u = self._union(parts)
            rows = (await self._session.execute(select(u.c.doctype, func.count()).group_by(u.c.doctype))).all()
            counts = {r[0]: int(r[1]) for r in rows}
        total = counts.get(doctype, 0) if doctype is not None else sum(counts.values())
        if not total:
            return [], total, counts
        chosen = [c for c in citers if doctype is None or c.doctype == doctype]
        u = self._union(self._citations(chosen, search, places, data=True))
        sort = u.c[order_by].desc().nulls_last() if descending else u.c[order_by].asc().nulls_last()
        # Départage complet : sans lui la pagination peut dupliquer ou perdre des lignes (deux fichiers déposés dans la même seconde).
        stmt = select(u).order_by(sort, u.c.file_id.asc(), u.c.doctype.asc(), u.c.docname.asc(), u.c.fieldname.asc()).limit(limit).offset(offset)
        page = [self._citation(r) for r in (await self._session.execute(stmt)).mappings().all()]
        return page, total, counts

    async def attachment_doctypes(self, doctypes: Collection[str]) -> set[str]:
        """Parmi `doctypes`, ceux dont au moins un document de ce tenant a une pièce jointe (avant de demander ses documents à la source d'un DocType virtuel)."""
        if not doctypes:
            return set()
        t = self._attachments
        stmt = select(t.c.doctype).where(self._cscope(t, t.c.doctype.in_(sorted(doctypes)))).distinct()
        return {r[0] for r in (await self._session.execute(stmt)).all()}

    async def _file_places(self) -> set[tuple[str, str]]:
        """Où ce tenant a des fichiers : `(DocType, champ)` de ses fichiers de champ, `(DocType, "_attachment")` des types qui ont des pièces jointes.

        `_citations` ne bâtit une partie de l'union que pour ces places : sinon il y en aurait une par champ Image/Attach et une par type lisibles, qu'ils
        aient des fichiers ou non (pour qui lit 251 types à un champ Attach, plus de 500 termes : SQLite refuse l'instruction en entier)."""
        f, a = self._files, self._attachments
        fields = select(f.c.doctype, f.c.fieldname).where(and_(f.c.tenant_id == self._tenant, f.c.fieldname != ATTACHMENT_FIELD)).distinct()
        attached = select(a.c.doctype, literal(ATTACHMENT_FIELD, String).label("fieldname")).where(self._cscope(a)).distinct()
        return {(r[0], r[1]) for r in (await self._session.execute(fields.union(attached))).all()}

    @staticmethod
    def _union(parts: Sequence[Any]) -> Any:
        """L'UNION ALL des parties, en sous-requêtes d'au plus `UNION_CHUNK` termes : SQLite refuse une instruction composée de plus de 500 termes
        (SQLITE_LIMIT_COMPOUND_SELECT), même quand chacune a des fichiers (une organisation qui en a dans plus de 250 types)."""
        if len(parts) == 1:
            return parts[0].subquery()
        if len(parts) <= UNION_CHUNK:
            return parts[0].union_all(*parts[1:]).subquery()
        return Query._union([select(Query._union(parts[i : i + UNION_CHUNK])) for i in range(0, len(parts), UNION_CHUNK)])

    def _citations(self, citers: Sequence[FileCiters], search: str | None, places: Collection[tuple[str, str]], *, data: bool = False) -> list[Any]:
        """Une instruction par façon de citer un fichier : un champ fichier d'un DocType, ou ses pièces jointes, là seulement où le tenant a des fichiers
        (`places`). Toutes ont les mêmes colonnes (union). `data` : avec les données du document qui cite par un champ (`FileLibrary` y évalue les
        conditions du champ avant de proposer de le vider) ; jamais pour compter."""
        f, d, a = self._files, self._t, self._attachments
        found = [f.c.filename.ilike(f"%{self._like_escape(search)}%", escape="\\")] if search else []
        parts: list[Any] = []
        no_data = cast(null(), d.c.data.type)

        # `owner` / `creation` : qui a déposé le fichier d'un champ, quand ; pour une pièce jointe, qui l'a JOINTE et quand (c'est l'auteur qui peut la
        # retirer, `CollaborationService.detach`).
        def columns(doctype: Any, docname: Any, attachment: Any, version: Any, docstatus: Any, writable: Any, by: Any = f, doc_data: Any = no_data) -> list[Any]:
            return [
                f.c.id.label("file_id"), f.c.filename.label("filename"), f.c.content_type.label("content_type"), f.c.size.label("size"),
                by.c.owner.label("owner"), by.c.creation.label("creation"), doctype.label("doctype"), docname.label("docname"),
                f.c.fieldname.label("fieldname"), attachment.label("attachment_id"), version.label("version"), docstatus.label("docstatus"),
                case((writable, 1), else_=0).label("writable"), *((doc_data.label("data"),) if data else ()),
            ]

        for c in citers:
            if not c.read.granted and c.names is None:
                continue
            attached = c.attachments and (c.doctype, ATTACHMENT_FIELD) in places
            if c.names is None:
                write = self._permission_clause(c.write)
                for field in (x for x in c.fields if (c.doctype, x) in places):
                    # Le document cite le fichier par la valeur de son champ ; le fichier a été déposé POUR ce champ de ce type (`_check_files`).
                    joined = f.join(d, and_(d.c.tenant_id == f.c.tenant_id, d.c.doctype == f.c.doctype, d.c.data[field].as_string() == f.c.id))
                    parts.append(
                        select(*columns(d.c.doctype, d.c.name, cast(null(), String(32)), d.c.version, d.c.docstatus, write, doc_data=d.c.data))
                        .select_from(joined)
                        .where(and_(f.c.tenant_id == self._tenant, f.c.doctype == c.doctype, f.c.fieldname == field, self._scope(d.c.doctype == c.doctype, scope=c.read), *found))
                    )
                if attached:
                    joined = a.join(f, and_(f.c.tenant_id == a.c.tenant_id, f.c.id == a.c.file_id)).join(
                        d, and_(d.c.tenant_id == a.c.tenant_id, d.c.doctype == a.c.doctype, d.c.name == a.c.docname)
                    )
                    parts.append(
                        select(*columns(a.c.doctype, a.c.docname, a.c.id, d.c.version, d.c.docstatus, write, by=a))
                        .select_from(joined)
                        .where(and_(self._cscope(a, a.c.doctype == c.doctype), f.c.tenant_id == self._tenant, f.c.fieldname == ATTACHMENT_FIELD, self._scope(d.c.doctype == c.doctype, scope=c.read), *found))
                    )
            elif attached and c.names:
                # DocType virtuel : ses documents ne sont pas ici, sa source a dit lesquels l'appelant lit (et écrit).
                joined = a.join(f, and_(f.c.tenant_id == a.c.tenant_id, f.c.id == a.c.file_id))
                writable = a.c.docname.in_(sorted(c.writable)) if c.writable else false()
                parts.append(
                    select(*columns(a.c.doctype, a.c.docname, a.c.id, cast(null(), Integer), literal(DRAFT, SmallInteger), writable, by=a))
                    .select_from(joined)
                    .where(and_(self._cscope(a, a.c.doctype == c.doctype, a.c.docname.in_(sorted(c.names))), f.c.tenant_id == self._tenant, f.c.fieldname == ATTACHMENT_FIELD, *found))
                )
        return parts

    @staticmethod
    def _citation(row: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(row)
        out["writable"] = bool(out["writable"])
        out["size"] = int(out["size"])
        out["docstatus"] = int(out["docstatus"])
        if isinstance(out.get("creation"), datetime):
            out["creation"] = _utc(out["creation"]).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return out

    # ── Collaboration : commentaires, assignations, pièces jointes (collaboration.py) ─────────────────────
    # Aucune de ces méthodes ne juge un DROIT : elles imposent le tenant (`_cscope`) et rien d'autre. Savoir si l'appelant peut lire le document
    # auquel une ligne se rattache est l'affaire du service, qui lit d'abord le document avec son périmètre.
    def _cscope(self, table: Any, *conds: Any) -> Any:
        return and_(table.c.tenant_id == self._tenant, *conds)

    async def add_comment(self, doctype: str, docname: str, content: str) -> dict[str, Any]:
        c, now = self._comments, datetime.now(UTC)
        row = {"tenant_id": self._tenant, "id": secrets.token_hex(16), "doctype": doctype, "docname": docname, "owner": self._owner,
               "content": content, "edited": False, "creation": now, "modified": now}
        await self._session.execute(insert(c).values(**row))
        return self._collab_row(row)

    async def comments(self, doctype: str, docname: str, *, limit: int) -> list[dict[str, Any]]:
        c = self._comments
        stmt = select(c).where(self._cscope(c, c.c.doctype == doctype, c.c.docname == docname)).order_by(c.c.creation.asc(), c.c.id.asc()).limit(limit)
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def get_comment(self, comment_id: str) -> dict[str, Any] | None:
        c = self._comments
        row = (await self._session.execute(select(c).where(self._cscope(c, c.c.id == comment_id)))).mappings().one_or_none()
        return self._collab_row(row) if row is not None else None

    async def update_comment(self, comment_id: str, content: str) -> bool:
        c = self._comments
        res = await self._session.execute(update(c).where(self._cscope(c, c.c.id == comment_id)).values(content=content, edited=True, modified=datetime.now(UTC)))
        return res.rowcount > 0

    async def delete_comment(self, comment_id: str) -> bool:
        c = self._comments
        return (await self._session.execute(delete(c).where(self._cscope(c, c.c.id == comment_id)))).rowcount > 0

    async def count_comments(self, doctype: str, docname: str) -> int:
        c = self._comments
        stmt = select(func.count()).select_from(c).where(self._cscope(c, c.c.doctype == doctype, c.c.docname == docname))
        return int((await self._session.execute(stmt)).scalar_one())

    async def add_assignment(self, doctype: str, docname: str, *, assignee: str, description: str | None, due_date: str | None) -> dict[str, Any]:
        a, now = self._assignments, datetime.now(UTC)
        row = {"tenant_id": self._tenant, "id": secrets.token_hex(16), "doctype": doctype, "docname": docname, "assignee": assignee,
               "assigned_by": self._owner, "description": description, "due_date": due_date, "status": "open", "creation": now, "modified": now}
        await self._session.execute(insert(a).values(**row))
        return self._collab_row(row)

    async def assignments(self, doctype: str, docname: str) -> list[dict[str, Any]]:
        a = self._assignments
        stmt = select(a).where(self._cscope(a, a.c.doctype == doctype, a.c.docname == docname)).order_by(a.c.creation.asc(), a.c.id.asc())
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def get_assignment(self, assignment_id: str) -> dict[str, Any] | None:
        a = self._assignments
        row = (await self._session.execute(select(a).where(self._cscope(a, a.c.id == assignment_id)))).mappings().one_or_none()
        return self._collab_row(row) if row is not None else None

    async def assignments_of(self, assignee: str, *, status: str | None, limit: int) -> list[dict[str, Any]]:
        """Ce qu'on a confié à `assignee` dans ce tenant, l'échéance la plus proche d'abord (sans échéance à la fin)."""
        a = self._assignments
        conds = [a.c.assignee == assignee] + ([a.c.status == status] if status else [])
        stmt = select(a).where(self._cscope(a, *conds)).order_by(a.c.due_date.is_(None), a.c.due_date.asc(), a.c.creation.desc()).limit(limit)
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def update_assignment(self, assignment_id: str, **values: Any) -> bool:
        a = self._assignments
        res = await self._session.execute(update(a).where(self._cscope(a, a.c.id == assignment_id)).values(**values, modified=datetime.now(UTC)))
        return res.rowcount > 0

    async def add_attachment(self, doctype: str, docname: str, file_id: str) -> dict[str, Any]:
        t = self._attachments
        row = {"tenant_id": self._tenant, "id": secrets.token_hex(16), "doctype": doctype, "docname": docname, "file_id": file_id,
               "owner": self._owner, "creation": datetime.now(UTC)}
        await self._session.execute(insert(t).values(**row))
        return self._collab_row(row)

    async def attachments(self, doctype: str, docname: str) -> list[dict[str, Any]]:
        t = self._attachments
        stmt = select(t).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == docname)).order_by(t.c.creation.asc(), t.c.id.asc())
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def get_attachment(self, attachment_id: str) -> dict[str, Any] | None:
        t = self._attachments
        row = (await self._session.execute(select(t).where(self._cscope(t, t.c.id == attachment_id)))).mappings().one_or_none()
        return self._collab_row(row) if row is not None else None

    async def attachment_of_file(self, file_id: str) -> dict[str, Any] | None:
        """À quel document ce fichier est-il joint ? (c'est ce qui donne le droit de le lire : celui de lire ce document)"""
        t = self._attachments
        row = (await self._session.execute(select(t).where(self._cscope(t, t.c.file_id == file_id)).limit(1))).mappings().one_or_none()
        return self._collab_row(row) if row is not None else None

    async def delete_attachment(self, attachment_id: str) -> bool:
        t = self._attachments
        return (await self._session.execute(delete(t).where(self._cscope(t, t.c.id == attachment_id)))).rowcount > 0

    async def remove_collaboration(self, doctype: str, docname: str) -> list[str]:
        """Le document disparaît : ses commentaires, ses assignations, ses pièces jointes et ses étiquettes aussi. Retourne les fichiers à libérer."""
        t = self._attachments
        files = [r["file_id"] for r in (await self._session.execute(select(t.c.file_id).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == docname)))).mappings().all()]
        for table in (self._attachments, self._comments, self._assignments, self._tags, self._shares):
            await self._session.execute(delete(table).where(self._cscope(table, table.c.doctype == doctype, table.c.docname == docname)))
        return files

    async def people(self, *, prefix: str, limit: int) -> list[str]:
        """Les identités vues dans ce tenant (propriétaires de documents, auteurs de commentaires, assignés), pour proposer une personne à assigner.
        Il n'y a pas d'annuaire d'utilisateurs ici : c'est ce que le tenant a déjà fait apparaître."""
        like = f"{self._like_escape(prefix)}%"
        sources = [
            select(self._t.c.owner.label("who")).where(and_(self._t.c.tenant_id == self._tenant, self._t.c.owner.ilike(like, escape="\\"))),
            select(self._comments.c.owner.label("who")).where(self._cscope(self._comments, self._comments.c.owner.ilike(like, escape="\\"))),
            select(self._assignments.c.assignee.label("who")).where(self._cscope(self._assignments, self._assignments.c.assignee.ilike(like, escape="\\"))),
        ]
        union = sources[0].union(*sources[1:]).subquery()
        stmt = select(union.c.who).order_by(union.c.who.asc()).limit(limit)
        return [r[0] for r in (await self._session.execute(stmt)).all()]

    # ── Permissions utilisateur et partages (permissions.py) ──
    async def permission_facts(self, scope: Scope, name: str | None) -> Facts:
        """Ce que l'interprète Python de `scope` doit savoir pour juger UNE valeur : les restrictions de l'utilisateur qui valent pour ce type,
        et si le document `name` lui est partagé au niveau de l'action. Deux lectures sous le tenant ; rien si le périmètre n'en a pas besoin."""
        if scope.user is None or not (scope.restrict or scope.share):
            return Facts()
        restrictions: dict[str, set[str]] = {}
        if scope.restrict:
            up = self._t
            applies = up.c.data["applies_to"].as_string()
            targets = sorted({t for t, _ in scope.restrict})
            stmt = select(up.c.data["allow"].as_string().label("allow"), up.c.data["for_value"].as_string().label("value")).where(
                self._scope(
                    up.c.doctype == USER_PERMISSION,
                    up.c.data["user"].as_string() == scope.user,
                    up.c.data["allow"].as_string().in_(targets),
                    or_(applies.is_(None), applies == "", applies == scope.doctype),
                )
            )
            for row in (await self._session.execute(stmt)).mappings():
                if row["allow"] is not None and row["value"] is not None:
                    restrictions.setdefault(row["allow"], set()).add(row["value"])
        shared = False
        if scope.share and name is not None and scope.doctype is not None:
            sh = self._shares
            conds = [sh.c.doctype == scope.doctype, sh.c.docname == name, sh.c.member == scope.user]
            if scope.action == "write":
                conds.append(sh.c.write == true())
            shared = (await self._session.execute(select(sh.c.member).where(self._cscope(sh, *conds)).limit(1))).first() is not None
        return Facts({k: frozenset(v) for k, v in restrictions.items()}, shared)

    async def restricted(self, scope: Scope) -> bool:
        """Une permission utilisateur vise-t-elle ce type pour `scope.user` (le type lui-même ou une cible de ses Liens) ? Alors son périmètre
        n'est pas « tout » même si un rôle le donne sans condition : `level == "all"` ne suffit plus à le dire (`/meta`, règles d'organisation)."""
        if scope.user is None or not scope.restrict:
            return False
        up = self._t
        applies = up.c.data["applies_to"].as_string()
        stmt = select(up.c.name).where(
            self._scope(
                up.c.doctype == USER_PERMISSION,
                up.c.data["user"].as_string() == scope.user,
                up.c.data["allow"].as_string().in_(sorted({t for t, _ in scope.restrict})),
                or_(applies.is_(None), applies == "", applies == scope.doctype),
            )
        ).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def share_level(self, doctype: str, member: str) -> str | None:
        """Le plus haut niveau de partage de ce type avec ce membre : « write », « read », ou `None` (aucun document partagé)."""
        sh = self._shares
        stmt = select(func.max(case((sh.c.write == true(), 1), else_=0))).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.member == member))
        found = (await self._session.execute(stmt)).scalar_one_or_none()
        return None if found is None else "write" if found else "read"

    async def shares(self, doctype: str, docname: str) -> list[dict[str, Any]]:
        """Les partages d'un document (le service a jugé que l'appelant peut l'ÉCRIRE)."""
        sh = self._shares
        stmt = select(sh).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.docname == docname)).order_by(sh.c.creation.asc(), sh.c.member.asc())
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings()]

    async def put_share(self, doctype: str, docname: str, member: str, *, write: bool) -> None:
        """Partage (ou change le niveau d'un partage existant) en une instruction : sûr sous concurrence."""
        sh = self._shares
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        row = {"tenant_id": self._tenant, "doctype": doctype, "docname": docname, "member": member, "write": write,
               "owner": self._owner, "creation": datetime.now(UTC)}
        stmt = insert_for(sh).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=[sh.c.tenant_id, sh.c.doctype, sh.c.docname, sh.c.member], set_={"write": stmt.excluded.write})
        await self._session.execute(stmt)

    async def remove_share(self, doctype: str, docname: str, member: str) -> bool:
        sh = self._shares
        stmt = delete(sh).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.docname == docname, sh.c.member == member))
        return (await self._session.execute(stmt)).rowcount > 0

    async def shared_with(self, member: str, *, limit: int) -> list[dict[str, Any]]:
        """« Partagés avec moi » : les documents qu'on a partagés avec ce membre, les plus récents d'abord (seulement ceux qui existent)."""
        sh, d = self._shares, self._t
        stmt = (
            select(sh.c.doctype, sh.c.docname, sh.c.write, sh.c.owner, sh.c.creation, d.c.data)
            .select_from(sh.join(d, and_(d.c.tenant_id == sh.c.tenant_id, d.c.doctype == sh.c.doctype, d.c.name == sh.c.docname)))
            .where(self._cscope(sh, sh.c.member == member))
            .order_by(sh.c.creation.desc(), sh.c.doctype.asc(), sh.c.docname.asc())
            .limit(limit)
        )
        out = []
        for r in (await self._session.execute(stmt)).mappings():
            out.append({"doctype": r["doctype"], "name": r["docname"], "write": bool(r["write"]), "owner": r["owner"],
                        "creation": r["creation"].isoformat() if isinstance(r["creation"], datetime) else r["creation"], "data": r["data"]})
        return out

    # ── Étiquettes (`tags.py` ; qui les voit et qui les pose : `collaboration.py`) ──
    # Comme la collaboration, ces méthodes n'imposent que le tenant : le service a lu le document avec le périmètre de l'appelant avant.
    # Celles qui parcourent PLUSIEURS documents (`tag_spelling`, `tag_counts`) joignent `xdt_document` sous le périmètre de lecture.
    async def tags_of(self, doctype: str, names: Sequence[str]) -> dict[str, list[str]]:
        """Les étiquettes de chacun de ces documents, dans l'ordre où elles ont été posées."""
        t = self._tags
        out: dict[str, list[str]] = {n: [] for n in names}
        wanted = list(out)
        for i in range(0, len(wanted), UNION_CHUNK):
            stmt = (
                select(t.c.docname, t.c.tag)
                .where(self._cscope(t, t.c.doctype == doctype, t.c.docname.in_(wanted[i : i + UNION_CHUNK])))
                .order_by(t.c.creation.asc(), t.c.folded.asc())
            )
            for row in (await self._session.execute(stmt)).mappings():
                out[row["docname"]].append(row["tag"])
        return out

    async def add_tag(self, doctype: str, docname: str, tag: str) -> bool:
        """Pose l'étiquette (`ON CONFLICT DO NOTHING` sur la forme repliée : une seule instruction, sûre sous concurrence). Dit si elle était absente."""
        t = self._tags
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        row = {"tenant_id": self._tenant, "doctype": doctype, "docname": docname, "folded": tag.casefold(), "tag": tag,
               "owner": self._owner, "creation": datetime.now(UTC)}
        stmt = insert_for(t).values(**row).on_conflict_do_nothing(index_elements=[t.c.tenant_id, t.c.doctype, t.c.docname, t.c.folded])
        return (await self._session.execute(stmt)).rowcount > 0

    async def remove_tag(self, doctype: str, docname: str, tag: str) -> bool:
        """Retire l'étiquette, quelle que soit la casse écrite. Dit si le document la portait."""
        t = self._tags
        stmt = delete(t).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == docname, t.c.folded == tag.casefold()))
        return (await self._session.execute(stmt)).rowcount > 0

    async def tag_spelling(self, defn: DocTypeDef, tag: str, *, scope: Scope) -> str | None:
        """L'écriture déjà en usage de cette étiquette dans ce type (« Urgent » quand on tape « urgent »), parmi les documents que
        l'appelant LIT : l'écriture prise sur un document invisible trahirait qu'il porte l'étiquette."""
        await self._know_restrictions(scope)
        t, d = self._tags, self._t
        stmt = (
            select(t.c.tag)
            .select_from(t.join(d, and_(d.c.tenant_id == t.c.tenant_id, d.c.doctype == t.c.doctype, d.c.name == t.c.docname)))
            .where(self._cscope(t, t.c.doctype == defn.name, t.c.folded == tag.casefold()), self._scope(d.c.doctype == defn.name, scope=scope))
            .order_by(t.c.creation.asc(), t.c.docname.asc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def tag_counts(self, defn: DocTypeDef, *, filters: Mapping[str, Any], scope: Scope, q: str = "", limit: int) -> list[dict[str, Any]]:
        """Les étiquettes des documents que l'appelant LIT et que `filters` retient, chacune avec son nombre de documents, les plus
        fréquentes d'abord. `q` : celles dont la forme repliée contient ce texte (la saisie d'une étiquette, la barre latérale d'une liste)."""
        await self._know_restrictions(scope)
        t, d = self._tags, self._t
        n = func.count().label("count")
        where = [self._cscope(t), self._scope(*self._filter_conds(defn, filters), scope=scope)]
        if q:
            where.append(t.c.folded.like("%" + self._like_escape(q.casefold()) + "%", escape="\\"))
        stmt = (
            # Deux écritures d'une même étiquette ne coexistent que par une pose concurrente ou hors du périmètre de l'un : une seule est montrée.
            select(func.min(t.c.tag).label("tag"), n)
            .select_from(t.join(d, and_(d.c.tenant_id == t.c.tenant_id, d.c.doctype == t.c.doctype, d.c.name == t.c.docname)))
            .where(*where)
            .group_by(t.c.folded)
            .order_by(n.desc(), t.c.folded.asc())
            .limit(limit)
        )
        return [{"tag": r["tag"], "count": r["count"]} for r in (await self._session.execute(stmt)).mappings()]

    async def has_tags(self, defn: DocTypeDef, *, scope: Scope) -> bool:
        """Un document que l'appelant LIT porte-t-il au moins une étiquette ? (`EXISTS … LIMIT 1` : la liste le demande à chaque ouverture, le
        compte complet de `tag_counts` n'y sert à rien.)"""
        await self._know_restrictions(scope)
        t, d = self._tags, self._t
        stmt = (
            select(t.c.docname)
            .select_from(t.join(d, and_(d.c.tenant_id == t.c.tenant_id, d.c.doctype == t.c.doctype, d.c.name == t.c.docname)))
            .where(self._cscope(t, t.c.doctype == defn.name), self._scope(d.c.doctype == defn.name, scope=scope))
            .limit(1)
        )
        return (await self._session.execute(stmt)).first() is not None

    def _tag_cond(self, value: Any) -> Any:
        """Le filtre `_tag` (validé par `builder._tag_filter`) : `EXISTS` d'une étiquette du document, `NOT EXISTS` pour `!=`. La table est
        aliasée : `tag_counts` joint déjà `xdt_tag`, et la sous-requête doit se corréler au DOCUMENT, jamais à cette jointure."""
        t = self._tags.alias("tag_filter")
        if isinstance(value, Filter):
            wanted = t.c.folded.in_([v.casefold() for v in value.value]) if value.op == "in" else t.c.folded == value.value.casefold()
        else:
            wanted = t.c.folded == value.casefold()
        found = exists().where(t.c.tenant_id == self._tenant, t.c.doctype == self._t.c.doctype, t.c.docname == self._t.c.name, wanted)
        return ~found if isinstance(value, Filter) and value.op == "!=" else found

    @staticmethod
    def _collab_row(row: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in dict(row).items() if k != "tenant_id"}
        for key in ("creation", "modified"):
            if isinstance(out.get(key), datetime):
                out[key] = (out[key] if out[key].tzinfo else out[key].replace(tzinfo=UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return out

    async def next_number(self, doctype: str, series_key: str) -> int:
        """Prochain numéro d'une série, atomiquement : 1 à la première demande, puis +1 (D7).

        Une seule instruction `INSERT … ON CONFLICT DO UPDATE … RETURNING` : la création du compteur et son incrément ne
        peuvent pas se croiser entre deux appels concurrents (pas de « lire puis écrire »). Elle s'exécute dans la
        transaction de l'appelant : un document refusé ou une erreur après coup annule aussi son numéro (pas de trou), et
        les créations simultanées d'une même série s'enchaînent sur le verrou de la ligne du compteur jusqu'au commit.
        """
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        n = self._naming
        stmt = (
            insert_for(n)
            .values(tenant_id=self._tenant, doctype=doctype, series_key=series_key, last_number=1)
            .on_conflict_do_update(
                index_elements=[n.c.tenant_id, n.c.doctype, n.c.series_key],
                set_={"last_number": n.c.last_number + 1},
            )
            .returning(n.c.last_number)
        )
        return (await self._session.execute(stmt)).scalar_one()

    # ── Interne ───────────────────────────────────────────────
    def _scope(self, *conds: Any, scope: Scope | None = None) -> Any:
        """Point de passage obligé : impose le tenant (et, si fourni, le périmètre de permission)."""
        parts = [self._t.c.tenant_id == self._tenant, *conds]
        if scope is not None:
            parts.append(self._permission_clause(scope))
        return and_(*parts)

    def _trscope(self, *conds: Any, scope: Scope | None = None) -> Any:
        """Le point de passage de la corbeille : le tenant est imposé, et le périmètre de lecture si fourni (sur le document tel qu'il était)."""
        parts = [self._trash.c.tenant_id == self._tenant, *conds]
        if scope is not None:
            parts.append(self._permission_clause(scope, self._trash))
        return and_(*parts)

    def _vscope(self, *conds: Any) -> Any:
        """Le point de passage de l'historique : le tenant est imposé, comme `_scope` le fait pour les documents."""
        return and_(self._versions.c.tenant_id == self._tenant, *conds)

    def _svscope(self, *conds: Any) -> Any:
        """Le point de passage des vues sauvegardées : le tenant est imposé, jamais ceux d'un autre tenant."""
        return and_(self._views.c.tenant_id == self._tenant, *conds)

    def _ovscope(self, *conds: Any) -> Any:
        """Le point de passage des habillages : le tenant est imposé, jamais ceux d'un autre tenant."""
        return and_(self._overrides.c.tenant_id == self._tenant, *conds)

    @staticmethod
    def _override(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "kind": row["kind"],
            "target": row["target"],
            "owner": row["owner"],
            "config": dict(row["config"]),
            "creation": _utc(row["creation"]).isoformat(),
            "modified": _utc(row["modified"]).isoformat(),
        }

    @staticmethod
    def _saved_view(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "name": row["name"],
            "label": row["label"],
            "kind": row["kind"],
            "config": dict(row["config"]),
            "is_default": bool(row["is_default"]),
            "owner": row["owner"],
            "creation": _utc(row["creation"]).isoformat(),
            "modified": _utc(row["modified"]).isoformat(),
        }

    @staticmethod
    def _version(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "version": row["version"],
            "action": row["action"],
            "user": row["changed_by"],
            "owner": row["doc_owner"],
            "creation": _utc(row["creation"]).isoformat(),
            "changes": dict(row["changes"]),
        }

    def _permission_clause(self, scope: Scope, table: Any = None) -> Any:
        """Le périmètre en SQL : (rôles ET restrictions de l'utilisateur) OU documents partagés avec lui. L'équivalent Python est
        `Scope.allows` ; `test_permissions_matrix.py` compare les deux à un oracle.

        `table` : une autre table qui porte les mêmes colonnes `owner`, `name` et `data` (la corbeille). Les partages n'y jouent
        pas : ils disparaissent avec le document."""
        t = self._t if table is None else table
        if scope.unrestricted:
            role: Any = true()
        elif scope.clauses:
            ors = []
            for clause in scope.clauses:
                parts = []
                if clause.owner is not None:
                    parts.append(t.c.owner == clause.owner)
                if clause.match is not None:
                    # Les champs de `match` sont validés (schema.MATCHABLE_TYPES) : tous textuels.
                    parts.append(t.c.data[clause.match[0]].as_string() == clause.match[1])
                ors.append(and_(*parts))
            role = or_(*ors)
        else:
            role = false()
        if scope.restrict and scope.granted:
            role = and_(role, *self._restriction_conds(scope, t))
        if scope.share and scope.user is not None and table is None:
            return or_(role, self._shared_cond(scope))
        return role

    def _user_permission_rows(self, scope: Scope, target: str) -> Any:
        """Les valeurs permises de `target` pour l'utilisateur, sur ce type : les documents `User Permission` qui le visent (sans `applies_to`,
        ou avec celui de ce type). Lus en sous-requête, sous le tenant, jamais dans le périmètre de l'appelant (c'est la règle, pas une donnée)."""
        up = self._t.alias("user_permission")
        applies = up.c.data["applies_to"].as_string()
        return select(up.c.data["for_value"].as_string()).where(
            up.c.tenant_id == self._tenant,
            up.c.doctype == USER_PERMISSION,
            up.c.data["user"].as_string() == scope.user,
            up.c.data["allow"].as_string() == target,
            or_(applies.is_(None), applies == "", applies == scope.doctype),
        )

    async def _know_restrictions(self, *scopes: Scope | None) -> None:
        """Lit, UNE fois par transaction et par utilisateur, les cibles de ses permissions utilisateur : `_restriction_conds` ne bâtit la clause
        que pour elles. Une lecture sous le tenant (la clé primaire borne au type `User Permission`), jamais dans le périmètre de l'appelant —
        c'est la règle, pas une donnée. Écrire une permission utilisateur dans la transaction oublie ce savoir (`_restrictions_changed`) : la
        lecture suivante le relit. Sans lui, toutes les cibles possibles sont bâties, comme avant : jamais moins sûr, seulement plus lent."""
        for scope in scopes:
            if scope is None or scope.user is None or not scope.restrict or not scope.granted or scope.user in self._restrictions:
                continue
            up = self._t
            stmt = select(up.c.data["allow"].as_string(), up.c.data["applies_to"].as_string()).where(
                self._scope(up.c.doctype == USER_PERMISSION, up.c.data["user"].as_string() == scope.user)
            )
            rows = (await self._session.execute(stmt)).all()
            self._restrictions[scope.user] = frozenset((allow, applies or "") for allow, applies in rows if allow is not None)

    def _restrictions_changed(self, doctype: str) -> None:
        """Une permission utilisateur vient d'être écrite dans cette transaction : ce qu'on savait des cibles est périmé."""
        if doctype == USER_PERMISSION:
            self._restrictions.clear()

    def _restriction_conds(self, scope: Scope, table: Any = None) -> list[Any]:
        """Pour chaque champ qu'une restriction peut viser : aucune restriction sur sa cible, ou une valeur vide, ou une valeur permise.

        Une cible sur laquelle l'utilisateur n'a AUCUNE permission pour ce type (`_know_restrictions`) donnerait une condition toujours vraie
        (« aucune restriction sur sa cible ») : elle n'est pas bâtie. Le prédicat est le même, l'instruction n'a plus deux sous-requêtes par
        champ Lien du type — créer une pièce de stock de 300 lignes, qui lit chaque article, passe de 8,4 s à 1,3 s sous SQLite
        (traoreera/erp, 1.7)."""
        t = self._t if table is None else table
        known = self._restrictions.get(scope.user) if scope.user is not None else None
        conds = []
        for target, fieldname in scope.restrict:
            if known is not None and not any(allow == target and applies in ("", scope.doctype) for allow, applies in known):
                continue
            rows = self._user_permission_rows(scope, target)
            value = t.c.name if fieldname is None else t.c.data[fieldname].as_string()
            conds.append(or_(~exists(rows), value.is_(None), value == "", value.in_(rows)))
        return conds

    def _shared_cond(self, scope: Scope) -> Any:
        sh = self._shares
        wanted = [sh.c.write == true()] if scope.action == "write" else []
        return exists().where(
            sh.c.tenant_id == self._tenant, sh.c.doctype == self._t.c.doctype, sh.c.docname == self._t.c.name, sh.c.member == scope.user, *wanted
        )

    def _filter_conds(self, defn: DocTypeDef, filters: Mapping[str, Any]) -> list[Any]:
        """Les conditions du DocType et de ses filtres (déjà validés par type). Partagées par la liste et les agrégats."""
        conds = [self._t.c.doctype == defn.name]
        fields = defn.field_map
        for fieldname, value in filters.items():
            if fieldname == TAG_FILTER:
                conds.append(self._tag_cond(value))
                continue
            # Un filtre de LIGNE porte tout ce qu'il faut pour être bâti (`RowFilter`) : la clé `items.article` ne
            # désigne aucun champ du document, et c'est la valeur validée qui dit sur quoi il porte.
            if isinstance(value, RowFilter):
                conds.append(self._row_cond(value))
                continue
            if fieldname not in SYSTEM_FILTERS and fieldname not in fields:
                raise ValidationFailed(f"filtre sur un champ inconnu : {fieldname!r}")
            # Les colonnes système (`name`, `docstatus`) se filtrent comme un champ du type indiqué (SYSTEM_FILTERS).
            expr = self._t.c[fieldname] if fieldname in SYSTEM_FILTERS else self._json_expr(defn, fieldname)
            ftype = SYSTEM_FILTERS[fieldname] if fieldname in SYSTEM_FILTERS else fields[fieldname].fieldtype
            value = _typed(ftype, value)
            if isinstance(value, Filter):
                conds.append(self._filter(expr, value, ftype, fieldname))
            else:
                conds.append(expr.is_(None) if value is None else expr == value)
        return conds

    def _group_expr(self, defn: DocTypeDef, group: Group) -> Any:
        """La clé de regroupement. Un instant système se découpe en UTC (`creation`, `modified`), une date en texte ISO."""
        if group.field in SYSTEM_CATEGORIES:
            return self._t.c[group.field]
        bucket = group.bucket
        if group.field in SYSTEM_TIMES:
            column = self._t.c[group.field]
            if self._session.get_bind().dialect.name == "postgresql":
                # Les formats viennent d'une liste fermée (aucune valeur du client) : inscrits dans le SQL, pas liés.
                fmt = literal_column({"year": "'YYYY'", "month": "'YYYY-MM'", "day": "'YYYY-MM-DD'"}[bucket or "month"])
                return func.to_char(func.timezone(literal_column("'UTC'"), column), fmt)
            return func.strftime(literal_column({"year": "'%Y'", "month": "'%Y-%m'", "day": "'%Y-%m-%d'"}[bucket or "month"]), column)
        node = self._t.c.data[group.field]
        match defn.field_map[group.field].fieldtype:
            case "Date" | "Datetime":
                # Les dates (et les instants UTC, `AAAA-MM-JJThh…`) sont stockées en `AAAA-MM-JJ` (forme canonique imposée à l'écriture) : le début de la chaîne EST le découpage.
                return func.substr(node.as_string(), 1, BUCKET_WIDTH[bucket or "month"])
            case "Boolean":
                return node.as_boolean()
            case _:
                return node.as_string()

    def _metric_expr(self, defn: DocTypeDef, metric: Metric) -> Any:
        if metric.function == "count":
            return func.count()
        # Number en flottant ; Decimal en NUMERIC (exact sur PostgreSQL, en double sur SQLite : voir `_json_expr`).
        return getattr(func, metric.function)(self._json_expr(defn, str(metric.field)))

    def _json_expr(self, defn: DocTypeDef, fieldname: str) -> Any:
        # Le nom de champ a été validé contre la définition avant d'arriver ici.
        return self._typed_node(self._t.c.data[fieldname], defn.field_map[fieldname])

    @staticmethod
    def _typed_node(node: Any, field: Any) -> Any:
        """Un nœud JSON lu selon le TYPE de son champ. `as_*` : opérateurs JSON portables (JSON_EXTRACT sur SQLite,
        ->> sur PostgreSQL). Le nœud vient du document (`data[champ]`) ou d'une LIGNE de table (`_row_cond`) : les
        conversions sont les mêmes, et n'ont donc qu'un seul endroit."""
        match field.fieldtype:
            case "Number" | "Rating" | "Percent":
                return node.as_float()
            case "Int" | "Duration":
                return node.as_integer()
            case "Decimal" | "Currency":
                # Exact sur PostgreSQL (NUMERIC). SQLite n'a pas de décimal : il compare en double, exact jusqu'à 15 chiffres.
                return node.as_numeric(MAX_DIGITS, field.decimals)
            case "Boolean":
                return node.as_boolean()
            case _:
                return node.as_string()

    def _row_cond(self, rf: RowFilter) -> Any:
        """« AU MOINS UNE ligne vérifie » : un EXISTS sur les lignes de la table JSON (traoreera/doctype#58).

        Un EXISTS, et non une jointure : un document dont DEUX lignes répondent ne doit paraître qu'une fois dans la
        liste (et ne compter qu'une fois dans un agrégat). Les deux bases déroulent un tableau JSON avec deux fonctions
        différentes — c'est le seul écart —, tandis que la CONVERSION de la valeur (`_typed_node`) et l'OPÉRATEUR
        (`_filter`) sont ceux d'un champ de premier niveau : un filtre de ligne n'a pas de sémantique à lui, sauf
        l'existentiel. Une table absente ou vide ne donne aucune ligne, donc aucun document : les deux fonctions
        rendent zéro ligne sur NULL.
        """
        if self._session.get_bind().dialect.name == "postgresql":
            source = func.jsonb_array_elements(cast(self._t.c.data[rf.table].as_json(), JSONB))
        else:
            source = func.json_each(self._t.c.data, f"$.{rf.table}")
        rows = source.table_valued(column("value", JSON), joins_implicitly=True)
        expr = self._typed_node(rows.c.value[rf.field.fieldname], rf.field)
        test = _typed(rf.field.fieldtype, rf.test)
        if isinstance(test, Filter):
            cond = self._filter(expr, test, rf.field.fieldtype, f"{rf.table}.{rf.field.fieldname}")
        else:
            cond = expr.is_(None) if test is None else expr == test
        return exists(select(literal(1)).select_from(rows).where(cond))

    @staticmethod
    def _like_escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _filter(self, expr: Any, f: Filter, ftype: str, fieldname: str) -> Any:
        if f.op not in FILTER_OPS[ftype] or f.op == "=":
            raise ValidationFailed(f"opérateur {f.op!r} impossible sur {fieldname!r} ({ftype})")
        v = f.value
        match f.op:
            case "!=":
                # Un document sans valeur est « différent » (comme `!=` dans une condition) : SQL l'exclurait sinon.
                return or_(expr != v, expr.is_(None))
            case "like":
                return expr.ilike("%" + self._like_escape(v) + "%", escape="\\")
            case ">":
                return expr > v
            case ">=":
                return expr >= v
            case "<":
                return expr < v
            case "<=":
                return expr <= v
            case "in":
                return expr.in_(v) if v else false()
        raise ValidationFailed(f"opérateur inconnu {f.op!r}")  # pragma: no cover

    def _sort_expr(self, defn: DocTypeDef, order_by: str) -> Any:
        if order_by in SYSTEM_SORTABLE:
            return self._t.c[order_by]
        if order_by in defn.field_map:
            return self._json_expr(defn, order_by)
        raise ValidationFailed(f"tri impossible sur {order_by!r}")

    @staticmethod
    def _doc(row: Mapping[str, Any]) -> StoredDoc:
        return StoredDoc(
            doctype=row["doctype"],
            name=row["name"],
            data=dict(row["data"]),
            owner=row["owner"],
            creation=_utc(row["creation"]),
            modified=_utc(row["modified"]),
            version=row["version"],
            docstatus=row["docstatus"],
            amended_from=row["amended_from"],
            workflow_state=row.get("workflow_state"),
        )
