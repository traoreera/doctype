"""Service `Document` : la seule porte vers les données (process/doctype.md §5, D20).

Voir l'en-tête d'origine dans git pour le contrat complet ; la classe est découpée en mixins par domaine
(process/architecture.md) : meta, overrides, crud, trash, lifecycle, values, links, hooks_exec, virtual.
Ce fichier garde la façade `DocumentService` et les lectures directes.
"""

from __future__ import annotations

from __future__ import annotations

import asyncio
from copy import copy
import inspect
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
from .proxies import TenantDocumentProxy, TenantServiceProxy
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
from xcore_doctype.security.permissions import ACTIONS, DISCOVERY_ACTIONS, EVERY_FIELD, Action, Facts, FieldAccess, Scope, field_access, require, scope_for, stored_kind, within_restrictions
from xcore_doctype.features.notifications.presence import Presence
from xcore_doctype.store.query import CANCELLED, DRAFT, STATUS_WORDS, SUBMITTED, SYSTEM_SORTABLE, Query, StoredDoc, UniqueViolation
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.mapping import already_done, map_document, nothing_left
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, LINK_FILTER_REF, MAX_MAPPING_SOURCES, TODAY, DocTypeDef, FieldDef, NamingField, NamingTemplate, parse_definition
from xcore_doctype.security.sealing import MASK, PREFIX as SEALED_PREFIX, Sealer
from xcore_doctype.features.sources import DocumentSource, DocumentSources
from xcore_doctype.features.overrides import (
    KIND_DASHBOARD,
    KIND_DASHBOARD_USER,
    KIND_FORM,
    KIND_WORKFLOW,
    KIND_WORKSPACE,
    KIND_WORKSPACE_USER,
    KIND_TENANT_DOCTYPE,
    KIND_TRANSLATION,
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
from xcore_doctype.features.translations import Translations, parse_catalog
from xcore_doctype.features.workflows.flows import NoFlows
from xcore_doctype.features.notifications.realtime import NoRealtime
from xcore_doctype.core.versions import diff, snapshot

from .common import *  # noqa: F401,F403
from .common import _view_name, _view_config, _tree, _search_states  # noqa: F401
from .tx import _summable, _exact_sum, _exact_sums  # noqa: F401
from .common import _FORBIDDEN_IN_NAME, _TRANSITIONS, _AMENDMENT, _Logger, Finalize, valid_name  # noqa: F401
from .tx import _TxWrites, _Readings, _Transaction, SystemReader, SystemReaders  # noqa: F401
from .meta import _Meta
from .overrides import _Overrides
from .crud import _Crud
from .trash import _Trash
from .lifecycle import _Lifecycle
from .values import _Values
from .links import _Links
from .hooks_exec import _HooksExec
from .virtual import _Virtual


class DocumentService(_Meta, _Virtual, _Crud, _Trash, _Lifecycle, _Values, _Links, _HooksExec, _Overrides):
    def __init__(
        self,
        registry: DocTypeRegistry,
        db: Any,
        tables: SystemTables,
        logger: _Logger,
        *,
        hooks: HookRegistry | None = None,
        actions: ActionHooks | None = None,
        events: Any = None,
        hook_settings: HookSettings | None = None,
        timezone: tzinfo = UTC,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        rls: bool = False,
        sources: DocumentSources | None = None,
        sealer: Sealer | None = None,
    ) -> None:
        self._registry = registry
        self._sealer = sealer or Sealer(None)
        self._sources = sources
        self._db = db
        self._tables = tables
        self._log = logger
        self._hooks = hooks or HookRegistry()
        self._actions = actions
        self._events = events
        self._hook_settings = hook_settings or HookSettings()
        # Les parties de date d'une série (`{YYYY}`…) se lisent dans le fuseau de l'organisation, pas en UTC : une facture
        # émise le 1er janvier à 00 h 30 ne doit pas porter l'année précédente. `clock` est injectable pour les tests.
        self._timezone, self._clock = timezone, clock
        self.files: Any = None  # le `FileService`, posé par le plugin après coup (il a besoin de ce service)
        self.jobs: Any = None  # les tâches de fond (`jobs.JobService`), posées par le plugin : `event.tx.enqueue` passe par elles
        self.notifications: Any = None  # les règles de notification (`NotificationRules`), posées par le plugin après coup
        self.assignments: Any = None  # les règles d'assignation automatique, après le commit
        self.automations: Any = None  # les actions déclaratives `automations:` post-commit
        self.realtime: Any = NoRealtime()  # les signaux temps réel (`realtime.Realtime` sur ext.pubsub), posés par le plugin s'il y a un bus
        self.flows: Any = NoFlows()  # les flux xflow qui suivent une transition (`flows.FlowLauncher`), posés par le plugin
        from xcore_doctype.features.workflows.flownodes import FlowCatalog

        self.flow_catalog = FlowCatalog()  # les nœuds et événements xflow que les plugins ouvrent à l'éditeur (`flownodes.py`)
        self.translations = Translations()  # les catalogues des plugins (translations.py) : libellés dans la langue de la requête
        self._rls = rls  # PostgreSQL : le tenant du contexte est posé dans chaque transaction (db/rls.py)
        # Quelles organisations ont des documents de quels types : noté après chaque écriture validée (`_query`), lu par les tâches
        # récurrentes pour savoir pour qui tourner (presence.py).
        self.presence = Presence(db, tables, logger, rls=rls)


    async def for_context(self, ctx: RequestContext) -> "DocumentService":
        """Registre immuable à l'échelle de CET appel, augmenté des DocTypes enregistrés par son organisation."""
        async with self._query(ctx) as q:
            stored = await q.overrides(KIND_TENANT_DOCTYPE)
        if not stored:
            return self
        registry = self._registry.clone()
        definitions: list[tuple[DocTypeDef, str]] = []
        try:
            for item in stored:
                config = item.get("config")
                raw = config.get("definition") if isinstance(config, Mapping) else None
                source = f"organisation {ctx.tenant_id}:{item['target']}"
                definition = parse_definition(raw, source=source)
                if definition.name != item["target"]:
                    raise InvalidDefinition(f"{source}: le nom du DocType ne correspond pas à sa clé")
                if definition.source is not None or definition.hooks.all_refs():
                    raise InvalidDefinition(f"{source}: les DocTypes d'organisation n'acceptent ni source virtuelle ni hooks")
                if not definition.istable and definition.module != "custom":
                    raise InvalidDefinition(f"{source}: `module` doit être `custom`")
                definitions.append((definition, source))
            for definition, source in sorted(definitions, key=lambda item: not item[0].istable):
                registry.register(definition, source=source, owner="custom")
            registry.validate_links([definition.name for definition, _ in definitions])
        except Exception as error:
            raise DoctypeError(
                "custom_doctype_invalid", "Une définition de DocType de l'organisation est invalide", status=503
            ) from error
        view = copy(self)
        view._registry = registry
        if self.files is not None and hasattr(self.files, "_docs"):
            view.files = TenantServiceProxy(self.files, self)
        return view

    # ── Méta ──────────────────────────────────────────────────
    def list_meta(self, ctx: RequestContext, *, translation_override: tuple[Mapping[str, str], Mapping[str, str]] | None = None) -> list[dict[str, Any]]:
        """Seuls les DocTypes sur lesquels l'utilisateur a au moins un droit."""
        self._enter(ctx, "meta.list")
        return self._meta_summaries(ctx, translation_override)

    def _meta_summaries(
        self, ctx: RequestContext, translation_override: tuple[Mapping[str, str], Mapping[str, str]] | None
    ) -> list[dict[str, Any]]:
        out = []
        for name in self._registry.names():
            d = self._registry.get(name).definition
            if not d.istable and any(scope_for(d, ctx, a).granted for a in DISCOVERY_ACTIONS):
                # `create` : l'accueil du Desk propose « Nouveau » seulement là où l'utilisateur peut créer (le serveur reste juge).
                out.append({"name": d.name, "label": d.label or d.name, "module": d.module, "icon": d.icon, "single": d.single,
                            **({"settings_group": d.settings_group} if d.settings_group else {}),
                            **({"virtual": True} if d.source else {}),
                            # `naming: owner` : UN document par utilisateur (son profil). Il se crée, mais une fois, et c'est sa propre
                            # page qui le fait : il n'a rien à faire dans une liste de « Créer ». Le Desk a besoin de le savoir.
                            **({"per_user": True} if d.naming == "owner" else {}),
                            "create": scope_for(d, ctx, "create").granted and not d.single})
        return self.translations.localize_summaries(out, ctx.language, translation_override)

    async def fetch_meta_list(self, ctx: RequestContext) -> list[dict[str, Any]]:
        self._enter(ctx, "meta.list")
        async with self._query(ctx) as q:
            translation_override = await self._translation_override(q, ctx)
        return self._meta_summaries(ctx, translation_override)

    async def _translation_override(
        self, q: Query, ctx: RequestContext
    ) -> tuple[dict[str, str], dict[str, str]] | None:
        if not ctx.language:
            return None
        stored = await q.get_override(KIND_TRANSLATION, ctx.language)
        if stored is None:
            return None
        try:
            return parse_catalog(stored.get("config"), source=f"organisation:{ctx.tenant_id}/{ctx.language}")
        except InvalidDefinition:
            self.logger.warning("invalid tenant translation catalog ignored", tenant=ctx.tenant_id, language=ctx.language)
            return None


    # ── Espaces de travail ────────────────────────────────────
    def _readable(self, ctx: RequestContext, doctype: str) -> DocTypeDef | None:
        # Un habillage enregistré peut citer le type d'un plugin parti depuis (une contribution, D27) : il est invisible, jamais une erreur.
        if not self._registry.has(doctype):
            return None
        d = self._registry.get(doctype).definition
        return d if scope_for(d, ctx, "read").granted else None

    # ── Lecture ───────────────────────────────────────────────
    async def get(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        self._enter(ctx, "doc.get", doctype, name)
        compiled = self._doctype(doctype)  # DocType inconnu : 404 distinct de « document absent »
        scope = self._scope(ctx, compiled, "read", single=True)
        if (source := self._source(compiled)) is not None:
            found = await self._peek(ctx, compiled, None, name, scope, source)
            if found is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            return self._present(found, ctx)
        virtual = compiled.definition.single and name == doctype
        override = None
        async with self._query(ctx) as q:
            doc = await q.get(doctype, name, scope=scope)
            if doc is None and virtual:
                override = await q.get_override(KIND_FORM, doctype)  # ses défauts sont aussi ceux de l'habillage de l'organisation
        if doc is None and virtual:
            made = self._virtual_single(compiled, form_rules(compiled, (override or {}).get("config")))  # jamais enregistré : ses défauts, version 0
            return {**made, "data": self._access(ctx, compiled).readable(made["data"])}  # même un défaut : un champ caché n'a pas de clé
        if doc is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return self._present(doc, ctx)

    def _virtual_single(self, compiled: CompiledDocType, rules: FormRules = NO_RULES) -> dict[str, Any]:
        """Un document unique qu'on n'a pas encore enregistré : une page de réglages doit s'ouvrir, pleine de ses valeurs par défaut. `version: 0`
        dit qu'il n'existe pas encore ; le premier enregistrement (`update` avec la version 0) le crée. `rules` : l'habillage de l'organisation,
        dont les défauts passent avant ceux du YAML (comme à la création)."""
        d = compiled.definition
        now = self._clock().isoformat()
        defaults = {
            f.fieldname: (canonical(f.default, f.decimals) if f.fieldtype in ("Decimal", "Currency") else f.default)
            for f in d.fields
            if f.default is not None and f.default not in (TODAY, fieldtypes.NOW) and f.fieldtype != "Table" and f.fieldname not in rules.defaults
        }
        data = self._with_today(compiled, self._with_defaults(compiled, defaults, rules, prefill=True))
        return {"doctype": d.name, "name": d.name, "owner": "", "creation": now, "modified": now, "version": 0, "docstatus": 0, "amended_from": None, "data": data}

    async def list(
        self,
        ctx: RequestContext,
        doctype: str,
        *,
        filters: Mapping[str, Any] | None = None,
        order_by: str = "modified",
        descending: bool = True,
        limit: int = DEFAULT_PAGE,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._enter(ctx, "doc.list", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_PAGE}")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValidationFailed("offset doit être un entier positif ou nul")
        if order_by not in SYSTEM_SORTABLE and order_by not in compiled.definition.field_map:
            raise ValidationFailed(f"tri impossible sur {order_by!r}")
        hidden = self._access(ctx, compiled).hidden
        if order_by in hidden:
            raise FieldNotReadable([order_by], "Tri")  # l'ORDRE d'une liste est une valeur : trier sur un champ caché le lirait
        tables = {f.fieldname for f in compiled.definition.fields if f.fieldtype == "Table"}
        if filters is None or isinstance(filters, Mapping):
            if order_by in tables:
                raise ValidationFailed(f"tri impossible sur {order_by!r} : un champ Table n'a pas d'ordre")
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        if (source := self._source(compiled)) is not None:
            chosen = memory.order(compiled.definition, memory.select(compiled.definition, memory.visible(await self._source_docs(ctx, compiled, source), scope), coerced), order_by, descending)
            return {"items": [self._present(d, ctx) for d in memory.page(chosen, limit, offset)], "total": len(chosen), "limit": limit, "offset": offset}
        async with self._query(ctx) as q:
            docs, total = await q.list(
                compiled.definition,
                filters=coerced,
                order_by=order_by,
                descending=descending,
                limit=limit,
                offset=offset,
                scope=scope,
            )
        return {"items": [self._present(d, ctx) for d in docs], "total": total, "limit": limit, "offset": offset}

    async def find(
        self,
        ctx: RequestContext,
        doctype: str,
        filters: Mapping[str, Any] | None = None,
        *,
        order_by: str = "name",
        descending: bool = False,
        limit: int = MAX_SCAN,
    ) -> list[dict[str, Any]]:
        """TOUT ce qui répond aux filtres, avec les droits de l'appelant, lu en UNE instruction : la lecture d'une route de plugin qui
        rapporte (un état relit un mois de grand livre). `list` est faite pour l'écran : une page, plus le compte de tout ce qui répond —
        relire un type page après page la recompte à chaque page et relit ce qui précède (OFFSET), un coût au carré de sa taille.

        Mêmes règles que la liste : filtres typés (`aggregation.validate_filters`), tri sur un champ connu départagé par le nom, champs que
        l'appelant ne lit pas refusés dans les filtres et le tri et retirés des documents. Au plus `limit` documents (≤ `MAX_SCAN`) : s'il
        en répond davantage, REFUS (`too_many_documents`), jamais une lecture tronquée en silence."""
        self._enter(ctx, "doc.find", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_SCAN:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_SCAN}")
        if order_by not in SYSTEM_SORTABLE and order_by not in compiled.definition.field_map:
            raise ValidationFailed(f"tri impossible sur {order_by!r}")
        if (sort := compiled.definition.field_map.get(order_by)) is not None and sort.fieldtype == "Table":
            raise ValidationFailed(f"tri impossible sur {order_by!r} : un champ Table n'a pas d'ordre")
        hidden = self._access(ctx, compiled).hidden
        if order_by in hidden:
            raise FieldNotReadable([order_by], "Tri")
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        if (source := self._source(compiled)) is not None:
            docs = memory.order(compiled.definition, memory.select(compiled.definition, memory.visible(await self._source_docs(ctx, compiled, source), scope), coerced), order_by, descending)
        else:
            async with self._query(ctx) as q:
                # Un de plus que permis : c'est lui qui dit « il y en a trop », sans compter tout ce qui répond.
                docs = await q.find(compiled.definition, filters=coerced, order_by=order_by, descending=descending, limit=limit + 1, scope=scope)
        if len(docs) > limit:
            raise ValidationFailed(
                f"plus de {limit} documents {compiled.definition.name} répondent : resserrez les filtres (une période plus courte)", code="too_many_documents",
            )
        return [self._present(d, ctx) for d in docs]
    async def sum(self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str) -> dict[Any, Decimal]: ...
    async def sum(
        self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None,
    ) -> Decimal | dict[Any, Decimal]:
        """La somme EXACTE d'un champ Decimal ou Currency des documents que l'appelant LIT — une par valeur de `by` —, en une passe : celle
        de `tx.sum`, pour une route de plugin, avec les droits de son utilisateur. En `Decimal` : le SUM du SQL passe par un double sous
        SQLite. Un champ que l'appelant ne lit pas ne se somme, ne se regroupe ni ne se filtre (`field_not_readable`). Un type virtuel ne se
        somme pas ici (`not_summable`) : ses documents ne sont pas dans la base."""
        self._enter(ctx, "doc.sum", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if self._source(compiled) is not None:
            raise ValidationFailed(f"{compiled.definition.name} est un DocType virtuel : il ne se somme pas", code="not_summable")
        target = _summable(compiled, field, by)
        hidden = self._access(ctx, compiled).hidden
        if cited := [x for x in (field, by) if x is not None and x in hidden]:
            raise FieldNotReadable(cited, "Somme")
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        async with self._query(ctx) as q:
            if by is None:
                return _exact_sum(await q.field_values(compiled.definition, field, filters=coerced, scope=scope), target)
            return _exact_sums(await q.grouped_values(compiled.definition, field, by, filters=coerced, scope=scope), target)
    async def sum(self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str) -> dict[Any, Decimal]: ...
    async def sum(
        self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None,
    ) -> Decimal | dict[Any, Decimal]:
        """La somme EXACTE d'un champ Decimal ou Currency des documents que l'appelant LIT — une par valeur de `by` —, en une passe : celle
        de `tx.sum`, pour une route de plugin, avec les droits de son utilisateur. En `Decimal` : le SUM du SQL passe par un double sous
        SQLite. Un champ que l'appelant ne lit pas ne se somme, ne se regroupe ni ne se filtre (`field_not_readable`). Un type virtuel ne se
        somme pas ici (`not_summable`) : ses documents ne sont pas dans la base."""
        self._enter(ctx, "doc.sum", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if self._source(compiled) is not None:
            raise ValidationFailed(f"{compiled.definition.name} est un DocType virtuel : il ne se somme pas", code="not_summable")
        target = _summable(compiled, field, by)
        hidden = self._access(ctx, compiled).hidden
        if cited := [x for x in (field, by) if x is not None and x in hidden]:
            raise FieldNotReadable(cited, "Somme")
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        async with self._query(ctx) as q:
            if by is None:
                return _exact_sum(await q.field_values(compiled.definition, field, filters=coerced, scope=scope), target)
            return _exact_sums(await q.grouped_values(compiled.definition, field, by, filters=coerced, scope=scope), target)
    async def sum(self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str) -> dict[Any, Decimal]: ...
    async def sum(
        self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None,
    ) -> Decimal | dict[Any, Decimal]:
        """La somme EXACTE d'un champ Decimal ou Currency des documents que l'appelant LIT — une par valeur de `by` —, en une passe : celle
        de `tx.sum`, pour une route de plugin, avec les droits de son utilisateur. En `Decimal` : le SUM du SQL passe par un double sous
        SQLite. Un champ que l'appelant ne lit pas ne se somme, ne se regroupe ni ne se filtre (`field_not_readable`). Un type virtuel ne se
        somme pas ici (`not_summable`) : ses documents ne sont pas dans la base."""
        self._enter(ctx, "doc.sum", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if self._source(compiled) is not None:
            raise ValidationFailed(f"{compiled.definition.name} est un DocType virtuel : il ne se somme pas", code="not_summable")
        target = _summable(compiled, field, by)
        hidden = self._access(ctx, compiled).hidden
        if cited := [x for x in (field, by) if x is not None and x in hidden]:
            raise FieldNotReadable(cited, "Somme")
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        async with self._query(ctx) as q:
            if by is None:
                return _exact_sum(await q.field_values(compiled.definition, field, filters=coerced, scope=scope), target)
            return _exact_sums(await q.grouped_values(compiled.definition, field, by, filters=coerced, scope=scope), target)

    async def aggregate(
        self,
        ctx: RequestContext,
        doctype: str,
        *,
        group_by: str | None = None,
        group_by2: str | None = None,
        bucket: str | None = None,
        metrics: Sequence[str] | None = None,
        filters: Mapping[str, Any] | None = None,
        periods: int | None = None,
        limit: int = aggregation.DEFAULT_GROUPS,
    ) -> dict[str, Any]:
        """Compte, additionne ou moyenne les documents que l'utilisateur peut LIRE, regroupés ou non (voir `aggregation.py`).

        C'est la lecture des cartes de nombres, des graphiques et de la vue Rapport. Le périmètre de lecture s'applique comme à la
        liste (un `if_owner` ne compte que les documents du propriétaire), et un type illisible répond comme à la liste.
        """
        self._enter(ctx, "doc.aggregate", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        hidden = self._access(ctx, compiled).hidden
        spec = aggregation.resolve(
            compiled.definition, group_by=group_by, group_by2=group_by2, bucket=bucket, metrics=metrics, periods=periods, limit=limit, hidden=hidden
        )
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        keys = aggregation.window(spec, now=self._clock(), tz=self._timezone)
        if (source := self._source(compiled)) is not None:
            chosen = memory.select(compiled.definition, memory.visible(await self._source_docs(ctx, compiled, source), scope), coerced)
            rows, truncated = memory.aggregate(
                compiled.definition, chosen, group=spec.group, group2=spec.group2, metrics=spec.metrics, keys=keys, limit=spec.limit
            )
            return aggregation.result(compiled.definition, spec, rows, keys, truncated=truncated)
        async with self._query(ctx) as q:
            rows, truncated = await q.aggregate(
                compiled.definition, filters=coerced, group=spec.group, group2=spec.group2, metrics=spec.metrics, keys=keys, limit=spec.limit, scope=scope
            )
        return aggregation.result(compiled.definition, spec, rows, keys, truncated=truncated)

    async def search(self, ctx: RequestContext, doctype: str, q: str = "", *, limit: int = 10, docstatus: Any = None, filters: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Autocomplétion d'un champ Link : les documents lisibles dont le nom ou le titre contient `q` (D6).

        `docstatus` : les seuls états proposés (`[0, 1]` pour un lien `target_status: not_cancelled`), pour que le Desk n'offre pas une
        cible que l'écriture refuserait. `filters` : ceux du champ (`link_filters`, D29). Ce n'est qu'un confort : l'écriture rejuge l'état
        (`_check_links`) et les filtres (`_check_link_filters`). Un document d'un DocType virtuel compte pour un brouillon, comme à l'écriture.
        """
        self._enter(ctx, "doc.search", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        if not isinstance(q, str) or len(q) > 100:
            raise ValidationFailed("q doit être un texte d'au plus 100 caractères")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_SEARCH:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_SEARCH}")
        states = _search_states(docstatus)
        coerced = aggregation.validate_filters(compiled, filters, hidden=self._access(ctx, compiled).hidden)
        if (source := self._source(compiled)) is not None:
            visible = memory.visible(await self._source_docs(ctx, compiled, source), scope)
            chosen = memory.select(compiled.definition, visible, coerced)
            docs = memory.search(compiled.definition, chosen, q, limit) if states is None or DRAFT in states else []
        else:
            async with self._query(ctx) as query:
                docs = await query.search(compiled.definition, q, limit=limit, scope=scope, docstatus=states, filters=coerced)
        title = compiled.definition.title_field
        return {"items": [{"name": d.name, "title": d.data.get(title) if title else None} for d in docs]}

    async def global_search(self, ctx: RequestContext, q: str = "", *, limit: int = 10) -> dict[str, Any]:
        """Recherche globale (Awesomebar) : les documents lisibles dont le nom ou le titre contient `q`, TOUS types confondus.

        Seuls les types que l'appelant peut LIRE sont interrogés, et le périmètre de lecture est appliqué DANS chaque requête
        (`Query.search`) : un document hors périmètre ne peut donc jamais apparaître (il est « introuvable », comme partout
        ailleurs). `q` de moins de deux caractères ne cherche rien : une saisie d'un caractère ramènerait le premier type venu.
        """
        self._enter(ctx, "doc.global_search")
        if not isinstance(q, str) or len(q) > 100:
            raise ValidationFailed("q doit être un texte d'au plus 100 caractères")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_SEARCH:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_SEARCH}")
        needle = q.strip()
        if len(needle) < 2:
            return {"items": []}
        found: list[dict[str, Any]] = []
        async with self._query(ctx) as query:
            for name in self._registry.names():
                compiled = self._registry.get(name)
                d = compiled.definition
                if d.istable:
                    continue
                scope = scope_for(d, ctx, "read")
                if not scope.granted:
                    continue
                title = d.title_field
                if (source := self._source(compiled)) is not None:
                    hits = memory.search(d, memory.visible(await self._source_docs(ctx, compiled, source), scope), needle, limit)
                else:
                    hits = await query.search(d, needle, limit=limit, scope=scope)
                for doc in hits:
                    found.append(
                        {
                            "doctype": d.name,
                            "label": d.label or d.name,
                            "name": doc.name,
                            "title": doc.data.get(title) if title else None,
                        }
                    )
                if len(found) >= limit:
                    break
        return {"items": found[:limit]}

    async def tree(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """La forêt d'un type arborescent : chaque document lisible rattaché à son parent (`views.tree.parent`, un Link vers soi-même).

        Le parent est un Link : l'existence et la lisibilité du parent sont déjà garanties à l'écriture. Un parent absent de la
        page (hors bornes, hors du périmètre) devient une racine ; une boucle aussi (elle serait une donnée fautive, pas une
        raison de ne rien renvoyer). L'ordre est celui des noms, tout comme la pagination de la liste.
        """
        self._enter(ctx, "doc.tree", doctype)
        compiled = self._doctype(doctype)
        scope = self._scope(ctx, compiled, "read")
        defn = compiled.definition
        views = defn.views
        if views is None or views.tree is None:
            raise ValidationFailed(f"{doctype!r} n'est pas arborescent (il n'a pas de `views.tree`)")
        if (source := self._source(compiled)) is not None:
            everything = memory.order(defn, memory.visible(await self._source_docs(ctx, compiled, source), scope), "name", False)
            return _tree(defn, views.tree.parent, memory.page(everything, MAX_PAGE, 0), len(everything))
        async with self._query(ctx) as query:
            docs, total = await query.list(defn, filters={}, order_by="name", descending=False, limit=MAX_PAGE, offset=0, scope=scope)
        return _tree(defn, views.tree.parent, docs, total)

    async def connections(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Les documents qui CITENT celui-ci (un client : ses factures, ses contacts…), par DocType et par champ, avec leur nombre.

        Il faut pouvoir lire le document ; chaque DocType n'est compté que dans le périmètre de lecture de l'appelant (un type qu'il ne lit pas
        n'apparaît pas, un document qu'il ne verrait pas n'est pas compté). Les liens dynamiques (`DynamicLink`) comptent aussi.
        """
        self._enter(ctx, "doc.connections", doctype, name)
        compiled = self._doctype(doctype)
        read = self._scope(ctx, compiled, "read")
        scopes: dict[str, Scope] = {}
        usable = []
        for ref in self._registry.referrers(doctype):
            if ref.doctype not in scopes:
                scopes[ref.doctype] = scope_for(self._registry.get(ref.doctype).definition, ctx, "read")
            # Un champ de lien que l'appelant ne lit pas ne se COMPTE pas non plus : « 3 fiches citent ce responsable » dirait ce que le champ cache.
            # (Dans une ligne, c'est le champ Table qui porte le droit ; un DynamicLink dépend aussi du champ qui dit son type.)
            unread = self._access(ctx, self._registry.get(ref.doctype)).hidden
            if scopes[ref.doctype].granted and (ref.table or ref.fieldname) not in unread and (ref.table or ref.type_field) not in unread:
                usable.append(ref)
        async with self._query(ctx) as q:
            if await self._peek(ctx, compiled, q, name, read) is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            counted = await q.connections(doctype, name, [r.key() for r in usable], scopes)
        items = []
        for ref_doctype, fieldname, table, count in sorted(counted, key=lambda c: (c[0], c[1], c[2] or "")):
            d = self._registry.get(ref_doctype).definition
            holder = self._registry.get(ref_doctype).children[str(d.field_map[table].options)].field_map[fieldname] if table else d.field_map[fieldname]
            items.append(
                {
                    "doctype": ref_doctype, "label": d.label or ref_doctype, "field": fieldname, "field_label": holder.label or fieldname, "table": table, "count": count,
                    # Un DynamicLink ne désigne ce document que si son champ de type dit ce DocType : la liste filtrée doit poser les deux.
                    **({"type_field": str(holder.options)} if holder.fieldtype == "DynamicLink" else {}),
                }
            )
        return {"items": items}

    async def history(
        self, ctx: RequestContext, doctype: str, name: str, *, limit: int = DEFAULT_PAGE, offset: int = 0
    ) -> dict[str, Any]:
        """Les modifications d'un document, la plus récente d'abord. Il faut pouvoir LIRE le document.

        Un document supprimé n'est plus en base : son entrée de suppression garde son contenu et son propriétaire, ce qui
        permet de juger, avec le même périmètre de lecture, si l'appelant avait le droit de le voir. Hors de ce périmètre
        (ou sans historique), la réponse est « introuvable », comme pour un document absent.
        Un nom se réutilise : un document ne montre que SA génération (ce qui suit la dernière suppression de son nom), un nom supprimé
        sa dernière génération, jugée sur son instantané (`Query.versions`). Jamais l'historique d'un homonyme.
        """
        self._enter(ctx, "doc.history", doctype, name)
        compiled = self._doctype(doctype)
        read = self._scope(ctx, compiled, "read", single=True)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_HISTORY:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_HISTORY}")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValidationFailed("offset doit être un entier positif ou nul")
        if (source := self._source(compiled)) is not None:
            # Pas d'historique côté moteur : le document doit seulement être LISIBLE (puis la liste est vide ; la source garde sa propre trace).
            if await self._peek(ctx, compiled, None, name, read, source) is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            return {"items": [], "total": 0, "limit": limit, "offset": offset}
        async with self._query(ctx) as q:
            deleted = await q.get(doctype, name, scope=read) is None
            if deleted:  # supprimé, ou hors de portée (alors seule la génération supprimée de ce nom peut être la sienne)
                gone = await q.last_deletion(doctype, name)
                if gone is None or not read.allows(gone["owner"], snapshot(gone["changes"]), name=name, facts=await q.permission_facts(read, name)):
                    raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            items, total = await q.versions(doctype, name, limit=limit, offset=offset, deleted=deleted)
        if hidden := self._access(ctx, compiled).hidden:
            # L'historique garde les anciennes ET les nouvelles valeurs : celles d'un champ que l'appelant ne lit pas n'en sortent pas plus
            # que du document. L'entrée reste (qui, quand, quelle action) ; une modification qui ne touchait QUE ces champs se montre vide.
            items = [{**item, "changes": {k: v for k, v in item["changes"].items() if k not in hidden}} for item in items]
        return {"items": items, "total": total, "limit": limit, "offset": offset}


    # ── Vues sauvegardées (phase C) ───────────────────────────
    async def list_saved_views(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """Les vues sauvegardées de l'appelant pour ce type. Il faut pouvoir LIRE le type (sinon il n'a pas de liste)."""
        self._enter(ctx, "doc.views.list", doctype)
        self._scope(ctx, self._doctype(doctype), "read")
        async with self._query(ctx) as q:
            items = await q.saved_views(doctype, ctx.owner_id)
        return {"items": items}

    async def save_saved_view(
        self, ctx: RequestContext, doctype: str, name: str, *, label: Any, kind: str = "list",
        config: Any = None, is_default: bool = False, previous: str | None = None,
    ) -> dict[str, Any]:
        """Crée ou remplace une vue de liste privée (configuration rejouable : colonnes, filtres, tri)."""
        self._enter(ctx, "doc.views.save", doctype, str(name))
        compiled = self._doctype(doctype)
        self._scope(ctx, compiled, "read")
        name = _view_name(name)
        if not isinstance(label, str) or not 1 <= len(label) <= 140:
            raise ValidationFailed("label doit être un texte de 1 à 140 caractères")
        if kind not in compiled.definition.available_views():
            raise ValidationFailed(f"vue {kind!r} indisponible pour {doctype!r}")
        if not isinstance(is_default, bool):
            raise ValidationFailed("is_default doit être un booléen")
        cleaned = _view_config(compiled, config, self._access(ctx, compiled).hidden)
        async with self._query(ctx) as q:
            if previous is not None and previous != name:
                await q.delete_saved_view(doctype, _view_name(previous), ctx.owner_id)  # renommage : l'ancien nom disparaît
            return await q.put_saved_view(
                doctype, name, owner=ctx.owner_id, label=label, kind=kind, config=cleaned, is_default=is_default
            )

    async def delete_saved_view(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Supprime une vue de l'appelant. Une vue d'un autre utilisateur (ou d'un autre tenant) est « introuvable »."""
        self._enter(ctx, "doc.views.delete", doctype, name)
        self._scope(ctx, self._doctype(doctype), "read")
        async with self._query(ctx) as q:
            if await q.get_saved_view(doctype, _view_name(name), ctx.owner_id) is None:
                raise NotFound("saved_view_not_found", f"vue {name!r} introuvable")
            await q.delete_saved_view(doctype, name, ctx.owner_id)
        return {"name": name}


    # ── Habillages (`xdt_layout_override`) ────────────────────
    async def _personal(self, q: Query, kind: str, ctx: RequestContext) -> dict[str, Any]:
        """Les habillages PERSONNELS de l'appelant, par nom d'espace ou de type (jamais ceux d'un autre utilisateur du tenant)."""
        suffix = user_target("", ctx.owner_id)  # « @<empreinte> »
        return {o["target"][: -len(suffix)]: o["config"] for o in await q.overrides(kind, suffix=suffix)}

    async def fetch_workspaces(self, ctx: RequestContext) -> list[dict[str, Any]]:
        """Comme `list_workspaces`, mais lit d'abord les habillages (de l'organisation, puis les siens) : c'est le chemin des routes et de l'action."""
        self._enter(ctx, "meta.workspaces")
        async with self._query(ctx) as q:
            org = {o["target"]: o["config"] for o in await q.overrides(KIND_WORKSPACE)}
            mine = await self._personal(q, KIND_WORKSPACE_USER, ctx)
            translation_override = await self._translation_override(q, ctx)
        return self.list_workspaces(ctx, overrides=org, personal=mine, translation_override=translation_override)

    async def fetch_meta(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """Comme `get_meta`, mais applique d'abord l'habillage de formulaire du tenant et le tableau de bord personnalisé (le sien, sinon celui de
        l'organisation) : chemin des routes et de l'action."""
        compiled = self._doctype(doctype)
        no_role = all(scope_for(compiled.definition, ctx, a).level == "none" for a in DISCOVERY_ACTIONS)
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, doctype)
            board_org = await q.get_override(KIND_DASHBOARD, doctype)
            board_mine = await q.get_override(KIND_DASHBOARD_USER, user_target(doctype, ctx.owner_id))
            flow = await q.get_override(KIND_WORKFLOW, doctype) if compiled.definition.workflow is not None else None
            translation_override = await self._translation_override(q, ctx)
            # Sans rôle sur le type, un document partagé avec lui doit encore pouvoir s'ouvrir : sa fiche a besoin de la définition.
            shared = await q.share_level(doctype, ctx.user_id) if no_role and ctx.user_id is not None and stored_kind(compiled.definition) else None
            restricted = await q.restricted(scope_for(compiled.definition, ctx, "read"))
        board, layer = (board_mine, "user") if board_mine else (board_org, "org") if board_org else (None, None)
        config = (found or {}).get("config")
        # Les champs que l'organisation a ajoutés font partie du type qu'on sert : sans cela le Desk ne les afficherait pas.
        compiled = self._registry.with_custom_fields(doctype, (config or {}).get("added") or [], (config or {}).get("options") or {})
        # L'automate tel que l'organisation le vit : ses états et transitions ajoutés, ce qu'elle resserre (§3.6).
        merged, rules = effective_workflow(compiled, (flow or {}).get("config"))
        return self.get_meta(
            ctx, doctype, override=config, dashboard=(board or {}).get("config"), dashboard_layer=layer, shared=shared, restricted=restricted,
            compiled=compiled, workflow=rules, workflow_def=merged if merged is not compiled.definition.workflow else None,
            translation_override=translation_override,
        )

    def _scope(self, ctx: RequestContext, compiled: Any, action: Action, *, single: bool = False) -> Scope:
        """`single` : l'opération vise UN document nommé (le lire, le modifier) : un partage peut l'ouvrir sans rôle sur le type (`require`)."""
        return require(scope_for(compiled.definition, ctx, action), single=single)

    async def _facts(self, ctx: RequestContext, scope: Scope, name: str | None) -> Facts:
        """Restrictions et partage que l'interprète Python de `scope` doit connaître pour juger une valeur ÉCRITE (`Scope.allows`)."""
        if not (scope.restrict or scope.share):
            return Facts()
        async with self._query(ctx) as q:
            return await q.permission_facts(scope, name)

    @staticmethod
    def _check_written(scope: Scope, owner: str, data: Mapping[str, Any], facts: Facts | None = None, name: str | None = None) -> None:
        """La valeur écrite doit rester dans le périmètre (D6) : on ne crée ni ne déplace hors de son périmètre (restrictions comprises)."""
        if not scope.allows(owner, data, name=name, facts=facts):
            raise PermissionDenied()

    async def _load_for_change(
        self, ctx: RequestContext, compiled: Any, name: str, action: Action
    ) -> tuple[Any, Scope]:
        """Charge le document à modifier/supprimer. 404 s'il n'est pas lisible, 403 s'il n'est pas modifiable."""
        doctype = compiled.definition.name
        # Modifier un document partagé en écriture se fait sans rôle sur le type ; supprimer, soumettre, annuler, jamais (le partage ne les ouvre pas).
        single = action == "write"
        read, scope = self._scope(ctx, compiled, "read", single=single), self._scope(ctx, compiled, action, single=single)
        if (source := self._source(compiled)) is not None:
            current = await self._peek(ctx, compiled, None, name, read, source)
            if current is not None and not scope.allows(current.owner, current.data):
                raise PermissionDenied()
        else:
            async with self._query(ctx) as q:
                current = await q.get(doctype, name, scope=read)
                # L'action sur la valeur ACTUELLE, jugée par le même SQL que la lecture (rôles, restrictions, partage).
                if current is not None and await q.get(doctype, name, scope=scope) is None:
                    raise PermissionDenied()
        if current is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return current, scope
