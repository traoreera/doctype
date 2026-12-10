"""Couche de requêtes unique (D3, annexe A). Aucune requête ne se construit ailleurs.

Découpée en mixins par domaine (process/architecture.md) : q_reads, q_writes, q_trash, q_refs, q_unique,
q_versions, q_viewstore, q_filestore, q_collabstore, q_aclstore, q_tagsstore, q_series, q_sql — plus qbase.py
pour les types partagés. Ce fichier garde la façade `Query` et son constructeur.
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

from .qbase import *  # noqa: F401,F403
from .q_reads import _Reads
from .q_writes import _Writes
from .q_trash import _Trash
from .q_refs import _Refs
from .q_unique import _Unique
from .q_versions import _Versions
from .q_viewstore import _ViewStore
from .q_filestore import _FileStore
from .q_collabstore import _CollabStore
from .q_aclstore import _AclStore
from .q_tagsstore import _TagsStore
from .q_series import _Series
from .q_backup import _BackupStore
from .q_sql import _Sql


class Query(_Sql, _Reads, _Writes, _Trash, _Refs, _Unique, _Versions, _ViewStore, _FileStore, _CollabStore, _AclStore, _TagsStore, _Series, _BackupStore):
    def __init__(self, session: AsyncSession, ctx: RequestContext, tables: SystemTables) -> None:
        if not isinstance(ctx, RequestContext):
            raise TypeError("Query exige un RequestContext")
        self._session = session
        self._tenant = ctx.tenant_id
        self._owner = ctx.owner_id
        self._tables = tables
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

