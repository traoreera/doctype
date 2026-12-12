"""Les habillages par organisation : form, workflow, dashboard, workspace."""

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
from .common import _extension_key  # noqa: F401


class _Overrides:

    async def form_override(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """L'habillage de formulaire de ce type pour ce tenant (vide s'il n'y en a pas). Il faut pouvoir LIRE le type. `definition` : ce que le YAML
        impose à chaque champ (obligatoire, lecture seule, masqué, défaut), que `/meta` ne distingue plus de l'habillage (`overrides.form_base`)."""
        self._enter(ctx, "doc.override.form.get", doctype)
        compiled = self._doctype(doctype)
        self._scope(ctx, compiled, "read")
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, doctype)
        hidden = self._access(ctx, compiled).hidden
        return {
            "doctype": doctype,
            "config": (found or {}).get("config", {}),
            "definition": {name: base for name, base in form_base(compiled).items() if name not in hidden},
            # Le libellé de chaque champ selon l'APPLICATION : le Form Builder le montre à côté de celui que l'organisation a pu donner (`/meta`
            # ne sert plus que le second), et le rend quand on vide la retouche. Comme `/meta` : sans les champs que l'appelant ne lit pas.
            "labels": {f.fieldname: f.label or f.fieldname for f in compiled.definition.fields if f.fieldname not in hidden},
        }

    async def save_form_override(self, ctx: RequestContext, doctype: str, config: Any) -> dict[str, Any]:
        """Enregistre l'habillage d'un formulaire. Il faut pouvoir ÉCRIRE le type : cela change sa présentation pour tous. Ses règles d'écriture
        (obligatoire, lecture seule, défaut) lient tout le monde : les poser, les changer ou les retirer exige de pouvoir écrire TOUS les documents
        du type (`_check_rule_author`)."""
        self._enter(ctx, "doc.override.form.save", doctype)
        compiled = self._doctype(doctype)
        write = self._scope(ctx, compiled, "write")
        cleaned = validate_form_override(compiled, config)
        if added := cleaned.get("added"):
            # La fusion est faite ICI pour qu'une définition fautive (un Select sans `options`) soit refusée à l'enregistrement
            # et non à la première saisie — et parce qu'un habillage qu'on ne peut pas compiler rendrait le type inutilisable.
            try:
                self._registry.with_custom_fields(doctype, added)
            except InvalidDefinition as e:
                raise ValidationFailed(f"champ ajouté invalide : {e.message}", code="invalid_custom_field") from None
        try:
            self._registry.with_custom_fields(doctype, cleaned.get("added") or [], cleaned.get("options") or {})
        except InvalidDefinition as e:
            raise ValidationFailed(f"options de champ invalides : {e.message}", code="invalid_select_options") from None
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, doctype)
            self._check_rule_author(write, compiled, (found or {}).get("config"), cleaned, restricted=await q.restricted(write))
            # Poser un défaut, une obligation ou un verrou sur un champ, c'est en décider la valeur pour tous : pas sur un champ réservé
            # que l'auteur ne peut pas écrire lui-même (droits par champ).
            if reserved := sorted(self._access(ctx, compiled).locked & set(changed_rules(compiled, (found or {}).get("config"), cleaned))):
                raise FieldNotWritable(reserved)
            made = await q.put_override(KIND_FORM, doctype, owner=ctx.owner_id, config=cleaned)
        return {"doctype": doctype, "config": made["config"]}

    async def workflow_override(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """L'habillage d'automate de ce type pour ce tenant (vide s'il n'y en a pas). Il faut pouvoir LIRE le type. `definition` : l'automate du
        YAML, que `/meta` ne distingue plus de l'habillage — l'éditeur du Desk en a besoin pour montrer ce qu'il resserre."""
        self._enter(ctx, "doc.override.workflow.get", doctype)
        compiled = self._doctype(doctype)
        self._scope(ctx, compiled, "read")
        wf = compiled.definition.workflow
        if wf is None:
            raise ValidationFailed(f"{doctype} n'a pas de workflow", code="no_workflow")
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_WORKFLOW, doctype)
        return {
            "doctype": doctype,
            "config": (found or {}).get("config", {}),
            "definition": wf.model_dump(mode="json", exclude_none=True, by_alias=True),
            # Le grant qui ouvre chaque transition (celui du YAML, sinon la convention) : l'éditeur dit QUI peut la faire, comme Frappe dit le
            # rôle. Ce n'est pas un secret : `/meta` publie déjà les grants que le type attend, et le grant seul n'ouvre rien sans xauth.
            "grants": {t.action: compiled.definition.transition_grant(t) for t in wf.transitions},
            # Les droits qui peuvent ouvrir une transition AJOUTÉE par l'organisation : ceux que le type déclare déjà (avec leur libellé).
            "grant_choices": workflow_grant_choices(compiled),
            "submittable": bool(compiled.definition.submittable),
        }

    async def save_workflow_override(self, ctx: RequestContext, doctype: str, config: Any) -> dict[str, Any]:
        """Enregistre ce que l'organisation resserre sur l'automate (§3.6). Une chaîne d'approbation lie tout le monde : il faut pouvoir modifier
        TOUS les documents du type (`_check_flow_author`), sinon chacun lèverait l'approbation qui le gêne."""
        self._enter(ctx, "doc.override.workflow.save", doctype)
        compiled = self._doctype(doctype)
        write = self._scope(ctx, compiled, "write")
        cleaned = validate_workflow_override(compiled, config)
        async with self._query(ctx) as q:
            self._check_flow_author(write, compiled, restricted=await q.restricted(write))
            found = await q.get_override(KIND_WORKFLOW, doctype)
            await self._check_states_kept(q, compiled, (found or {}).get("config"), cleaned)
            made = await q.put_override(KIND_WORKFLOW, doctype, owner=ctx.owner_id, config=cleaned)
        return {"doctype": doctype, "config": made["config"]}

    async def _check_states_kept(self, q: Query, compiled: CompiledDocType, before: Any, after: Mapping[str, Any] | None) -> None:
        """Un état AJOUTÉ par l'organisation ne se retire pas tant que des documents s'y trouvent : ils y resteraient coincés, sans
        aucune transition pour en sortir (les documents sont comptés sans le périmètre de l'appelant : c'est l'organisation entière)."""
        def names(config: Any) -> set[str]:
            states = config.get("states") if isinstance(config, dict) else None
            return {st.get("name") for st in states or [] if isinstance(st, dict)}

        gone = sorted(n for n in names(before) - names(after or {}) if isinstance(n, str))
        occupied = []
        for state in gone:
            _, total = await q.list(
                compiled.definition, filters=aggregation.validate_filters(compiled, {"workflow_state": state}),
                order_by="modified", descending=True, limit=1, offset=0, scope=Scope.everything("read"),
            )
            if total:
                occupied.append(f"{state} ({total})")
        if occupied:
            raise ValidationFailed(
                f"Des documents se trouvent encore dans : {', '.join(occupied)} — faites-les d'abord passer dans un autre état",
                code="workflow_state_in_use",
            )

    async def delete_workflow_override(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """Retire l'habillage d'automate (l'automate du YAML reprend la main, donc les transitions fermées réapparaissent) : même périmètre exigé
        que pour le poser."""
        self._enter(ctx, "doc.override.workflow.delete", doctype)
        compiled = self._doctype(doctype)
        write = self._scope(ctx, compiled, "write")
        async with self._query(ctx) as q:
            self._check_flow_author(write, compiled, restricted=await q.restricted(write))
            found = await q.get_override(KIND_WORKFLOW, doctype)
            await self._check_states_kept(q, compiled, (found or {}).get("config"), None)  # rétablir le YAML retire aussi les états ajoutés
            await q.delete_override(KIND_WORKFLOW, doctype)
        return {"doctype": doctype}

    @staticmethod
    def _check_flow_author(write: Scope, compiled: CompiledDocType, *, restricted: bool = False) -> None:
        """Toute retouche d'automate exige un périmètre d'écriture TOTAL — pas seulement celles qui changent une règle, comme pour un formulaire :
        fermer une transition ou lui ajouter une condition change la chaîne d'approbation de tous les documents du type, pas la présentation."""
        if write.level == "all" and not restricted:  # une permission utilisateur le borne : il n'écrit pas TOUT (`Query.restricted`)
            return
        name = compiled.definition.name
        raise ValidationFailed(
            f"L'automate de {name} vaut pour tous ses documents : seul qui peut les modifier TOUS le resserre",
            code="workflow_reserved",
            details=[{"field": "transitions", "msg": "Réservé à qui peut modifier tous les documents du type", "type": "workflow_reserved"}],
        )

    async def delete_form_override(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """Retire l'habillage d'un formulaire (le YAML reprend la main). Il faut pouvoir ÉCRIRE le type, et TOUS ses documents s'il porte des
        règles d'écriture (les retirer délie tout le monde)."""
        self._enter(ctx, "doc.override.form.delete", doctype)
        compiled = self._doctype(doctype)
        write = self._scope(ctx, compiled, "write")
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, doctype)
            self._check_rule_author(write, compiled, (found or {}).get("config"), {}, restricted=await q.restricted(write))
            await q.delete_override(KIND_FORM, doctype)
        return {"doctype": doctype}

    @staticmethod
    def _check_rule_author(write: Scope, compiled: CompiledDocType, stored: Any, wanted: Any, *, restricted: bool = False) -> None:
        """Les règles d'écriture d'un habillage tiennent ceux qui n'écrivent qu'une PARTIE des documents (`if_owner`) : ils ne les posent, ne
        les changent ni ne les retirent, sinon chacun lèverait la règle qui le lie (ou en imposerait une aux documents des autres). Il faut un
        périmètre d'écriture total (`level == "all"`, comme l'auteur d'une règle de notification lit tout). Libellés, masquage et disposition
        gardent la règle commune : un habillage qui les change en laissant les règles telles quelles passe."""
        if write.level == "all" and not restricted:  # une permission utilisateur le borne : il n'écrit pas TOUT (`Query.restricted`)
            return
        # Ajouter ou retirer un champ lie tout le monde autant qu'une règle : un champ ajouté OBLIGATOIRE s'impose à chaque
        # saisie, et le retirer fait disparaître ce que les autres y mettaient. Même périmètre exigé, même refus (§3.5).
        if (wanted or {}).get("added") != (stored or {}).get("added"):
            raise ValidationFailed(
                f"Ajouter ou retirer un champ change ce que tous saisissent : réservé à qui peut modifier TOUS les documents de {compiled.definition.name}",
                code="form_rules_reserved",
                details=[{"field": "added", "msg": "Réservé à qui peut modifier tous les documents du type", "type": "form_rules_reserved"}],
            )
        changed = changed_rules(compiled, stored, wanted)
        if changed:
            name = compiled.definition.name
            raise ValidationFailed(
                f"Obligatoire, lecture seule et valeur par défaut s'imposent à tous : seul qui peut modifier TOUS les documents de {name} les règle"
                f" (champs : {', '.join(changed)})",
                code="form_rules_reserved",
                details=[{"field": f"fields.{n}", "msg": "Réservé à qui peut modifier tous les documents du type", "type": "form_rules_reserved"} for n in changed],
            )

    @staticmethod
    def _layer(scope: str | None) -> str:
        if scope in (None, "org"):
            return "org"
        if scope == "user":
            return "user"
        raise ValidationFailed("scope : `user` (ma disposition) ou `org` (toute l'organisation)")

    async def save_dashboard_override(self, ctx: RequestContext, doctype: str, config: Any, scope: str | None = "org") -> dict[str, Any]:
        """Enregistre le tableau de bord d'un DocType. `scope=org` : pour tout le monde, il faut pouvoir ÉCRIRE le type ; `scope=user` : le sien,
        il suffit de pouvoir le LIRE."""
        self._enter(ctx, "doc.override.dashboard.save", doctype)
        layer = self._layer(scope)
        compiled = self._doctype(doctype)
        self._scope(ctx, compiled, "write" if layer == "org" else "read")
        cleaned = validate_dashboard_override(compiled, config)
        kind, target = (KIND_DASHBOARD, doctype) if layer == "org" else (KIND_DASHBOARD_USER, user_target(doctype, ctx.owner_id))
        async with self._query(ctx) as q:
            made = await q.put_override(kind, target, owner=ctx.owner_id, config=cleaned)
        return {"doctype": doctype, "config": made["config"], "layer": layer}

    async def delete_dashboard_override(self, ctx: RequestContext, doctype: str, scope: str | None = "org") -> dict[str, Any]:
        """Retire le tableau de bord personnalisé (le sien, ou celui de l'organisation : alors il faut pouvoir écrire le type)."""
        self._enter(ctx, "doc.override.dashboard.delete", doctype)
        layer = self._layer(scope)
        compiled = self._doctype(doctype)
        self._scope(ctx, compiled, "write" if layer == "org" else "read")
        kind, target = (KIND_DASHBOARD, doctype) if layer == "org" else (KIND_DASHBOARD_USER, user_target(doctype, ctx.owner_id))
        async with self._query(ctx) as q:
            await q.delete_override(kind, target)
        return {"doctype": doctype, "layer": layer}

    def _prune_unloaded(self, blocks: Sequence[Any]) -> list[Any]:
        """Les blocs sans ce qui cite un DocType qui n'est plus chargé (une carte de liens garde ses autres liens)."""
        out: list[Any] = []
        for b in blocks:
            if isinstance(b, LinksCardBlock):
                links = [link for link in b.links if self._registry.has(link.doctype)]
                if links:
                    out.append(b if len(links) == len(b.links) else b.model_copy(update={"links": links}))
            elif getattr(b, "doctype", None) is None or self._registry.has(str(b.doctype)):
                out.append(b)
        return out

    def _targets(self, ws: WorkspaceDef) -> list[str]:
        """Tous les DocTypes qu'un espace met en avant : raccourcis, listes, cartes de liens ET cartes de chiffres et graphiques."""
        return sorted({*ws.doctypes(), *(str(b.doctype) for b in ws.measured())})

    async def save_workspace_override(self, ctx: RequestContext, name: str, config: Any, scope: str | None = "org") -> dict[str, Any]:
        """Enregistre la disposition d'un espace de travail (celui d'un plugin, ou l'espace fabriqué d'un module).

        `scope=org` : pour toute l'organisation, il faut pouvoir ÉCRIRE tous les DocTypes que les blocs envoyés mettent en avant ;
        `scope=user` : la sienne seulement (elle passe avant celle de l'organisation), il suffit de pouvoir LIRE ce qu'elle met en avant.

        Les blocs que l'utilisateur ne voit pas (ses droits les lui cachent) ne sont jamais effacés : ils sont conservés tels quels à côté de
        leurs voisins (`overrides.keep_hidden`), il ne peut ni les lire ni les modifier.
        """
        self._enter(ctx, "doc.override.workspace.save", name)
        layer = self._layer(scope)
        base = self._base_workspace(ctx, name)
        if base is None:
            raise NotFound("workspace_not_found", f"espace {name!r} introuvable")
        cleaned = validate_workspace_override(self._registry, name, config)
        submitted = workspace_from_override(name, cleaned)
        # Un bloc d'extension (D28) vient du YAML d'un plugin : un habillage le DÉPLACE, le RETIRE ou change sa largeur, jamais n'en crée un
        # ni ne change ce qu'il reçoit (sinon quiconque écrit un seul type imposerait à toute l'organisation des props de son choix).
        offered = {_extension_key(b) for b in base.blocks if isinstance(b, ExtensionBlock)}
        if submitted and any(_extension_key(b) not in offered for b in submitted.blocks if isinstance(b, ExtensionBlock)):
            raise ValidationFailed(
                "un bloc d'extension ne s'ajoute ni ne se modifie par un habillage : il vient de l'espace du plugin", code="extension_block_not_offered"
            )
        targets = self._targets(submitted) if submitted else []
        if not targets:
            raise PermissionDenied()  # un espace sans DocType n'a pas de droit à exiger : on refuse plutôt que d'en inventer un
        for target in targets:
            self._scope(ctx, self._doctype(target), "write" if layer == "org" else "read")
        kind, key = (KIND_WORKSPACE, name) if layer == "org" else (KIND_WORKSPACE_USER, user_target(name, ctx.owner_id))
        async with self._query(ctx) as q:
            org_row = await q.get_override(KIND_WORKSPACE, name)
            mine_row = await q.get_override(KIND_WORKSPACE_USER, key) if layer == "user" else None
            # La disposition qu'on remplace : celle d'en dessous pour l'organisation (YAML), la sienne ou celle de l'organisation pour soi.
            current, _ = self._layered(base, {name: org_row["config"]} if org_row else {}, {name: mine_row["config"]} if mine_row else {})
            # Ce que l'utilisateur ne voit pas dans la disposition qu'il remplace : on le garde, sauf ce qui cite un type déchargé depuis
            # (le plugin qui l'apportait est parti) : le garder rendrait l'habillage invalide pour toujours.
            alive = self._prune_unloaded(current.blocks)
            _, shown, _ = self._serve_blocks(ctx, alive)
            merged = keep_hidden([b.model_dump(mode="json", exclude_none=True) for b in alive], shown, cleaned["blocks"])
            cleaned = validate_workspace_override(self._registry, name, {**cleaned, "blocks": merged})
            made = await q.put_override(kind, key, owner=ctx.owner_id, config=cleaned)
        return {"name": name, "config": made["config"], "layer": layer}

    async def delete_workspace_override(self, ctx: RequestContext, name: str, scope: str | None = "org") -> dict[str, Any]:
        """Retire la disposition personnalisée d'un espace (la sienne ; ou celle de l'organisation, qui exige d'écrire ce que l'espace du
        plugin met en avant et que l'utilisateur peut lire). Le YAML du plugin, ou l'espace fabriqué, reprend la main."""
        self._enter(ctx, "doc.override.workspace.delete", name)
        layer = self._layer(scope)
        base = self._base_workspace(ctx, name)
        if base is None:
            raise NotFound("workspace_not_found", f"espace {name!r} introuvable")
        if layer == "org":
            for target in self._targets(base):
                if self._readable(ctx, target) is not None:
                    self._scope(ctx, self._doctype(target), "write")
        kind, key = (KIND_WORKSPACE, name) if layer == "org" else (KIND_WORKSPACE_USER, user_target(name, ctx.owner_id))
        async with self._query(ctx) as q:
            await q.delete_override(kind, key)
        return {"name": name, "layer": layer}

