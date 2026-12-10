"""Les DocTypes virtuels (sources en lecture) et la fabrique de Query."""

from __future__ import annotations

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from decimal import Decimal, localcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from functools import cached_property
from types import MappingProxyType
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Protocol, Sequence, overload

from xcore_doctype.core import compute, fieldtypes, integrity

from xcore_doctype.features import aggregation, memory
from xcore_doctype.core.builder import NO_RULES, NO_WORKFLOW_RULES, CompiledDocType, FormRules, WorkflowRules, required_defaults, same_value
from xcore_doctype.core.expr import evaluate
from xcore_doctype.core.decimals import MAX_DIGITS, canonical
from xcore_doctype.security.context import RequestContext
from xcore_doctype.store.rls import bind_tenant
from xcore_doctype.store.tables import SystemTables
from xcore_doctype.core.errors import (
    AlreadyExists,
    DoctypeError,
    DocumentCited,
    FieldNotReadable,
    FieldNotWritable,
    DocumentInUse,
    DocumentLocked,
    DocumentValidationError,
    InvalidDefinition,
    InvalidDocStatus,
    NotFound,
    PermissionDenied,
    ValidationFailed,
    VersionConflict,
)
from xcore_doctype.document.hooks import ActionHooks, HookEvent, HookRegistry, HookSettings
from xcore_doctype.features.notifications.notification_rules import DocEvent
from xcore_doctype.features.files.files import ATTACHMENT_FIELD
from xcore_doctype.security.permissions import ACTIONS, EVERY_FIELD, Action, Facts, FieldAccess, Scope, field_access, require, scope_for, stored_kind, within_restrictions
from xcore_doctype.features.notifications.presence import Presence
from xcore_doctype.store.query import CANCELLED, DRAFT, STATUS_WORDS, SUBMITTED, SYSTEM_SORTABLE, Query, StoredDoc, UniqueViolation
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.mapping import already_done, map_document, nothing_left
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, LINK_FILTER_REF, MAX_MAPPING_SOURCES, TODAY, DocTypeDef, FieldDef, NamingField, NamingTemplate
from xcore_doctype.security.sealing import MASK, PREFIX as SEALED_PREFIX, Sealer
from xcore_doctype.features.sources import DocumentSource, DocumentSources
from xcore_doctype.features.overrides import (
    KIND_DASHBOARD,
    KIND_DASHBOARD_USER,
    KIND_FORM,
    KIND_WORKFLOW,
    KIND_WORKSPACE,
    KIND_WORKSPACE_USER,
    apply_dashboard_override,
    apply_form_override,
    apply_workflow_override,
    effective_workflow,
    workflow_grant_choices,
    changed_rules,
    form_base,
    form_rules,
    keep_hidden,
    validate_dashboard_override,
    validate_form_override,
    user_target,
    validate_workflow_override,
    validate_workspace_override,
    workflow_rules,
    workspace_from_override,
)
from xcore_doctype.features.workspaces import (
    WorkspaceDef,
    module_label,
    parse_workspace,
    with_contributions,
    ChartBlock,
    ExtensionBlock,
    HeaderBlock,
    LinksCardBlock,
    NumberCardBlock,
    ParagraphBlock,
    QuickListBlock,
    ShortcutBlock,
    SpacerBlock,
)
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.workflows.flows import NoFlows
from xcore_doctype.features.notifications.realtime import NoRealtime
from xcore_doctype.core.versions import diff, snapshot

from .common import *  # noqa: F401,F403


class _Virtual:

    # ── DocTypes virtuels (sources.py) ────────────────────────
    def _source(self, compiled: CompiledDocType) -> DocumentSource | None:
        """La source d'un DocType virtuel, `None` pour un DocType ordinaire. Une source non enregistrée REFUSE la requête (503), jamais un résultat vide :
        une liste de rôles qui s'afficherait vide parce que le plugin est arrêté serait pire qu'une erreur."""
        name = compiled.definition.source
        if name is None:
            return None
        found = self._sources.get(name) if self._sources is not None else None
        if found is None:
            self._log.error("document source unavailable, request refused", doctype=compiled.definition.name, source=name)
            raise DoctypeError("source_unavailable", "la source de ce DocType est indisponible", status=503)
        return found

    async def _call_source(self, compiled: CompiledDocType, call: Awaitable[Any]) -> Any:
        """Un appel à la source : ses erreurs du moteur passent telles quelles, tout autre échec est une panne de la source (502, rien du détail ne sort)."""
        try:
            return await call
        except DoctypeError:
            raise
        except Exception as e:  # noqa: BLE001 - la source est un plugin : son exception ne doit pas fuiter (SQL, URL, jeton…)
            self._log.error("document source failed", doctype=compiled.definition.name, source=compiled.definition.source, error=repr(e))
            raise DoctypeError("source_failed", "la source de ce DocType ne répond pas", status=502) from None

    def _checked(self, compiled: CompiledDocType, doc: Any) -> StoredDoc:
        if not isinstance(doc, StoredDoc) or doc.doctype != compiled.definition.name or not isinstance(doc.data, dict):
            self._log.error("document source answered something unexpected", doctype=compiled.definition.name, source=compiled.definition.source)
            raise DoctypeError("source_invalid", "la source de ce DocType a répondu de travers", status=502)
        return doc

    async def _source_docs(self, ctx: RequestContext, compiled: CompiledDocType, source: DocumentSource) -> list[StoredDoc]:
        docs = await self._call_source(compiled, source.fetch_all(ctx, compiled.definition))
        return [self._checked(compiled, d) for d in docs]

    async def _peek(
        self, ctx: RequestContext, compiled: CompiledDocType, q: Query | None, name: str, scope: Scope, source: DocumentSource | None = None
    ) -> StoredDoc | None:
        """Un document que `scope` permet de LIRE, ou `None` : dans la table générique (`q`) ou chez la source du DocType virtuel. Un document hors
        périmètre est « introuvable » dans les deux cas."""
        source = source or self._source(compiled)
        if source is None:
            assert q is not None
            return await q.get(compiled.definition.name, name, scope=scope)
        if not isinstance(name, str):
            return None
        doc = await self._call_source(compiled, source.fetch(ctx, compiled.definition, name))
        if doc is None:
            return None
        doc = self._checked(compiled, doc)
        return doc if scope.allows(doc.owner, doc.data) else None

    async def _existing(self, ctx: RequestContext, compiled: CompiledDocType, q: Query | None, names: Sequence[str], scope: Scope) -> set[str]:
        """Parmi `names`, ceux qui existent ET que `scope` permet de lire (contrôle d'un champ Link), où que vive le DocType ciblé."""
        source = self._source(compiled)
        if source is None:
            assert q is not None
            return await q.existing_names(compiled.definition.name, names, scope=scope, lock=True)
        wanted = set(names)
        return {d.name for d in memory.visible(await self._source_docs(ctx, compiled, source), scope) if d.name in wanted}

    async def read_document(self, ctx: RequestContext, q: Query, doctype: str, name: str, scope: Scope) -> StoredDoc | None:
        """Pour la collaboration et les fichiers : le document, s'il est lisible, quel que soit son stockage."""
        return await self._peek(ctx, self._registry.get(doctype), q, name, scope)

    async def existing_documents(self, ctx: RequestContext, q: Query, doctype: str, names: Sequence[str], scope: Scope) -> set[str]:
        compiled = self._registry.get(doctype)
        if self._source(compiled) is None:
            return await q.existing_names(doctype, set(names), scope=scope)  # sans verrou : on ne fait que LIRE
        return await self._existing(ctx, compiled, q, names, scope)

    async def _create_virtual(self, ctx: RequestContext, compiled: CompiledDocType, scope: Scope, data: Any, source: DocumentSource) -> dict[str, Any]:
        """Création chez la source : schéma strict, périmètre d'écriture et liens vérifiés ICI, puis la source applique à sa vérité (et la revérifie).
        Aucune connexion n'est tenue pendant l'appel de la source (elle peut appeler un autre plugin, voire écrire dans la même base)."""
        finalize = self._finalizer(compiled, scope, ctx.owner_id)
        rules = await self._form_rules(ctx, compiled)
        access = self._access(ctx, compiled)
        data = self._guard_fields(access, compiled, data, None)
        clean = finalize(self._with_today(compiled, self._with_defaults(compiled, data, rules)), rules=rules)
        if access.read_only:
            self._check_field_writes(access, compiled, clean, self._server_defaults(access, compiled, data, rules), sent=data)
        async with self._query(ctx) as q:
            await self._check_links(ctx, q, compiled, clean, None)
            await self._check_link_filters(ctx, q, compiled, clean, None)
        doc = self._checked(compiled, await self._call_source(compiled, source.insert(ctx, compiled.definition, clean)))
        return self._present(doc, ctx)

    async def _update_virtual(
        self, ctx: RequestContext, compiled: CompiledDocType, write: Scope, current: StoredDoc, data: Any, version: int, source: DocumentSource
    ) -> dict[str, Any]:
        finalize = self._finalizer(compiled, write, current.owner)
        access = self._access(ctx, compiled)
        clean = finalize(self._guard_fields(access, compiled, data, current.data), old=current.data, rules=await self._form_rules(ctx, compiled))
        self._check_field_writes(access, compiled, clean, current.data)
        async with self._query(ctx) as q:
            await self._check_links(ctx, q, compiled, clean, current.data)
            await self._check_link_filters(ctx, q, compiled, clean, current.data)
        doc = self._checked(compiled, await self._call_source(compiled, source.update(ctx, compiled.definition, current.name, clean, version)))
        return self._present(doc, ctx)

    @asynccontextmanager
    async def _query(self, ctx: RequestContext) -> AsyncIterator[Query]:
        # `session()` commite à la sortie du bloc (les futurs `after_*` seront émis après).
        async with self._db.session() as session:
            if self._rls:
                await bind_tenant(session, ctx.tenant_id)  # AVANT toute autre instruction : sans lui, la politique ne laisse rien passer
            q = Query(session, ctx, self._tables)
            yield q
        # Ici la transaction est VALIDÉE (une erreur dans le bloc, ou au commit, ne passe pas par cette ligne) : on note que cette
        # organisation a des documents de ces types. C'est ce qui dit aux tâches récurrentes pour qui tourner (presence.py).
        if q.touched:
            await self.presence.record(ctx.tenant_id, q.touched)

