"""La table d'unicité (xdt_unique)."""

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


class _Unique:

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

