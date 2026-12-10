"""La corbeille : page, restauration, purge."""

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


class _Trash:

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
