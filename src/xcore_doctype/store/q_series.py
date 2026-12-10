"""Les séries de nommage."""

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


class _Series:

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

