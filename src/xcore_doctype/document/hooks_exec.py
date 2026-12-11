"""L'exécution des hooks : phases d'action, hooks de confiance, événements."""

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
from .tx import _Readings  # noqa: F401


class _HooksExec:

    def _require_hooks(self, compiled: CompiledDocType) -> None:
        """Échec fermé (D16) : tout hook référencé doit être disponible, sinon on ne sauvegarde pas.

        Après un reload d'xcore-doctype, le registre est vide jusqu'à ce que les plugins dépendants se
        réenregistrent ; ignorer le hook reviendrait à sauvegarder SANS la validation que la définition promet.
        """
        if why := self._registry.incomplete(compiled.definition.name):
            # Un module frère (`load_dir(…, peers=True)`) qu'il cite n'est pas (encore) là, ou sa définition contredit celle-ci : on n'écrit
            # pas un document dont on ne peut pas vérifier les liens. Il se lit ; il s'écrit dès que le frère est chargé.
            self._log.error("doctype incomplete, save refused", doctype=compiled.definition.name, why=why)
            raise DoctypeError("doctype_incomplete", f"{compiled.definition.name} attend un autre module : " + "; ".join(why), status=503)
        refs = compiled.definition.hooks.all_refs()
        missing = [r for r in refs if not r.startswith("action:") and self._hooks.get(r) is None]
        if any(r.startswith("action:") for r in refs) and self._actions is None:
            missing.append("action:*")
        if missing:
            self._log.error("hooks unavailable, save refused", doctype=compiled.definition.name, hooks=missing)
            raise DoctypeError("hook_unavailable", "des hooks de ce DocType sont indisponibles", status=503)

    async def _action_phase(
        self, ctx: RequestContext, compiled: CompiledDocType, name: str | None, data: dict[str, Any],
        old: Mapping[str, Any] | None, finalize: Finalize,
    ) -> dict[str, Any]:
        """Hooks `action:` : hors transaction (D21). La réponse d'un plugin sandboxé est revalidée comme une entrée client."""
        hooks = compiled.definition.hooks
        original = data  # les nouveaux secrets en clair : un plugin sandboxé n'en reçoit que le masque
        for event in ("validate", "before_save"):
            for ref in hooks.for_event(event):
                if not ref.startswith("action:"):
                    continue
                returned = await self._actions.run(  # type: ignore[union-attr]  # présence vérifiée par _require_hooks
                    ref, event=event, ctx=ctx, doctype=compiled.definition.name, name=name,
                    data=self._mask_data(compiled, data) or {}, old=self._mask_data(compiled, old),
                )
                try:
                    data = finalize(returned)
                    for secret_field in compiled.definition.secret_fields:
                        if data.get(secret_field) == MASK and original.get(secret_field) not in (None, MASK):
                            data[secret_field] = original[secret_field]
                except ValidationFailed as e:
                    self._log.error("action hook returned an invalid document", hook=ref, errors=e.details)
                    raise DoctypeError("hook_invalid_result", f"le hook {ref} a renvoyé un document invalide", status=502, details=e.details) from None
        return data

    async def _trusted_phase(
        self, ctx: RequestContext, compiled: CompiledDocType, q: Query, name: str | None, data: dict[str, Any],
        old: Mapping[str, Any] | None, finalize: Finalize,
    ) -> dict[str, Any]:
        """Hooks de confiance `validate`, `before_save` puis, à la création, `before_insert`, DANS la transaction, appelés directement (D2)."""
        hooks, doctype = compiled.definition.hooks, compiled.definition.name
        old_view = MappingProxyType(self._mask_data(compiled, old)) if old is not None else None

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            doc = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(doc) if doc else None

        # Les LECTURES de la transaction, sans le droit d'écrire : un `before_save` répond à « les pièces soumises de cet employé
        # ce mois-ci » (`event.find`) sans qu'un plugin tienne son propre registre dans un champ caché.
        reads = _Readings(self, ctx, q, "write")
        work = dict(data)
        for event in ("validate", "before_save", *(("before_insert",) if old is None else ())):
            for ref in hooks.for_event(event):
                if ref.startswith("action:"):
                    continue
                fn = self._hooks.get(ref)
                if fn is None:  # désenregistré entre le contrôle initial et maintenant
                    raise DoctypeError("hook_unavailable", "des hooks de ce DocType sont indisponibles", status=503)
                view = MappingProxyType(dict(work)) if event == "validate" else work  # validate: lecture seule
                await self._call_trusted(ref, fn(HookEvent(event, ctx, doctype, name, view, old_view, get, None, reads)))
            work = finalize(work)  # un before_save peut tout modifier : le schéma et le périmètre font foi
        return work

    async def _call_trusted(self, ref: str, call: Awaitable[None]) -> None:
        try:
            await asyncio.wait_for(call, timeout=self._hook_settings.timeout_seconds)
        except DoctypeError:
            raise  # DocumentValidationError & co : refus voulu, message destiné à l'utilisateur
        except TimeoutError:
            raise DoctypeError("hook_timeout", f"le hook {ref} n'a pas répondu à temps", status=504) from None
        except Exception as e:  # noqa: BLE001
            self._log.error("hook failed", hook=ref, error=repr(e))
            raise DoctypeError("hook_error", "un hook a échoué", status=500) from None

    async def _after_save(
        self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, old: Mapping[str, Any] | None
    ) -> None:
        """Après le commit : rien ne peut défaire l'écriture. Les erreurs sont journalisées, jamais levées (D2)."""
        doctype = compiled.definition.name
        await self._after_hooks(ctx, compiled, doc, old)
        await self._emit(
            f"doctype.{doctype}.after_save",
            {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "version": doc.version,
             "user": ctx.user_id, "created": old is None},
        )
        self._rules(ctx, compiled, doc, "create" if old is None else "update", old)

    async def _after_hooks(
        self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, old: Mapping[str, Any] | None
    ) -> None:
        """Les hooks `after_insert` (création) puis `after_save`, après le commit. Les erreurs sont journalisées, jamais levées (D2)."""
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            async with self._query(ctx) as q:
                found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        old_view = MappingProxyType(dict(old)) if old is not None else None
        for kind in (("after_insert",) if old is None else ()) + ("after_save",):
            for ref in compiled.definition.hooks.for_event(kind):
                fn = self._hooks.get(ref)
                if fn is None:
                    self._log.error(f"{kind} hook unavailable", hook=ref, doctype=doctype)
                    continue
                event = HookEvent(kind, ctx, doctype, doc.name, MappingProxyType(dict(doc.data)), old_view, get)  # type: ignore[arg-type]
                try:
                    await asyncio.wait_for(fn(event), timeout=self._hook_settings.timeout_seconds)
                except Exception as e:  # noqa: BLE001 - y compris TimeoutError
                    self._log.error(f"{kind} hook failed", hook=ref, doctype=doctype, name=doc.name, error=repr(e))

    async def _after_delete(self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, *, assignees: tuple[str, ...] | None = None) -> None:
        """Après le commit de la suppression : `after_delete` reçoit ce que le document contenait. Les erreurs sont journalisées, jamais levées."""
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            async with self._query(ctx) as q:
                found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        for ref in compiled.definition.hooks.after_delete:
            fn = self._hooks.get(ref)
            if fn is None:
                self._log.error("after_delete hook unavailable", hook=ref, doctype=doctype)
                continue
            event = HookEvent("after_delete", ctx, doctype, doc.name, MappingProxyType(self._mask_data(compiled, doc.data) or {}), None, get)
            try:
                await asyncio.wait_for(fn(event), timeout=self._hook_settings.timeout_seconds)
            except Exception as e:  # noqa: BLE001 - y compris TimeoutError
                self._log.error("after_delete hook failed", hook=ref, doctype=doctype, name=doc.name, error=repr(e))
        await self._emit(f"doctype.{doctype}.after_delete", {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "user": ctx.user_id})
        self._rules(ctx, compiled, doc, "delete", None, assignees=assignees)

    def _doc_event(
        self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, kind: str, old: Mapping[str, Any] | None, *, assignees: tuple[str, ...] | None = None
    ) -> DocEvent:
        """Ce que voient les règles de notification : le document et son ancien contenu, secrets MASQUÉS."""
        return DocEvent(
            ctx.tenant_id, compiled.definition.name, doc.name, kind, self._mask_data(compiled, doc.data) or {},
            self._mask_data(compiled, old), doc.owner, ctx.user_id, assignees, ctx.reason if ctx.is_system else None,
        )

    def _rules(
        self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, kind: str, old: Mapping[str, Any] | None, *, assignees: tuple[str, ...] | None = None
    ) -> None:
        """Après le commit : les règles de notification de l'organisation (notification_rules.py), en tâche de fond. Jamais d'erreur ici."""
        if self.notifications is not None or self.assignments is not None or self.automations is not None:
            self._dispatch([self._doc_event(ctx, compiled, doc, kind, old, assignees=assignees)])

    def _dispatch(self, events: list[DocEvent]) -> None:
        """Après le commit seulement : des changements (ce qu'un hook a écrit dans la transaction, les documents qu'un renommage a réécrits)."""
        if not events:
            return
        for dispatcher, label in (
            (self.notifications, "notification rules"),
            (self.assignments, "automatic assignment rules"),
            (self.automations, "doctype automations"),
        ):
            if dispatcher is None:
                continue
            try:
                dispatcher.dispatch_many(events)
            except Exception as e:  # noqa: BLE001 - post-commit handlers never undo the document
                self._log.error("post-commit rules not dispatched", handler=label, doctype=events[0].doctype, name=events[0].name, error=repr(e))

    async def settled(self) -> None:
        """Attendre les travaux post-commit suivis (tests et arrêt propre)."""
        for dispatcher in (self.notifications, self.assignments, self.automations):
            if dispatcher is not None:
                await dispatcher.settled()

    async def _emit(self, topic: str, payload: dict[str, Any]) -> None:
        # Pas de contenu du document : l'EventBus est global au processus, ses abonnés ne sont pas filtrés par tenant.
        if payload.get("tenant_id") and payload.get("doctype"):
            # Le navigateur : « un document de ce TYPE a changé » (realtime.py : ni nom ni valeur sur le canal de l'organisation).
            await self.realtime.doc_changed(payload["tenant_id"], [payload["doctype"]])
        if self._events is None:
            return
        try:
            await self._events.emit(topic, payload, source="xcore-doctype")
        except Exception as e:  # noqa: BLE001 - une notification ne défait rien
            self._log.error("event failed", topic=topic, name=payload.get("name"), error=repr(e))
