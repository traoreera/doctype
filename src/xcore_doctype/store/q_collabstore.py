"""La collaboration : commentaires, assignations, pièces jointes, personnes."""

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


class _CollabStore:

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

