"""La méta et les espaces de travail : /meta, /workspaces et leurs couches."""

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
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Mapping, Protocol, Sequence, overload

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
from xcore_doctype.security.permissions import ACTIONS, DISCOVERY_ACTIONS, EVERY_FIELD, Action, Facts, FieldAccess, Scope, field_access, require, scope_for, stored_kind, within_restrictions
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
from .common import _cites_hidden, _restrict_meta, _canonical_defaults  # noqa: F401


class _Meta:

    def _shortcut(self, ctx: RequestContext, doctype: str, label: str | None, new: bool) -> dict[str, Any] | None:
        if not self._registry.has(doctype):
            return None
        d = self._registry.get(doctype).definition
        # Un réglage (document unique) n'est pas un raccourci d'application : tous les réglages vivent dans la page Paramètres du Desk.
        if d.single or not scope_for(d, ctx, "read").granted:
            return None
        return {"type": "shortcut", "doctype": d.name, "label": label or d.label or d.name, "icon": d.icon,
                "create": bool(new and not d.single and scope_for(d, ctx, "create").granted), "single": d.single}

    def _visible_block(self, ctx: RequestContext, b: Any) -> dict[str, Any] | None:
        """Le bloc tel que le Desk le reçoit, ou `None` : il parle d'un type que l'utilisateur ne peut pas lire."""
        if isinstance(b, ShortcutBlock):
            return self._shortcut(ctx, b.doctype, b.label, b.new)
        if isinstance(b, (NumberCardBlock, ChartBlock, QuickListBlock)):
            d = self._readable(ctx, str(b.doctype))
            if d is None:
                return None
            out = b.model_dump(mode="json", exclude_none=True)
            if _cites_hidden(out, field_access(d, ctx).hidden):
                return None  # il mesure ou filtre sur un champ que l'appelant ne lit pas (droits par champ)
            if isinstance(b, QuickListBlock):
                out.update(title_field=d.title_field, submittable=d.submittable, doctype_label=d.label or d.name)
            return out
        if isinstance(b, LinksCardBlock):
            links = []
            for link in b.links:
                d = self._readable(ctx, link.doctype)
                if d is not None:
                    links.append({"doctype": d.name, "label": link.label or d.label or d.name, "icon": d.icon})
            return {"type": "card", "title": b.title, "cols": b.cols, "links": links} if links else None
        return None

    def _serve_blocks(self, ctx: RequestContext, blocks: Sequence[Any]) -> tuple[list[dict[str, Any]], set[int], bool]:
        """Les blocs d'une liste, FILTRÉS par les droits de `ctx` : `(blocs servis, rangs montrés, y a-t-il du contenu)`.

        Titres, espacements et textes n'ont de sens qu'à côté d'une donnée : on les garde seulement si un bloc visible les suit. Les rangs
        montrés servent à retrouver ce que l'utilisateur NE VOIT PAS (pour le conserver quand il enregistre : `_keep_hidden`).

        Un bloc d'EXTENSION (D28) se montre comme une donnée (il garde le titre de sa section) mais n'est jamais du contenu À LUI SEUL :
        le serveur ne sait pas ce qu'il lit, il ne peut donc pas rendre visible un espace où l'utilisateur ne lit rien.
        """
        served: list[dict[str, Any]] = []
        shown: set[int] = set()
        pending: list[tuple[int, dict[str, Any]]] = []
        content = False
        for i, b in enumerate(blocks):
            if isinstance(b, HeaderBlock):
                # Un nouveau titre remplace celui dont la section n'a rien montré (les espacements, eux, se gardent).
                pending = [x for x in pending if x[1]["type"] == "spacer"] + [(i, b.model_dump(mode="json", exclude_none=True))]
            elif isinstance(b, (SpacerBlock, ParagraphBlock)):
                pending.append((i, b.model_dump(mode="json", exclude_none=True)))
            elif isinstance(b, ExtensionBlock):
                for j, x in pending:
                    served.append(x)
                    shown.add(j)
                pending = []
                served.append(b.model_dump(mode="json", exclude_none=True))
                shown.add(i)
            elif (item := self._visible_block(ctx, b)) is not None:
                for j, x in pending:
                    served.append(x)
                    shown.add(j)
                pending = []
                served.append(item)
                shown.add(i)
                content = True
        for j, x in pending:
            if x["type"] == "paragraph":  # une note de bas d'espace reste si l'espace a du contenu
                served.append(x)
                shown.add(j)
        return served, shown, content

    def _generated_workspace(self, ctx: RequestContext, module: str) -> WorkspaceDef | None:
        """L'espace FABRIQUÉ d'un module sans fichier d'espace : un aperçu (un compteur par type, puis les derniers documents du premier type),
        puis un raccourci par type lisible. Un module n'est jamais seulement une liste de liens. `None` si le module n'a rien de lisible."""
        types = [
            d for d in (self._registry.get(n).definition for n in self._registry.names())
            if not d.istable and not d.single and (d.module or "other") == module and scope_for(d, ctx, "read").granted
        ]
        if not types:
            return None
        types.sort(key=lambda d: (d.label or d.name).lower())
        tones = ("blue", "teal", "orange", "purple", "green", "red")
        first = types[0]
        blocks: list[dict[str, Any]] = [{"type": "header", "text": "Aperçu"}]
        blocks += [{"type": "number_card", "label": d.label or d.name, "doctype": d.name, "function": "count", "color": tones[i % len(tones)], "cols": 3} for i, d in enumerate(types[:4])]
        # Le libellé du TYPE, pas une phrase (« Derniers : … ») : un catalogue de traduction traduit un texte source, jamais un assemblage.
        blocks.append({"type": "quick_list", "label": first.label or first.name, "doctype": first.name, "limit": 5, "cols": 12})
        blocks.append({"type": "header", "text": "Accès"})
        blocks += [{"type": "shortcut", "doctype": d.name, "new": True} for d in types]
        made = parse_workspace({"schema_version": 1, "name": module, "label": module_label(module), "blocks": blocks})
        return with_contributions(made, self._registry.contributions_to(module))  # D27 : les blocs d'autres plugins suivent

    def _base_workspace(self, ctx: RequestContext, name: str) -> WorkspaceDef | None:
        """L'espace tel que le plugin le décrit (son YAML), ou l'espace fabriqué du module : ce qui reste quand on retire tout habillage."""
        declared = next((w for w in self._registry.workspaces() if w.name == name), None)
        return declared or self._generated_workspace(ctx, name)

    @staticmethod
    def _layered(base: WorkspaceDef, org: Mapping[str, Any], mine: Mapping[str, Any]) -> tuple[WorkspaceDef, str | None]:
        """Couches, de la plus à l'extérieur à la plus proche de l'utilisateur : YAML -> habillage de l'organisation -> habillage personnel.
        Un habillage devenu invalide (un type a disparu) est ignoré au profit de la couche du dessous, jamais une page cassée."""
        for layer, source in (("user", mine), ("org", org)):
            if base.name in source and (found := workspace_from_override(base.name, source[base.name])) is not None:
                return found, layer
        return base, None

    def _workspace_out(self, ctx: RequestContext, ws: WorkspaceDef, blocks: list[dict[str, Any]], layer: str | None) -> dict[str, Any]:
        targets = {b["doctype"] for b in blocks if b.get("doctype")} | {link["doctype"] for b in blocks for link in b.get("links", [])}
        shareable = bool(targets) and all(self._registry.has(t) and scope_for(self._registry.get(t).definition, ctx, "write").granted for t in targets)
        return {"name": ws.name, "label": ws.label, "icon": ws.icon, "description": ws.description, "blocks": blocks,
                "layer": layer, "shareable": shareable}

    def list_workspaces(
        self, ctx: RequestContext, *, overrides: Mapping[str, Any] | None = None, personal: Mapping[str, Any] | None = None,
        translation_override: tuple[Mapping[str, str], Mapping[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Les espaces de travail que l'utilisateur voit, dans l'ordre de la barre latérale (voir `workspaces.py`).

        `overrides` : les habillages de l'ORGANISATION par nom d'espace ; `personal` : ceux de l'utilisateur (`xdt_layout_override`, chargés par
        `fetch_workspaces`). Le plus proche de l'utilisateur gagne ; sans habillage, le YAML du plugin s'applique. Un module sans fichier
        d'espace a un espace fabriqué, qui s'habille comme les autres.

        Tout est FILTRÉ par ses droits : un raccourci vers un type qu'il ne peut pas lire disparaît, une section sans raccourci aussi, un
        espace vide aussi. `create` (le « + ») n'est offert qu'à qui peut créer. `layer` dit d'où vient la disposition (`user`, `org`, ou
        `null` = celle du plugin) et `shareable` si l'utilisateur peut l'enregistrer pour toute l'organisation (il peut écrire ce qu'elle montre).
        """
        self._enter(ctx, "meta.workspaces")
        org, mine = overrides or {}, personal or {}
        out: list[dict[str, Any]] = []
        covered: set[str] = set()
        for declared in self._registry.workspaces():
            covered.add(declared.name)
            ws, layer = self._layered(declared, org, mine)
            blocks, _, content = self._serve_blocks(ctx, ws.blocks)
            if content:
                out.append(self._workspace_out(ctx, ws, blocks, layer))
        modules = {(d.module or "other") for d in (self._registry.get(n).definition for n in self._registry.names()) if not d.istable and not d.single}
        generated: list[tuple[str, WorkspaceDef]] = []
        for module in modules - covered:
            base = self._generated_workspace(ctx, module)
            if base is not None:
                generated.append((module, base))
        for module, base in sorted(generated, key=lambda kv: module_label(kv[0]).lower()):
            ws, layer = self._layered(base, org, mine)
            blocks, _, content = self._serve_blocks(ctx, ws.blocks)
            if content:
                out.append(self._workspace_out(ctx, ws, blocks, layer))
        return self.translations.localize_workspaces(out, ctx.language, translation_override)

    def desk_extensions_visible(self, ctx: RequestContext, served: Iterable[str]) -> list[str]:
        """Les extensions JavaScript du Desk (D28) que cet utilisateur peut voir, parmi `served` (ce que l'opérateur laisse servir).

        Une extension appartient à un plugin : elle n'est montrée que si l'utilisateur peut ÉCRIRE au moins un DocType que ce
        plugin possède — un rôle qui ne donne que la lecture ne voit rien du module (les écrans de l'extension lisent les
        données du module, la lecture seule n'y donne rien). Un plugin sans DocType n'a pas de module à juger : son extension
        reste visible, ses routes jugent ses droits comme avant. Le code, lui, reste public et servi : ce filtrage n'est
        qu'une visibilité, jamais une protection — le serveur juge chaque appel de l'extension.
        """
        self._enter(ctx, "desk.extensions")
        owned: dict[str, list[DocTypeDef]] = {}
        for name in self._registry.names():
            owner = self._registry.owner_of(name)
            if owner is not None and not self._registry.get(name).definition.istable:
                owned.setdefault(owner, []).append(self._registry.get(name).definition)
        return [name for name in served if name not in owned or any(scope_for(d, ctx, "write").granted for d in owned[name])]

    def get_meta(
        self, ctx: RequestContext, doctype: str, *, override: Mapping[str, Any] | None = None, dashboard: Mapping[str, Any] | None = None,
        dashboard_layer: str | None = None, shared: str | None = None, restricted: bool = False,
        compiled: CompiledDocType | None = None, workflow: WorkflowRules = NO_WORKFLOW_RULES, workflow_def: Any = None,
        translation_override: tuple[Mapping[str, str], Mapping[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Définition + droits effectifs (`all` | `restricted` | `none` par action). Les règles ne sont jamais exposées.

        `override` : l'habillage de formulaire (`xdt_layout_override`) pour ce tenant, appliqué à `layout` et aux champs ; `dashboard` : celui
        du tableau de bord, qui remplace `views.dashboard`.
        """
        self._enter(ctx, "meta.get", doctype)
        # `compiled` : le type tel qu'une organisation le voit (ses champs ajoutés compris, §3.5) ; sinon celui du registre.
        compiled = compiled or self._doctype(doctype)
        d = compiled.definition
        rights = {a: scope_for(d, ctx, a).level for a in ACTIONS}
        if all(rights[a] == "none" for a in DISCOVERY_ACTIONS):
            if shared is None:
                raise PermissionDenied()
            # Aucun rôle, mais des documents de ce type partagés avec lui (`shared` : « read » ou « write ») : de quoi ouvrir CES fiches.
            rights["read"] = "restricted"
            if shared == "write":
                rights["write"] = "restricted"
        if restricted:  # une permission utilisateur borne ce que ses rôles donnent : « tout » serait faux (le Desk griserait à tort)
            rights = {a: "restricted" if level == "all" else level for a, level in rights.items()}
        if d.single:
            rights["delete"] = "none"  # un document unique ne se crée ni ne se supprime : on le modifie
        meta = d.model_dump(mode="json", exclude_none=True, exclude={"permissions", "hooks"})
        for field in meta["fields"]:
            # Le navigateur reçoit l'ARBRE compilé (jamais la chaîne) : il n'a pas de parseur, il n'évalue que l'arbre.
            conditions = compiled.conditions.get(field["fieldname"], {})
            for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on"):
                field.pop(kind, None)
                if kind in conditions:
                    field[kind] = conditions[kind]
        _canonical_defaults(meta["fields"])
        # Les défauts « aujourd'hui » se lisent dans le fuseau de l'organisation, celui des séries de numérotation et des contrôles de date.
        meta["timezone"] = str(self._timezone)
        if d.source:
            meta["track_changes"] = False  # le moteur ne stocke pas ses documents : pas d'historique (la source a le sien)
            meta["virtual"] = True
        meta["layout"] = d.effective_layout()
        meta["list_columns"] = d.list_columns()
        meta["views"] = d.effective_views()
        meta["rights"] = rights
        if extended := self._registry.extensions_of(d.name):
            # Qui a ajouté quels champs (D26) : la fiche et la documentation d'API le disent. Les hooks restent privés, comme ceux du DocType.
            meta["extended_by"] = [{"plugin": x["plugin"], "label": x["label"] or module_label(x["plugin"]), "fields": x["fields"]} for x in extended]
        if compiled.children:
            # La grille d'un champ Table a besoin des champs de ses lignes : ils voyagent avec le parent, jamais seuls.
            meta["children"] = {
                name: {"name": name, "label": c.label or name, "fields": c.model_dump(mode="json", exclude_none=True)["fields"]}
                for name, c in compiled.children.items()
            }
            for cname, child in meta["children"].items():
                _canonical_defaults(child["fields"])
                # Les conditions d'une ligne arrivent en arbres, comme celles du document : le navigateur ne parse jamais de chaîne.
                for cfield in child["fields"]:
                    mine = compiled.row_conditions.get(cname, {}).get(cfield["fieldname"], {})
                    for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on"):
                        cfield.pop(kind, None)
                        if kind in mine:
                            cfield[kind] = mine[kind]
        # La langue AVANT l'habillage : un libellé que l'organisation a choisi (dans SA langue) gagne sur la traduction du YAML.
        self.translations.localize_meta(meta, ctx.language, translation_override)
        if override:
            # Les retouches d'écriture (obligatoire, lecture seule, défaut) sont montrées telles que le serveur les appliquera : `form_rules`, tolérante.
            apply_form_override(meta, override, form_rules(compiled, override))
        # L'automate tel que l'organisation l'a resserré : une transition fermée n'est pas annoncée (§3.6).
        apply_workflow_override(meta, workflow, workflow_def)
        if dashboard and apply_dashboard_override(meta, dashboard, d.name):
            meta["views"]["dashboard_layer"] = dashboard_layer  # d'où vient ce tableau de bord : `user` (le sien) ou `org`
        meta["views"]["dashboard_shareable"] = rights["write"] != "none"  # il peut l'enregistrer pour toute l'organisation
        _restrict_meta(meta, self._access(ctx, compiled))
        return meta

