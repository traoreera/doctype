"""Les lectures : get, list, find, agrégats, recherche."""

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

from .qbase import *  # noqa: F401,F403
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _Reads:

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
        group2: Group | None = None,
    ) -> tuple[list[tuple[Any, ...]], bool]:
        """Compte ou additionne les documents du périmètre `scope`, regroupés ou non. Retourne `(lignes, tronqué)`.

        Une ligne est `(clé, *mesures)` avec un regroupement — `(clé1, clé2, *mesures)` à deux axes (`group_by` + `group_by2`, la
        matrice d'une balance) — `(*mesures)` sans. `keys` : la fenêtre de temps (ses clés bornent l'axe temporel, voir
        `aggregation.window`). Les filtres sont ceux de la liste. Le périmètre de lecture de l'appelant s'applique comme à la
        liste : on ne compte que ce qu'il pourrait ouvrir.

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

        groups = [g for g in (group, group2) if g is not None]
        exprs = [self._group_expr(defn, g) for g in groups]
        for g, e in zip(groups, exprs, strict=True):
            if g.is_time:
                conds.append(e.is_not(None))  # un document sans date n'a pas de place sur une ligne de temps
                if keys:
                    conds.append(e.between(keys[0], keys[-1]))
        stmt = select(*exprs, *cols).where(self._scope(*conds, scope=scope)).group_by(*exprs)
        if group2 is None:
            if group.is_time:
                stmt = stmt.order_by(exprs[0].desc())  # tronquer garde les périodes les plus récentes
            else:
                stmt = stmt.order_by(cols[0].desc().nulls_last(), exprs[0].asc().nulls_last())  # les plus gros groupes d'abord
        else:
            time_expr = next((e for g, e in zip(groups, exprs, strict=True) if g.is_time), None)
            lead = [time_expr.desc()] if time_expr is not None else [cols[0].desc().nulls_last()]
            stmt = stmt.order_by(*lead, *(e.asc().nulls_last() for e in exprs))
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
