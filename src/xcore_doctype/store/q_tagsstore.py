"""Les étiquettes."""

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


class _TagsStore:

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
