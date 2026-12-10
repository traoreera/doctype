"""Service `Document` : la seule porte vers les données (process/doctype.md §5, D20).

Les routes HTTP et les actions xcore ne sont que des enveloppes qui construisent un
`RequestContext`. Ce service ne lit jamais d'état ambiant.

Permissions (D6) : refus par défaut. Une action est refusée (403) si aucune règle ne l'accorde aux rôles de
l'utilisateur ; un document hors du périmètre de LECTURE est « introuvable » (404), pour ne pas révéler son
existence. Modifier ou supprimer exige donc de pouvoir lire le document, puis d'avoir l'action sur sa valeur
actuelle ET, pour une écriture, sur la valeur écrite (on ne crée ni ne déplace un document hors de son périmètre).
Le contexte système n'est pas soumis aux permissions (D20) mais reste journalisé.

Ordre d'une sauvegarde (process/doctype.md §11, D2, D21) :
1. identité, permission de l'action, disponibilité des hooks (un hook référencé mais non enregistré REFUSE la
   sauvegarde : ne jamais l'appliquer sans validation) ;
2. validation stricte du schéma, puis contrôle de la valeur écrite par le périmètre de permission ;
3. hooks `action:` (plugins sandboxés), SANS connexion ni verrou tenus : la réponse est revalidée ;
4. transaction : hooks de confiance `validate` puis `before_save`, revalidation, écriture avec contrôle de version ;
5. commit, sortie du bloc de session, puis `after_save` et événement : des notifications qui ne défont rien.
Les hooks `action:` s'exécutent donc AVANT les hooks de confiance, quel que soit l'événement qui les déclare.

Documents soumettables (palier 40 %, phase A) : un brouillon (`docstatus` 0) se soumet (1), un document soumis s'annule (2) et un
document annulé s'amende (une copie en brouillon). Soumettre ou annuler est UNE transaction :
1. identité, droit `submit` / `cancel` sur la valeur actuelle du document, état de départ, version, hooks disponibles ;
2. transaction : le changement d'état D'ABORD (un `UPDATE` conditionnel sur l'état et la version : une soumission rejouée ou
   simultanée n'en passe qu'une, et sur SQLite c'est cette écriture qui prend le verrou de la base pour tout le reste) ;
3. l'entrée d'historique, puis les hooks `on_submit` / `on_cancel`, qui peuvent écrire d'autres documents (`HookTransaction`)
   et tout annuler en refusant ;
4. commit, puis l'événement `doctype.<nom>.after_submit` / `after_cancel` (sans contenu).
Un document soumis ou annulé est figé : ni modification ni suppression.
"""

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

from . import aggregation, compute, fieldtypes, integrity, memory
from .builder import NO_RULES, NO_WORKFLOW_RULES, CompiledDocType, FormRules, WorkflowRules, required_defaults, same_value
from .expr import evaluate
from .decimals import MAX_DIGITS, canonical
from .context import RequestContext
from .db.rls import bind_tenant
from .db.tables import SystemTables
from .errors import (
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
from .hooks import ActionHooks, HookEvent, HookRegistry, HookSettings
from .notification_rules import DocEvent
from .files import ATTACHMENT_FIELD
from .permissions import ACTIONS, DISCOVERY_ACTIONS, EVERY_FIELD, Action, Facts, FieldAccess, Scope, field_access, require, scope_for, stored_kind, within_restrictions
from .presence import Presence
from .query import CANCELLED, DRAFT, STATUS_WORDS, SUBMITTED, SYSTEM_SORTABLE, Query, StoredDoc, UniqueViolation
from .registry import DocTypeRegistry
from .mapping import already_done, map_document, nothing_left
from .schema import DECIMAL_TYPES, FILE_TYPES, LINK_FILTER_REF, MAX_MAPPING_SOURCES, TODAY, DocTypeDef, FieldDef, NamingField, NamingTemplate, parse_definition
from .sealing import MASK, PREFIX as SEALED_PREFIX, Sealer
from .sources import DocumentSource, DocumentSources
from .overrides import (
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
from .workspaces import (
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
from .translations import Translations, parse_catalog
from .flows import NoFlows
from .realtime import NoRealtime
from .versions import diff, snapshot

MAX_PAGE = 200
DEFAULT_PAGE = 20
MAX_SEARCH = 50
# Ce qu'un hook lit d'un coup dans sa transaction (`tx.find`) : assez pour les écritures d'une pièce, pas pour parcourir un grand livre.
MAX_FIND = 500
# Documents d'une lecture EN UNE PASSE par une route de plugin (`DocumentService.find`) : un mois de grand livre d'une grosse organisation y
# tient. Au-delà, un REFUS (`too_many_documents`) plutôt qu'une lecture tronquée — un total faux ne se voit pas — ou qu'un processus qui
# tiendrait en mémoire tout ce qu'une base peut rendre.
MAX_SCAN = 100_000
MAX_HISTORY = 200
MAX_TREE_DEPTH = 200  # niveaux d'ancêtres qu'un `views.tree` accepte (palier 90 : la boucle et la profondeur se refusent à l'écriture)
MAX_NAME = 140  # largeur de la colonne `name`
MAX_UNIQUE_VALUE = 500  # largeur de la colonne `value` de xdt_unique
MAX_BULK = 100  # documents par action en lot
MAX_TRASH_PAGE = 100  # documents par page de corbeille
BULK_ACTIONS = ("update", "delete", "submit", "cancel")
# Un nom se lit dans une URL (`/app/Client/<nom>`) et dans un chemin d'API : ni séparateur, ni caractère de contrôle, ni ce qui change le sens d'une URL.
_FORBIDDEN_IN_NAME = re.compile(r"[\x00-\x1f\x7f/\\?#%]")
RESERVED_NAMES = frozenset({"new"})  # `/app/<Type>/new` ouvre le formulaire de création : un document de ce nom serait inatteignable


def valid_name(value: Any, field: str = "name") -> str:
    """Un nom de document choisi (par l'utilisateur ou tiré d'un champ), ou une `ValidationFailed` adressée à `field`."""

    def refuse(msg: str) -> ValidationFailed:
        return ValidationFailed(details=[{"field": field, "msg": msg, "type": "invalid_name"}])

    if not isinstance(value, str) or not value:
        raise refuse("Un nom est un texte non vide")
    if value != value.strip():
        raise refuse("Le nom ne commence ni ne finit par une espace")
    if len(value) > MAX_NAME:
        raise refuse(f"Le nom dépasse {MAX_NAME} caractères")
    if _FORBIDDEN_IN_NAME.search(value):
        raise refuse("Le nom ne peut contenir ni / \\ ? # %, ni caractère de contrôle")
    if value.lower() in RESERVED_NAMES:
        raise refuse(f"« {value} » est un mot réservé")
    return value


# action -> (état de départ, état d'arrivée, hook de la transition)
_TRANSITIONS = {"submit": (DRAFT, SUBMITTED, "on_submit"), "cancel": (SUBMITTED, CANCELLED, "on_cancel")}
_AMENDMENT = re.compile(r"^(?P<root>.+)-(?P<n>\d+)$")


class _Logger(Protocol):
    def info(self, msg: str, **kw: Any) -> None: ...
    def error(self, msg: str, **kw: Any) -> None: ...
    def warning(self, msg: str, **kw: Any) -> None: ...


# Revalide une valeur (schéma strict, puis périmètre d'écriture) et retourne les données à stocker. `old` n'est fourni
# que pour l'entrée d'un CLIENT : il active `read_only_depends_on`, qu'un hook a le droit de contourner. `rules` (l'habillage
# de l'organisation : obligatoire, lecture seule) aussi, pour l'entrée d'un client seulement.
Finalize = Callable[..., dict[str, Any]]


class DocumentService:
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
        from .flownodes import FlowCatalog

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

    @overload
    async def sum(self, ctx: RequestContext, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: None = None) -> Decimal: ...
    @overload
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
            compiled.definition, group_by=group_by, bucket=bucket, metrics=metrics, periods=periods, limit=limit, hidden=hidden
        )
        coerced = aggregation.validate_filters(compiled, filters, hidden=hidden)
        keys = aggregation.window(spec, now=self._clock(), tz=self._timezone)
        if (source := self._source(compiled)) is not None:
            chosen = memory.select(compiled.definition, memory.visible(await self._source_docs(ctx, compiled, source), scope), coerced)
            rows, truncated = memory.aggregate(compiled.definition, chosen, group=spec.group, metrics=spec.metrics, keys=keys, limit=spec.limit)
            return aggregation.result(compiled.definition, spec, rows, keys, truncated=truncated)
        async with self._query(ctx) as q:
            rows, truncated = await q.aggregate(
                compiled.definition, filters=coerced, group=spec.group, metrics=spec.metrics, keys=keys, limit=spec.limit, scope=scope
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

    # ── Écriture ──────────────────────────────────────────────
    async def create(self, ctx: RequestContext, doctype: str, data: Any, *, name: Any = None) -> dict[str, Any]:
        """`name` : le nom choisi, seulement pour un DocType `naming: prompt` (et alors obligatoire) ; tout autre nommage le refuse (il vient du système)."""
        self._enter(ctx, "doc.create", doctype)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : on l'enregistre, on ne le crée pas", code="single_document")
        scope = self._scope(ctx, compiled, "create")
        self._check_sealed_lookalikes(compiled, data, None)
        if (source := self._source(compiled)) is not None:
            if name is not None:
                raise ValidationFailed(f"{doctype} est un DocType virtuel : sa source nomme les documents", code="name_not_allowed")
            return await self._create_virtual(ctx, compiled, scope, data, source)
        self._require_hooks(compiled)
        return await self._create(ctx, compiled, scope, data, requested=name)

    @staticmethod
    def _requested_name(compiled: CompiledDocType, requested: Any) -> str | None:
        """Le nom que le client impose : obligatoire pour `naming: prompt`, refusé pour tout autre nommage."""
        if compiled.definition.naming == "prompt":
            if requested is None:
                raise ValidationFailed(details=[{"field": "name", "msg": "Donnez un nom au document", "type": "missing"}])
            return valid_name(requested)
        if requested is not None:
            raise ValidationFailed(f"{compiled.definition.name} nomme ses documents lui-même : `name` n'est pas permis", code="name_not_allowed")
        return None

    async def _create(
        self, ctx: RequestContext, compiled: CompiledDocType, scope: Scope, data: Any,
        *, name: str | None = None, amended_from: str | None = None, requested: Any = None, copied: Mapping[str, Any] | None = None,
        restoring: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Création d'un brouillon. `name` : un nom imposé (un amendement), qui remplace la numérotation du DocType. `requested` : le nom que le client demande (`naming: prompt`).
        `copied` : les valeurs recopiées d'un document annulé (un amendement), dont les liens ne se jugent pas sur l'état de leur cible (`_check_links`)."""
        doctype = compiled.definition.name
        compiled, rules = await self._tenant_view(ctx, compiled)  # les champs ajoutés par l'organisation font partie du type ici
        naming = compiled.definition.naming
        if name is None:
            name = self._requested_name(compiled, requested)
        facts = await self._facts(ctx, scope, None)
        finalize = self._finalizer(compiled, scope, ctx.owner_id, facts)
        # Droits par champ : la SAISIE d'un client. Un amendement et une restauration recopient ce qui était enregistré (le serveur
        # copie, personne ne saisit) : les champs réservés y reviennent tels quels, sans que l'appelant les ait vus.
        access = EVERY_FIELD if amended_from is not None or restoring is not None else self._access(ctx, compiled)
        data = self._guard_fields(access, compiled, data, None)
        chosen = name is not None and amended_from is None  # un nom que le CLIENT choisit (`naming: prompt`) ; un nom tiré d'un champ l'est aussi
        if restoring is not None:
            # Une restauration recopie ce qui était enregistré : ses liens ne se rejugent pas sur l'état de leur cible (comme un
            # amendement), et ce que l'organisation exige depuis ne la bloque pas (la prochaine modification l'exigera).
            copied = restoring["data"]
            rules = replace(rules, mandatory=frozenset())
        if amended_from is not None:
            # Un amendement est la copie qu'on va CORRIGER : ce que l'organisation exige depuis s'y saisira (la mise à jour et la soumission
            # l'exigent). L'exiger ici rendrait l'amendement impossible, la copie se faisant sans saisie. Ses défauts, eux, s'appliquent.
            rules = replace(rules, mandatory=frozenset())
        clean = finalize(self._with_today(compiled, self._with_defaults(compiled, data, rules)), rules=rules)
        if access.read_only:
            self._check_field_writes(access, compiled, clean, self._server_defaults(access, compiled, data, rules), sent=data)
        series = None if name else compiled.definition.series
        by_field = naming if isinstance(naming, NamingField) and not name else None
        by_template = naming if isinstance(naming, NamingTemplate) and not name else None
        # `hash` : le nom existe d'emblée. `owner` : l'identifiant de celui qui crée (un document par utilisateur ; le second est refusé, 409).
        # Série : il n'existe qu'à l'insertion (voir plus bas), les hooks reçoivent `None` ; un nom tiré d'un champ n'existe qu'une fois les hooks passés (ils peuvent le changer).
        name = name or (ctx.owner_id if naming == "owner" else None if (series or by_field or by_template) else secrets.token_hex(6))
        clean = await self._action_phase(ctx, compiled, name, clean, None, finalize)
        async with self._query(ctx) as q:
            clean = await self._fetched(ctx, q, compiled, clean, None, finalize)
            clean = await self._trusted_phase(ctx, compiled, q, name, clean, None, finalize)
            clean = await self._fetched(ctx, q, compiled, clean, None, finalize)  # un hook a pu changer un lien
            if by_field is not None:
                name = valid_name(str(clean[by_field.field]), by_field.field)
                chosen = True
            if by_template is not None:
                name = await self._templated_name(q, compiled, by_template, clean, ctx)
                chosen = True  # composé de valeurs que le client envoie : il se juge comme un nom choisi
            # Une permission utilisateur sur CE type vaut aussi pour le nom qu'on choisit : ni créer hors de ce qu'on voit, ni sonder par le
            # 409 d'un nom déjà pris quels documents cachés existent. Avant l'insertion, donc avant toute réponse « existe déjà ». Un nom
            # engendré (aléatoire, série, propriétaire) ne se choisit pas : il ne sonde rien.
            if chosen and scope.restrict and not within_restrictions(scope.restrict, facts.restrictions, clean, name):
                raise PermissionDenied()
            clean = self._seal(compiled, clean, None)
            if restoring is not None:
                clean.update(restoring["secrets"])  # les secrets reviennent CHIFFRÉS tels qu'ils étaient : jamais re-scellés ni lus
            await self._check_links(ctx, q, compiled, clean, None, copied=copied)
            await self._check_tree(ctx, q, compiled, clean, name, None)
            await self._check_mapping_rows(ctx, q, compiled, clean, None)
            # D29 : à la création comme à la modification ; un amendement recopie ses liens, qui ne se rejugent pas (comme leur état).
            await self._check_link_filters(ctx, q, compiled, clean, copied)
            await self._check_files(q, compiled, clean, None)
            if series:
                # En DERNIER dans la transaction : le verrou du compteur n'est tenu que le temps du reste de l'écriture, et
                # une erreur plus haut ne consomme aucun numéro. Le compteur et le document se valident ensemble : pas de trou.
                now = self._clock().astimezone(self._timezone)
                name = series.render(now, await q.next_number(doctype, series.key(now)))
            try:
                # Un document naît dans le PREMIER état de son workflow : sans état initial, aucune transition ne partirait.
                wf = compiled.definition.workflow
                state = wf.initial if wf else None
                if restoring is not None and wf and restoring["workflow_state"] in {st.name for st in wf.states}:
                    state = restoring["workflow_state"]  # un brouillon « À approuver » le redevient ; un état disparu du YAML : le premier
                doc = await q.insert(
                    doctype, name, clean, amended_from=amended_from, workflow_state=state,
                    owner=restoring["owner"] if restoring is not None else None,
                )
            except AlreadyExists:
                if restoring is not None:
                    raise AlreadyExists(f"{doctype} {name!r} : ce nom est repris par un autre document, renommez-le avant de restaurer") from None
                if amended_from is None:
                    raise
                raise DoctypeError("already_amended", f"{doctype} {amended_from!r} a déjà été amendé", status=409) from None
            if restoring is not None and not await q.trash_remove(doctype, restoring["id"]):
                raise VersionConflict(f"{doctype} {name!r} a déjà été restauré ou purgé")
            await self._sync_unique(q, compiled, doc)
            await self._record(q, ctx, compiled, doc, "restore" if restoring is not None else "create", None, doc.data)
        await self._after_save(ctx, compiled, doc, None)
        return self._present(doc, ctx)

    async def _templated_name(
        self, q: Query, compiled: CompiledDocType, naming: NamingTemplate, clean: Mapping[str, Any], ctx: RequestContext | None,
    ) -> str:
        """Le nom d'un DocType `naming: {template}` : ses jetons remplacés par les valeurs du document, ou du document qu'un Link désigne.

        Un jeton vide refuse la création en nommant le champ (`naming_incomplete`) : un nom « 411 -  » ne nommerait rien. La cible
        d'un saut se lit avec le périmètre de LECTURE de l'appelant (`ctx`), comme `fetch_from` : une cible qu'il ne lit pas est
        « introuvable », exactement comme le contrôle des liens le dira. `ctx` absent : un hook (`tx.create`), périmètre système.
        """
        fields = compiled.definition.field_map
        targets: dict[str, StoredDoc | None] = {}

        def missing(field: str, msg: str) -> ValidationFailed:
            return ValidationFailed(details=[{"field": field, "msg": msg, "type": "naming_incomplete"}])

        parts: dict[tuple[str, str | None], str] = {}
        for first, rest in naming.tokens:
            value = clean.get(first)
            if value is None or value == "":
                raise missing(first, "Ce champ compose le nom du document : il est obligatoire")
            if rest is None:
                parts[(first, None)] = str(value)
                continue
            target_type = str(fields[first].options)
            if first not in targets:
                tscope = Scope.everything("read") if ctx is None else scope_for(self._registry.get(target_type).definition, ctx, "read")
                targets[first] = await q.get(target_type, str(value), scope=tscope) if tscope.granted else None
            target = targets[first]
            if target is None:
                raise ValidationFailed(details=[{"field": first, "msg": f"{self._registry.get(target_type).definition.label or target_type} introuvable : {value!r}", "type": "link_not_found"}])
            cited = target.data.get(rest)
            if cited is None or cited == "":
                label = self._registry.get(target_type).definition.field_map[rest].label or rest
                raise missing(first, f"Le nom du document reprend « {label} » de ce {self._registry.get(target_type).definition.label or target_type}, qui est vide")
            parts[(first, rest)] = str(cited)
        return valid_name(naming.render(lambda first, rest: parts[(first, rest)]), next(iter(naming.tokens))[0])

    async def update(
        self, ctx: RequestContext, doctype: str, name: str, data: Any, version: Any
    ) -> dict[str, Any]:
        self._enter(ctx, "doc.update", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            if name != doctype:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            if version == 0 and not isinstance(version, bool):
                # Le premier enregistrement d'un document unique : il n'existe pas encore, on le crée sous le nom de son type.
                self._require_hooks(compiled)
                scope = self._scope(ctx, compiled, "create")
                self._check_sealed_lookalikes(compiled, data, None)
                try:
                    return await self._create(ctx, compiled, scope, data, name=doctype)
                except AlreadyExists:
                    raise VersionConflict(f"{doctype} a été enregistré entre-temps (rechargez-le)") from None
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire pour une mise à jour", code="version_required")
        current, write = await self._load_for_change(ctx, compiled, name, "write")
        # Un document soumis ne laisse modifier que ses champs `allow_on_submit` ; annulé, il est figé tout à fait.
        after_submit = current.docstatus == SUBMITTED and bool(compiled.definition.editable_after_submit)
        if current.docstatus != DRAFT and not after_submit:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il n'est plus modifiable")
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")
        self._check_sealed_lookalikes(compiled, data, current.data)
        if (source := self._source(compiled)) is not None:
            return await self._update_virtual(ctx, compiled, write, current, data, version, source)
        self._require_hooks(compiled)
        compiled, rules = await self._tenant_view(ctx, compiled)
        finalize = self._finalizer(compiled, write, current.owner, await self._facts(ctx, write, name), name)
        if after_submit:
            # Soumis, seuls ses champs `allow_on_submit` se changent encore : l'obligation de l'habillage ne vaut que pour eux. Un champ figé
            # qu'on a rendu obligatoire après la soumission ne se remplira plus, le document resterait sinon immodifiable.
            rules = replace(rules, mandatory=rules.mandatory & frozenset(compiled.definition.editable_after_submit))
        access = self._access(ctx, compiled)
        clean = finalize(self._guard_fields(access, compiled, data, current.data), old=current.data, rules=rules)
        self._check_field_writes(access, compiled, clean, current.data)
        if after_submit:
            self._check_frozen(compiled, clean, current.data)
        clean = await self._action_phase(ctx, compiled, name, clean, current.data, finalize)
        async with self._query(ctx) as q:
            if not after_submit:  # un document soumis ne relit plus ses liens : ce qu'il a copié reste ce qu'il était à la soumission
                clean = await self._fetched(ctx, q, compiled, clean, current.data, finalize)
            clean = await self._trusted_phase(ctx, compiled, q, name, clean, current.data, finalize)
            if after_submit:
                self._check_frozen(compiled, clean, current.data)  # un hook ne dégèle rien non plus
            else:
                clean = await self._fetched(ctx, q, compiled, clean, current.data, finalize)
            clean = self._seal(compiled, clean, current.data)
            await self._check_links(ctx, q, compiled, clean, current.data)
            await self._check_tree(ctx, q, compiled, clean, name, current.data)
            await self._check_mapping_rows(ctx, q, compiled, clean, current.data)
            await self._check_link_filters(ctx, q, compiled, clean, current.data)
            await self._check_files(q, compiled, clean, current.data)
            # Le périmètre et la version sont dans le WHERE : une modification concurrente échoue en 409.
            doc = await q.update(doctype, name, clean, version, scope=write, docstatus=current.docstatus)
            await self._sync_unique(q, compiled, doc)
            await self._record(q, ctx, compiled, doc, "update", current.data, doc.data)
            written = await self._tx_hooks(ctx, compiled, q, doc, "on_update_after_submit", old=current.data) if after_submit else _TxWrites()
        await self._after_save(ctx, compiled, doc, current.data)
        await self._settle(ctx, written)
        await self._release_files(ctx, compiled, current.data, doc.data)  # un fichier remplacé ou retiré n'a plus de raison d'exister
        return self._present(doc, ctx)

    async def delete(self, ctx: RequestContext, doctype: str, name: str) -> None:
        self._enter(ctx, "doc.delete", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : il ne se supprime pas", code="single_document")
        current, scope = await self._load_for_change(ctx, compiled, name, "delete")
        if current.docstatus != DRAFT:
            raise DocumentLocked(f"Suppression impossible : {doctype} {name!r} est {STATUS_WORDS[current.docstatus]} (seul un brouillon se supprime)")
        if (source := self._source(compiled)) is not None:
            async with self._query(ctx) as q:
                await self._check_not_referenced(q, doctype, name, current.data)
            await self._call_source(compiled, source.remove(ctx, compiled.definition, name))
            async with self._query(ctx) as q:
                attached = await q.remove_collaboration(doctype, name)  # commentaires, assignations et pièces jointes ne lui survivent pas
            if attached and self.files is not None:
                try:
                    await self.files.release(ctx, {fid: (doctype, ATTACHMENT_FIELD) for fid in attached})
                except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression qui échoue après coup
                    self._log.error("attachment release failed", doctype=doctype, error=repr(e))
            return
        async with self._query(ctx) as q:
            await self._check_not_referenced(q, doctype, name, current.data)
            written = await self._tx_hooks(ctx, compiled, q, current, "on_trash")  # peut refuser la suppression, ou écrire ce qui doit suivre
            removed = await q.delete(doctype, name, scope=scope)
            if not removed:
                # Le document existait et était supprimable à la lecture : il a changé entre-temps.
                raise VersionConflict(f"{doctype} {name!r} a été modifié pendant la suppression")
            await self._record(q, ctx, compiled, current, "delete", current.data, None)
            # À la corbeille, tel qu'il était, dans la MÊME transaction : une suppression défaite ne laisse rien dans la corbeille. Les
            # fichiers de ses champs restent en place (une restauration les retrouve) ; ils partent à la purge.
            await q.put_trash(current, deleted_by=ctx.user_id or f"system:{ctx.reason}", files=self._field_files(compiled, current.data))
            await q.drop_unique(doctype, name)  # ses valeurs uniques redeviennent libres
            # Les assignés ouverts, lus AVANT de disparaître avec le document : une règle « Suppression » qui les prévient les trouve.
            assignees = tuple(a["assignee"] for a in await q.assignments(doctype, name) if a.get("status") == "open") if self.notifications else None
            attached = await q.remove_collaboration(doctype, name)  # commentaires, assignations et pièces jointes disparaissent avec lui
        await self._after_delete(ctx, compiled, current, assignees=assignees)
        await self._settle(ctx, written)
        if attached and self.files is not None:
            try:
                await self.files.release(ctx, {fid: (doctype, ATTACHMENT_FIELD) for fid in attached})
            except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression qui échoue après coup
                self._log.error("attachment release failed", doctype=doctype, error=repr(e))

    # ── Corbeille (process/programme.md groupe 2, élément 7) ──
    @staticmethod
    def _field_files(compiled: CompiledDocType, data: Mapping[str, Any]) -> list[str]:
        return [str(data[f.fieldname]) for f in compiled.definition.fields if f.fieldtype in FILE_TYPES and data.get(f.fieldname)]

    def _trash_type(self, doctype: str) -> CompiledDocType:
        """Un type dont les documents passent par la corbeille : stocké ici (pas unique, pas virtuel ; un enfant n'existe pas seul)."""
        compiled = self._doctype(doctype)
        d = compiled.definition
        if d.single or d.source is not None:
            raise ValidationFailed(f"{doctype} n'a pas de corbeille (document unique ou virtuel)", code="no_trash")
        return compiled

    def _trash_item(self, compiled: CompiledDocType, row: Mapping[str, Any]) -> dict[str, Any]:
        d = compiled.definition
        title = row["data"].get(d.title_field) if d.title_field else None
        return {
            "id": row["id"], "name": row["name"], "title": title if isinstance(title, str) and title else None,
            "owner": row["owner"], "deleted_by": row["deleted_by"], "deleted_at": row["deleted_at"].isoformat(),
            "creation": row["creation"].isoformat(), "workflow_state": row["workflow_state"],
            "data": self._masked(d.secret_fields, row["data"]),  # un secret ne sort pas plus de la corbeille que du document
        }

    async def trash(self, ctx: RequestContext, doctype: str, *, offset: Any = 0, limit: Any = 20) -> dict[str, Any]:
        """Les documents de ce type à la corbeille que l'appelant pouvait LIRE (son périmètre, jugé sur le document tel qu'il était)."""
        self._enter(ctx, "doc.trash.list", doctype)
        compiled = self._trash_type(doctype)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValidationFailed("offset : un entier positif", code="invalid_page")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_TRASH_PAGE:
            raise ValidationFailed(f"limit : de 1 à {MAX_TRASH_PAGE}", code="invalid_page")
        read = replace(self._scope(ctx, compiled, "read"), share=False)  # les partages sont partis avec le document
        async with self._query(ctx) as q:
            rows, total = await q.trash_page(doctype, scope=read, offset=offset, limit=limit)
        access = self._access(ctx, compiled)  # la corbeille montre le document tel qu'il était : sans ce qu'il n'aurait pas lu
        items = [self._trash_item(compiled, r) for r in rows]
        return {"items": [{**i, "data": access.readable(i["data"])} for i in items], "total": total, "offset": offset, "limit": limit}

    async def _trashed(self, ctx: RequestContext, q: Query, compiled: CompiledDocType, trash_id: Any, *, lock: bool = False) -> dict[str, Any]:
        if not isinstance(trash_id, str) or not trash_id:
            raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        read = replace(self._scope(ctx, compiled, "read"), share=False)
        row = await q.trash_get(compiled.definition.name, trash_id, scope=read, lock=lock)
        if row is None:  # absent, ou hors de ce que l'appelant pouvait lire : la même réponse
            raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        return row

    async def restore(self, ctx: RequestContext, doctype: str, trash_id: Any) -> dict[str, Any]:
        """Remet un document de la corbeille à sa place, sous son NOM, à son PROPRIÉTAIRE, dans son état de workflow.

        C'est une CRÉATION ordinaire (`_create`) : la définition d'aujourd'hui, les liens (une cible supprimée depuis le refuse), les
        valeurs uniques (reprises depuis : refusé), les hooks du type. Il faut pouvoir créer ce document-là (périmètre de création,
        jugé sur son propriétaire) et avoir pu le lire. Seule la plus récente suppression d'un nom se restaure (`trash_superseded`).
        """
        self._enter(ctx, "doc.trash.restore", doctype, trash_id if isinstance(trash_id, str) else None)
        compiled = self._trash_type(doctype)
        create = self._scope(ctx, compiled, "create")
        self._require_hooks(compiled)
        async with self._query(ctx) as q:
            row = await self._trashed(ctx, q, compiled, trash_id)
            if await q.trash_newer(doctype, row["name"], row["deleted_at"]):
                raise DoctypeError(
                    "trash_superseded",
                    f"{doctype} {row['name']!r} : un document plus récent de ce nom a été supprimé après celui-ci ; restaurez ou purgez d'abord celui-là",
                    status=409,
                )
        facts = await self._facts(ctx, create, row["name"])
        self._check_written(create, row["owner"], row["data"], facts, row["name"])
        secrets_ = {f: v for f, v in row["data"].items() if f in compiled.definition.secret_fields or _sealed(v)}
        data = {k: v for k, v in row["data"].items() if k not in secrets_}
        return await self._create(ctx, compiled, create, data, name=row["name"], restoring={**row, "secrets": secrets_})

    async def purge_trashed(self, ctx: RequestContext, doctype: str, trash_id: Any) -> None:
        """Supprime DÉFINITIVEMENT un document de la corbeille (et les fichiers de ses champs) : le droit de le supprimer, comme avant."""
        self._enter(ctx, "doc.trash.purge", doctype, trash_id if isinstance(trash_id, str) else None)
        compiled = self._trash_type(doctype)
        delete_scope = replace(self._scope(ctx, compiled, "delete"), share=False)
        async with self._query(ctx) as q:
            row = await self._trashed(ctx, q, compiled, trash_id, lock=True)
            facts = await q.permission_facts(delete_scope, row["name"]) if delete_scope.restrict else None
            self._check_written(delete_scope, row["owner"], row["data"], facts, row["name"])
            if not await q.trash_remove(doctype, row["id"]):
                raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        await self._release_trash_files(ctx, compiled.definition.name, row["files"])

    async def purge_trash(self, tenant: str, before: datetime, doctype: str | None = None) -> int:
        """Vide la corbeille du tenant de ce qui y est depuis avant `before` (action opérateur `ops.trash.purge`). Rend le nombre purgé."""
        ctx = RequestContext.system(tenant, "trash purge")
        if doctype is not None:
            self._trash_type(doctype)
        async with self._query(ctx) as q:
            gone = await q.purge_trash_before(before, doctype=doctype)
        for item in gone:
            await self._release_trash_files(ctx, item["doctype"], item["files"])
        return len(gone)

    async def _release_trash_files(self, ctx: RequestContext, doctype: str, files: Sequence[str]) -> None:
        """Les fichiers des champs d'un document purgé. `FileService.release` relit le champ de chaque fichier et ne supprime que ce que
        plus aucun document ne cite. Au mieux : un fichier orphelin vaut mieux qu'une purge qui échoue après coup."""
        if not files or self.files is None:
            return
        try:
            await self.files.release(ctx, {fid: (doctype, "") for fid in files})
        except Exception as e:  # noqa: BLE001
            self._log.error("trash file release failed", doctype=doctype, error=repr(e))

    async def bulk(self, ctx: RequestContext, doctype: str, action: Any, names: Any, *, data: Any = None) -> dict[str, Any]:
        """Une même action sur plusieurs documents (la liste, « Actions ») : `update` (poser les valeurs de `data` sur chacun), `delete`, `submit`, `cancel`.

        Chaque document est traité SEUL, par la même porte que d'habitude (droits, validation, hooks, liens, version) : un refus sur l'un
        (introuvable, hook, version périmée…) ne retient pas les autres, il est rendu avec son code. La réponse dit pour chacun s'il est passé.
        Le droit d'effectuer l'action est exigé UNE fois d'abord (un lecteur seul n'obtient pas cent refus). 100 documents au plus.
        """
        self._enter(ctx, f"doc.bulk.{action}", doctype)
        compiled = self._doctype(doctype)
        if action not in BULK_ACTIONS:
            raise ValidationFailed(f"action en lot inconnue : {action!r} (permises : {', '.join(BULK_ACTIONS)})", code="bulk_action")
        if not isinstance(names, list) or not names or len(names) > MAX_BULK or not all(isinstance(n, str) and n for n in names):
            raise ValidationFailed(f"names : une liste de 1 à {MAX_BULK} noms", code="bulk_names")
        if action in ("submit", "cancel"):
            self._submittable(doctype)
        self._scope(ctx, compiled, {"update": "write"}.get(action, action))  # type: ignore[arg-type]
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : pas d'action en lot", code="single_document")
        patch: dict[str, Any] = {}
        if action == "update":
            patch = self._bulk_patch(compiled, data, await self._form_rules(ctx, compiled))
            if reserved := sorted(self._access(ctx, compiled).locked & set(patch)):
                raise FieldNotWritable(reserved)  # une fois, d'emblée : pas cent refus identiques, un par document
        results = []
        for name in dict.fromkeys(names):
            try:
                current = await self.get(ctx, doctype, name)
                if action == "update":
                    await self.update(ctx, doctype, name, {**current["data"], **patch}, current["version"])
                elif action == "delete":
                    await self.delete(ctx, doctype, name)
                elif action == "submit":
                    await self.submit(ctx, doctype, name, current["version"])
                else:
                    await self.cancel(ctx, doctype, name, current["version"])
                results.append({"name": name, "ok": True})
            except DoctypeError as e:
                results.append({"name": name, "ok": False, "code": e.code, "message": e.message, **({"details": e.details} if e.details else {})})
            except Exception as e:  # noqa: BLE001 - un document qui échoue pour une raison interne ne fait pas perdre le compte rendu des autres
                self._log.error("bulk operation failed", op=action, doctype=doctype, name=name, error=repr(e))
                results.append({"name": name, "ok": False, "code": "internal_error", "message": "Erreur interne"})
        done = sum(1 for r in results if r["ok"])
        return {"results": results, "done": done, "failed": len(results) - done}

    @staticmethod
    def _bulk_patch(compiled: CompiledDocType, data: Any, rules: FormRules = NO_RULES) -> dict[str, Any]:
        """Les valeurs à poser : des champs SIMPLES et connus (ni tableau, ni secret, ni fichier, ni champ copié d'un autre document), modifiables
        (ni en lecture seule dans le YAML, ni par l'habillage de l'organisation : `rules`)."""
        if not isinstance(data, dict) or not data:
            raise ValidationFailed("data : les champs à modifier, au moins un", code="bulk_data")
        by_name = compiled.definition.field_map
        errors = []
        for key in data:
            f = by_name.get(key)
            if f is None:
                errors.append({"field": key, "msg": "Champ inconnu", "type": "extra_forbidden"})
            elif f.fieldtype == "Table" or f.fieldtype == "Password" or f.fieldtype in FILE_TYPES or f.fetch_from or f.read_only or f.hidden or key in rules.read_only:
                errors.append({"field": key, "msg": "Ce champ ne se modifie pas en lot", "type": "bulk_field"})
        if errors:
            raise ValidationFailed(details=errors)
        return dict(data)

    async def rename(self, ctx: RequestContext, doctype: str, name: str, new_name: Any) -> dict[str, Any]:
        """Change le NOM d'un brouillon (`allow_rename: true`) : tous les documents qui le citent par un Link suivent, dans la même transaction.

        Il faut pouvoir écrire le document (pas de droit distinct). Le renommage est tout ou rien : un nom déjà pris (409), un document qui cite l'ancien
        nom et que le nouveau rendrait invalide, une panne au milieu, et rien n'a bougé. Les commentaires, assignations, pièces jointes, valeurs uniques et
        l'historique du document le suivent ; une entrée `rename` y garde l'ancien nom. Les documents qui le citent sont réécrits sans contrôle de leurs
        droits (c'est la conséquence du renommage, pas une modification de l'utilisateur), mais chacun a son entrée d'historique à son nom.
        """
        self._enter(ctx, "doc.rename", doctype, name)
        compiled = self._doctype(doctype)
        d = compiled.definition
        if not d.allow_rename:
            raise ValidationFailed(f"{doctype} ne se renomme pas (`allow_rename` n'est pas activé)", code="rename_not_allowed")
        new = valid_name(new_name, "new_name")
        current, write = await self._load_for_change(ctx, compiled, name, "write")
        if not write.granted:
            # Un partage en écriture laisse modifier CE document, pas le renommer : le renommage réécrit tous ceux qui le citent.
            raise PermissionDenied()
        if new == name:
            raise ValidationFailed("Le nouveau nom est le nom actuel", code="rename_same")
        if current.docstatus != DRAFT:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il ne se renomme plus")
        referrers = self._registry.referrers(doctype)
        relinked: list[DocEvent] = []
        async with self._query(ctx) as q:
            await q.lock_for_delete(doctype, name)  # comme une suppression : une écriture qui crée un lien vers lui attend, ou a fini avant que nous cherchions
            try:
                renamed = await q.rename(doctype, name, new, scope=write)
            except AlreadyExists:
                raise DoctypeError("already_exists", f"{doctype} {new!r} existe déjà", status=409) from None
            for ref_doc in await q.referrers_of(doctype, name, [r.key() for r in referrers]):
                ref_compiled = self._registry.get(ref_doc.doctype)
                data = _relabel(ref_compiled, [r for r in referrers if r.doctype == ref_doc.doctype], ref_doc.data, doctype, name, new)
                if data != ref_doc.data:
                    updated = await q.relink(ref_doc.doctype, ref_doc.name, data)
                    await self._record(q, ctx, ref_compiled, updated, "update", ref_doc.data, updated.data)
                    relinked.append(self._doc_event(ctx, ref_compiled, updated, "update", ref_doc.data))
            doc = await q.get(doctype, new, scope=Scope.everything("read"))  # relu : il a pu se citer lui-même
            assert doc is not None  # renommé dans cette transaction
            await self._record(q, ctx, compiled, doc, "rename", {"name": name}, {"name": new})
        await self._emit(
            f"doctype.{doctype}.after_rename",
            {"doctype": doctype, "old_name": name, "name": new, "tenant_id": ctx.tenant_id, "user": ctx.user_id},
        )
        self._dispatch(relinked)  # les documents qui le citaient ont changé de valeur (le renommé lui-même : un changement de nom, pas une modification)
        await self.realtime.doc_changed(ctx.tenant_id, {e.doctype for e in relinked})
        return self._present(doc, ctx)

    # ── Soumission (documents soumettables) ───────────────────
    async def submit(self, ctx: RequestContext, doctype: str, name: str, version: Any) -> dict[str, Any]:
        """Brouillon -> soumis. Le document est figé ; ses hooks `on_submit` (le stock, la comptabilité…) tournent dans la même transaction."""
        return await self._transition(ctx, doctype, name, version, "submit")

    async def cancel(self, ctx: RequestContext, doctype: str, name: str, version: Any) -> dict[str, Any]:
        """Soumis -> annulé. On n'efface rien : ses hooks `on_cancel` écrivent l'inverse de ce que `on_submit` a écrit."""
        return await self._transition(ctx, doctype, name, version, "cancel")

    async def amend(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Copie en brouillon d'un document ANNULÉ (`amended_from` le désigne), pour le corriger et le soumettre à nouveau.

        Un document annulé ne s'amende qu'une fois : le nom de l'amendement se déduit de celui du document (`FA-1` -> `FA-1-1`),
        un second amendement du même document trouverait ce nom pris. Il faut le droit de créer (c'est une création) et de lire.
        """
        self._enter(ctx, "doc.amend", doctype, name)
        compiled = self._submittable(doctype)
        create, read = self._scope(ctx, compiled, "create"), self._scope(ctx, compiled, "read")
        async with self._query(ctx) as q:
            source = await q.get(doctype, name, scope=read)
        if source is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        if source.docstatus != CANCELLED:
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[source.docstatus]} : seul un document annulé s'amende")
        self._require_hooks(compiled)
        new_name = _amended_name(source)
        if len(new_name) > MAX_NAME:
            raise ValidationFailed(f"le nom de l'amendement dépasse {MAX_NAME} caractères", code="name_too_long")
        skipped = set(compiled.definition.secret_fields) | {f.fieldname for f in compiled.definition.fields if f.no_copy}
        carried = {k: v for k, v in source.data.items() if k not in skipped}  # un secret ne se recopie jamais (on le saisit à nouveau), ni un champ `no_copy`
        # Ses liens recopiés ne se jugent pas sur l'ÉTAT de leur cible (annulée depuis, peut-être : c'est souvent la raison de l'amendement) ;
        # la soumission de l'amendement, elle, les rejugera.
        return await self._create(ctx, compiled, create, carried, name=new_name, amended_from=source.name, copied=carried)

    @staticmethod
    def _transition_open(compiled: CompiledDocType, action: str, data: Mapping[str, Any], org: WorkflowRules = NO_WORKFLOW_RULES) -> bool:
        """Cette transition est-elle ouverte sur le document STOCKÉ ? La condition du YAML ET ce que l'organisation resserre (§3.6) :
        une transition fermée par l'organisation ne passe jamais, et sa condition s'ajoute à celle du YAML (jamais à la place)."""
        tree = compiled.transition_conditions.get(action)
        if tree is not None and not evaluate(tree, data):
            return False
        return org.allows(action, data)

    async def _workflow(self, q: Query, doctype: str, compiled: CompiledDocType) -> tuple[Any, WorkflowRules]:
        """L'automate de ce type tel que CETTE organisation le vit (ses ajouts compris) et ce qu'elle resserre : lu à chaque porte."""
        if compiled.definition.workflow is None:
            return None, NO_WORKFLOW_RULES
        found = await q.get_override(KIND_WORKFLOW, doctype)
        return effective_workflow(compiled, (found or {}).get("config"))

    def _mappings_from(self, source: str) -> list[tuple[Any, Any]]:
        """`(type cible compilé, déclaration)` pour tout type qui dit se créer depuis `source`.

        La déclaration vit sur la CIBLE (process/mapper.md §1) : on parcourt donc le registre. Il n'y a pas d'index, mais
        l'appel est rare (ouverture d'une fiche) et le registre tient en mémoire.
        """
        out = []
        for name in self._registry.names():
            compiled = self._registry.get(name)
            for m in compiled.definition.created_from or []:
                if m.source == source:
                    out.append((compiled, m))
        return out

    @staticmethod
    def _status_allows(m: Any, docstatus: int) -> bool:
        return m.source_status == "any" or docstatus == (SUBMITTED if m.source_status == "submitted" else DRAFT)

    async def _mapping_done(self, q: Any, target: Any, m: Any, source_name: str) -> dict[str, dict[int, Decimal]]:
        """Ce qui a déjà été fait pour chaque ligne de la source, par table de la cible.

        La lecture ignore DÉLIBÉRÉMENT le périmètre de l'appelant (`Query.cited_rows`) : un document cible qu'il ne peut
        pas voir a tout de même consommé la quantité, et l'ignorer ferait préremplir — donc livrer — deux fois. Rien de ce
        qui est lu ne ressort : il n'obtient qu'une quantité.
        """
        done: dict[str, dict[int, Decimal]] = {}
        for table, lines in m.lines.items():
            if lines.quantity is None or lines.document is None:
                continue
            rows = await q.cited_rows(target.definition.name, table, lines.document, source_name, limit=MAX_MAPPING_SOURCES)
            if len(rows) > MAX_MAPPING_SOURCES:
                raise ValidationFailed(
                    f"plus de {MAX_MAPPING_SOURCES} {target.definition.name} citent déjà {source_name!r} : le reste à faire n'est plus calculable",
                    code="mapping_too_many_sources",
                )
            done[table] = already_done(rows, lines, source_name)
        return done

    def _mapping_children(self, target: Any, source: Any, m: Any) -> dict[str, tuple[Any, Any]]:
        """Par champ Table de la cible : (DocType de ses lignes, DocType des lignes de la source). Validé au chargement."""
        out = {}
        for table, lines in m.lines.items():
            tf, sf = target.definition.field_map.get(table), source.definition.field_map.get(lines.from_)
            if tf is None or sf is None:
                continue
            out[table] = (self._registry.get(str(tf.options)).definition, self._registry.get(str(sf.options)).definition)
        return out

    async def available_mappings(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Ce que CET appelant peut créer depuis CE document, maintenant (le menu « Créer > » de la fiche).

        Comme `/transitions`, le Desk ne peut pas en juger seul : le jeton ne porte pas les grants, l'état de la source
        compte, et une source entièrement servie n'offre plus rien. Une cible soldée est donc ABSENTE de la réponse —
        c'est ce qui évite le double transfert, que la seule recopie ne peut pas empêcher.
        """
        self._enter(ctx, "doc.mappings", doctype, name)
        source = self._doctype(doctype)
        candidates = self._mappings_from(doctype)
        if not candidates:
            return {"mappings": []}
        async with self._query(ctx) as q:
            doc = await q.get(doctype, name, scope=self._scope(ctx, source, "read", single=True))
            if doc is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            out = []
            for target, m in candidates:
                # `scope_for` et non `self._scope` : ici un droit absent ÉCARTE l'entrée, il ne refuse pas la requête.
                if not self._status_allows(m, doc.docstatus) or not scope_for(target.definition, ctx, "create").granted:
                    continue
                entry = {"doctype": target.definition.name, "label": m.label or target.definition.label or target.definition.name}
                if any(lines.quantity is not None for lines in m.lines.values()):
                    values = map_document(
                        target.definition, source.definition, m, self._access(ctx, source).readable(doc.data), source_name=name,
                        children=self._mapping_children(target, source, m),
                        done=await self._mapping_done(q, target, m, name),
                    )
                    if nothing_left(values, m):
                        continue  # tout est servi : le bouton n'a plus lieu d'être
                out.append(entry)
        return {"mappings": out}

    async def mapped_values(self, ctx: RequestContext, target_doctype: str, source_doctype: str, name: str) -> dict[str, Any]:
        """Les valeurs d'un brouillon prérempli depuis `source_doctype`/`name`. N'ÉCRIT RIEN.

        L'utilisateur doit pouvoir ajuster les quantités avant d'enregistrer, et la validation ordinaire s'applique
        ensuite : pas de chemin d'écriture parallèle (la leçon de `csv_import.py`). Il faut lire la source avec son
        propre périmètre et pouvoir créer la cible.
        """
        self._enter(ctx, "doc.map", target_doctype, name)
        target, source = self._doctype(target_doctype), self._doctype(source_doctype)
        m = next((d for d in target.definition.created_from or [] if d.source == source_doctype), None)
        if m is None:
            raise NotFound("mapping_not_found", f"{target_doctype} ne se crée pas depuis {source_doctype!r}")
        self._scope(ctx, target, "create")  # lève 403 si l'appelant ne peut pas créer la cible
        async with self._query(ctx) as q:
            doc = await q.get(source_doctype, name, scope=self._scope(ctx, source, "read", single=True))
            if doc is None:
                raise NotFound("document_not_found", f"{source_doctype} {name!r} introuvable")
            if not self._status_allows(m, doc.docstatus):
                raise InvalidDocStatus(
                    f"{source_doctype} {name!r} est {STATUS_WORDS[doc.docstatus]} : il faut qu'il soit "
                    f"{'soumis' if m.source_status == 'submitted' else 'brouillon'} pour en créer un {target_doctype}"
                )
            # Recopier, c'est MONTRER : un champ de la source que l'appelant ne lit pas ne passe pas dans le brouillon qu'on lui rend.
            values = map_document(
                target.definition, source.definition, m, self._access(ctx, source).readable(doc.data), source_name=name,
                children=self._mapping_children(target, source, m),
                done=await self._mapping_done(q, target, m, name),
            )
        return {"doctype": target_doctype, "from": {"doctype": source_doctype, "name": name}, "values": values}

    async def available_transitions(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Les transitions que CET appelant peut faire sur CE document, maintenant (pour les boutons de la fiche).

        Le Desk ne peut pas en décider seul : le jeton d'xauth ne porte pas les grants, et `not_owner` dépend du document. Le
        serveur répond donc avec l'état courant et la liste des actions ouvertes — il revérifie tout à l'écriture de toute façon.
        """
        self._enter(ctx, "doc.transitions", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.workflow is None:
            return {"state": None, "transitions": []}
        async with self._query(ctx) as q:
            doc = await q.get(doctype, name, scope=self._scope(ctx, compiled, "read"))
            wf, org = await self._workflow(q, doctype, compiled)
        if doc is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        state = doc.workflow_state or wf.initial
        out = []
        for t in wf.transitions:
            if t.from_ != state:
                continue
            grant = compiled.definition.transition_grant(t)
            if grant is None or grant not in ctx.permissions:
                continue
            if (t.not_owner or t.action in org.not_owner) and doc.owner == ctx.owner_id:
                continue
            if not self._transition_open(compiled, t.action, doc.data, org):
                continue
            out.append({"action": t.action, "to": t.to, "docstatus": wf.docstatus_of(t.to),
                        **({"description": t.description} if t.description else {})})
        return {"state": state, "docstatus": doc.docstatus, "version": doc.version, "transitions": out}

    async def workflow_transition(self, ctx: RequestContext, doctype: str, name: str, action: Any, version: Any) -> dict[str, Any]:
        """Fait passer un document d'un état de workflow à l'autre (process/programme.md §3.2).

        Ce qui est vérifié, dans cet ordre : le document est LISIBLE (hors périmètre = introuvable, comme partout), la
        transition existe et part de l'état où le document se trouve, l'appelant détient le GRANT de cette transition (jamais un
        rôle), et `not_owner` écarte celui qui a créé le document — on n'approuve pas sa propre demande.

        Puis UNE écriture conditionnelle sur (version, état) : c'est elle qui rend la transition unique sous concurrence. Si
        l'état d'arrivée change le `docstatus`, le document est soumis ou annulé PAR LA MÊME écriture — un seul automate — et
        les hooks `on_submit` / `before_cancel` / `on_cancel` tournent dans la transaction, exactement comme pour `/submit`.
        """
        self._enter(ctx, "doc.transition", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.workflow is None:
            raise ValidationFailed(f"{doctype} n'a pas de workflow", code="no_workflow")
        if not isinstance(action, str) or not action.strip():
            raise ValidationFailed("`action` est obligatoire", code="missing_field")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire", code="version_required")

        read = self._scope(ctx, compiled, "read")
        async with self._query(ctx) as q:
            current = await q.get(doctype, name, scope=read)
            # L'automate de l'ORGANISATION : une transition qu'elle a ajoutée n'existe que pour elle (§3.6).
            wf, org = await self._workflow(q, doctype, compiled)
        transition = wf.transition(action.strip())
        if transition is None:
            raise ValidationFailed(f"{action!r} n'est pas une transition de {doctype}", code="unknown_transition")
        if current is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        state = current.workflow_state or wf.initial
        if state != transition.from_:
            raise InvalidDocStatus(f"{doctype} {name!r} est dans l'état {state!r}, pas {transition.from_!r}")
        grant = compiled.definition.transition_grant(transition)
        if grant is None or grant not in ctx.permissions:
            raise PermissionDenied()
        if (transition.not_owner or transition.action in org.not_owner) and current.owner == ctx.owner_id:
            # Séparation des pouvoirs. Le dire n'apprend rien de secret (l'appelant détient le grant, il voit le document) et
            # évite de laisser croire à un droit manquant : c'est la règle du workflow, pas une permission à demander.
            raise DoctypeError("not_owner", "Vous ne pouvez pas faire cette transition sur un document dont vous êtes l'auteur", status=403)
        if transition.action in org.closed:
            # Fermée par l'organisation (§3.6) : ce n'est pas un droit qui manque, c'est une transition qui n'existe pas ici.
            raise ValidationFailed(
                f"{transition.action!r} n'est pas une transition de {doctype} dans cette organisation", code="transition_closed",
            )
        # La condition se juge sur le document LU ; l'écriture conditionnelle plus bas porte sur (version, état), donc une donnée
        # modifiée entre-temps rend un conflit de version — jamais une transition passée sur un contenu qu'on n'a pas évalué.
        if not self._transition_open(compiled, transition.action, current.data, org):
            raise ValidationFailed(
                f"{doctype} {name!r} ne remplit pas la condition de {transition.action!r}", code="transition_condition",
            )
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")

        before, after = wf.docstatus_of(state), wf.docstatus_of(transition.to)
        self._require_hooks(compiled)
        if after == SUBMITTED and before != SUBMITTED:
            try:  # figer, c'est écrire : la définition a pu changer depuis la saisie
                compiled.validate_data(current.data, rules=await self._form_rules(ctx, compiled))
            except ValidationFailed as e:
                raise ValidationFailed("Ce document ne respecte plus la définition : corrigez-le avant cette transition", details=e.details) from None

        async with self._query(ctx) as q:
            if after == CANCELLED and before == SUBMITTED and self._registry.referrers(doctype):
                await q.lock_for_delete(doctype, name)  # avant l'état, pour la raison dite dans `_transition`
            doc = await q.workflow_transition(
                doctype, name,
                source_state=current.workflow_state, target_state=transition.to,
                target_status=after, expected_version=version, scope=read,
            )
            # L'historique parle le vocabulaire fermé des versions : une transition qui soumet ou annule s'y inscrit comme
            # telle (ces entrées-là ne se purgent jamais), les autres sont des modifications de l'état.
            if after == CANCELLED and before == SUBMITTED:
                await self._check_not_cited(q, compiled, name, doc.data)  # la même règle qu'à `/cancel` : un circuit ne la contourne pas
            recorded = "submit" if after == SUBMITTED and before != SUBMITTED else "cancel" if after == CANCELLED and before != CANCELLED else "update"
            await self._record(q, ctx, compiled, doc, recorded, {"workflow_state": state}, {"workflow_state": transition.to})
            written = _TxWrites()
            if after == CANCELLED and before != CANCELLED:
                await q.drop_unique(doctype, name)
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "before_cancel"))
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "on_cancel"))
            elif after == SUBMITTED and before != SUBMITTED:
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "on_submit"))
        await self._emit(
            f"doctype.{doctype}.after_transition",
            {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "version": doc.version, "user": ctx.user_id,
             "action": transition.action, "from": state, "to": transition.to, "docstatus": doc.docstatus},
        )
        self._rules(ctx, compiled, doc, recorded, None)
        await self._settle(ctx, written)
        # Une transition qui SOUMET ou ANNULE porte les mêmes hooks d'après-commit qu'un `/submit` direct : un circuit
        # d'approbation ne doit pas faire disparaître l'envoi du courriel (`recorded` vaut déjà « submit » ou « cancel »).
        if recorded in ("submit", "cancel"):
            await self._after_transition(ctx, compiled, doc, recorded)
        # L'automatisation qui suit : celle de la transition (YAML, ou ajoutée par l'organisation), sinon celle que l'organisation a
        # posée sur une transition de l'application (§3.6).
        flow = transition.flow or org.flows.get(transition.action)
        if flow:  # après le commit, en tâche de fond, au nom de l'acteur (flows.py) ; son sort ne change rien ici
            self.flows.start(ctx, flow, {
                "doctype": doctype, "name": doc.name, "version": doc.version, "docstatus": doc.docstatus,
                "action": transition.action, "from": state, "to": transition.to, "user": ctx.user_id,
            })
        return self._present(doc, ctx)

    async def _transition(self, ctx: RequestContext, doctype: str, name: str, version: Any, action: str) -> dict[str, Any]:
        self._enter(ctx, f"doc.{action}", doctype, name)
        compiled = self._submittable(doctype)
        if (wf := compiled.definition.workflow) is not None:
            # Un seul automate : sur un type à workflow, c'est une TRANSITION qui soumet ou annule. Laisser `/submit` passer
            # ici reviendrait à contourner l'étape d'approbation — et à poser un `docstatus` qu'aucun état ne porte.
            wanted = [t.action for t in wf.transitions if wf.docstatus_of(t.to) == (SUBMITTED if action == "submit" else CANCELLED)]
            raise DoctypeError(
                "workflow_transition_required",
                f"{doctype} suit un workflow : employez une transition" + (f" ({', '.join(wanted)})" if wanted else ""),
                status=409,
            )
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire", code="version_required")
        current, scope = await self._load_for_change(ctx, compiled, name, action)  # type: ignore[arg-type]
        source, target, hook = _TRANSITIONS[action]
        if current.docstatus != source:
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]}")
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")
        self._require_hooks(compiled)
        if action == "submit":
            try:  # la définition (ou l'habillage de l'organisation) a pu changer depuis la saisie du brouillon : on ne fige pas ce qu'elle n'accepterait plus
                compiled.validate_data(current.data, rules=await self._form_rules(ctx, compiled))
            except ValidationFailed as e:
                raise ValidationFailed("Ce brouillon ne respecte plus la définition : corrigez-le avant de le soumettre", details=e.details) from None
        async with self._query(ctx) as q:
            if action == "cancel" and self._registry.referrers(doctype):
                # Le verrou de la ligne AVANT l'état : sous PostgreSQL un verrou porte sur une VERSION de ligne ; posé après l'UPDATE,
                # il viserait la version neuve et ne rencontrerait pas le `FOR KEY SHARE` qu'un paiement soumis à l'instant tient sur
                # l'ancienne — mesuré, les deux passaient. Sous SQLite ce SELECT ne verrouille rien : l'UPDATE qui suit reste la première
                # écriture, celle qui prend la base avant que les hooks ne lisent.
                await q.lock_for_delete(doctype, name)
            # L'état D'ABORD : cet UPDATE conditionnel est ce qui rend la transition unique (idempotence), et sur SQLite
            # c'est l'écriture qui prend le verrou de la base avant que les hooks ne lisent quoi que ce soit.
            doc = await q.transition(doctype, name, source=source, target=target, expected_version=version, scope=scope)
            if action == "submit":
                # Figer, c'est écrire : un lien qui exige un état de sa cible (`target_status`) se rejuge ici, tous (lignes et DynamicLink
                # compris), avec le périmètre de celui qui soumet. La cible a pu être annulée depuis la saisie du brouillon.
                try:
                    await self._check_links(ctx, q, compiled, doc.data, None, constrained_only=True)
                except ValidationFailed as e:
                    raise ValidationFailed("Ce brouillon cite un document dans un état que son lien refuse : corrigez-le avant de le soumettre", details=e.details) from None
            if action == "cancel":
                await self._check_not_cited(q, compiled, name, doc.data)
            await self._record(q, ctx, compiled, doc, action, {"docstatus": source}, {"docstatus": target})
            written = _TxWrites()
            if action == "cancel":
                await q.drop_unique(doctype, name)  # un document annulé ne retient plus ses valeurs : son amendement peut les reprendre
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "before_cancel"))
            written.extend(await self._tx_hooks(ctx, compiled, q, doc, hook))
        await self._emit(
            f"doctype.{doctype}.after_{action}",
            {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "version": doc.version, "user": ctx.user_id, "docstatus": doc.docstatus},
        )
        self._rules(ctx, compiled, doc, action, None)
        await self._settle(ctx, written)
        await self._after_transition(ctx, compiled, doc, action)
        return self._present(doc, ctx)

    async def _after_transition(self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, action: str) -> None:
        """`after_submit` / `after_cancel`, APRÈS le commit de la transition. Les erreurs sont journalisées, jamais levées (D2).

        C'est le seul endroit où un effet EXTÉRIEUR a sa place : envoyer un courriel, appeler une API, publier un webhook. Dans
        `on_submit`, le même effet ne pourrait plus être défait si une écriture suivante échouait — le courriel serait parti et le
        document resterait brouillon (traoreera/doctype#59). Ici, l'état est déjà durable : un échec n'enlève rien, il se voit au
        journal, et le hook est responsable de sa propre reprise.

        Pas de `tx` : la transaction est fermée. Pas de refus non plus — lever ici ne défairait rien et mentirait à l'appelant,
        dont le document EST soumis.
        """
        event = f"after_{action}"
        refs = compiled.definition.hooks.for_event(event)
        if not refs:
            return
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            async with self._query(ctx) as q:
                found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        async def record(**changes: Any) -> dict[str, Any]:
            """Ce que le hook a FAIT, posé sur son propre document : l'état d'un envoi, sa date, sa raison d'échec.

            Un effet extérieur doit pouvoir dire s'il a réussi, sinon rien ne distingue « envoyé » de « jamais tenté ». Après le
            commit il n'y a plus de transaction, et `doctype_writer` écrit avec les droits d'un CLIENT : un champ `read_only`
            comme `status` lui est refusé. Cette porte-là écrit comme un hook, dans sa propre petite transaction, et reste
            bornée aux champs `allow_on_submit` du document — tout le reste est figé par la soumission, ici comme ailleurs.
            """
            async with self._query(ctx) as q:
                tx = _Transaction(self, ctx, q, event)
                fresh = await tx.get(doctype, doc.name, lock=True)
                if fresh is None:  # supprimé entre le commit et ici
                    raise NotFound("document_not_found", f"{doctype} {doc.name!r} introuvable")
                return await tx.update(doctype, doc.name, {**fresh["data"], **changes}, fresh["version"])

        view = MappingProxyType(self._mask_data(compiled, doc.data) or {})
        for ref in refs:
            fn = self._hooks.get(ref)
            if fn is None:
                self._log.error(f"{event} hook unavailable", hook=ref, doctype=doctype)
                continue
            try:
                hook_event = HookEvent(event, ctx, doctype, doc.name, view, None, get, None, None, record)
                await asyncio.wait_for(fn(hook_event), timeout=self._hook_settings.timeout_seconds)
            except Exception as e:  # noqa: BLE001 - y compris TimeoutError
                self._log.error(f"{event} hook failed", hook=ref, doctype=doctype, name=doc.name, error=repr(e))

    async def _tx_hooks(
        self, ctx: RequestContext, compiled: CompiledDocType, q: Query, doc: StoredDoc, event: str, *,
        old: Mapping[str, Any] | None = None, depth: int = 0,
    ) -> _TxWrites:
        """`on_submit`, `on_cancel`, `before_cancel`, `on_update_after_submit`, `on_trash` : dans la transaction, avec le droit d'écrire d'autres documents. Un refus défait tout.

        Rend ce que les hooks ont écrit : l'appelant le donne aux règles de notification APRÈS le commit (`_dispatch`), jamais si la transaction échoue."""
        refs = compiled.definition.hooks.for_event(event)
        if not refs:
            return _TxWrites()
        if depth > MAX_TX_DEPTH:
            # Un hook écrit un document dont le hook en écrit un autre… : au-delà, c'est une boucle (A met à jour B qui met à jour A).
            self._log.error("hook recursion", doctype=compiled.definition.name, hook_event=event, depth=depth)
            raise DoctypeError("hook_recursion", f"des hooks s'appellent en chaîne au-delà de {MAX_TX_DEPTH} niveaux", status=500)
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        tx = _Transaction(self, ctx, q, event, depth=depth)
        view = MappingProxyType(self._mask_data(compiled, doc.data) or {})
        old_view = MappingProxyType(self._mask_data(compiled, old) or {}) if old is not None else None
        for ref in refs:
            fn = self._hooks.get(ref)
            if fn is None:  # désenregistré entre le contrôle initial et maintenant
                raise DoctypeError("hook_unavailable", "des hooks de ce DocType sont indisponibles", status=503)
            await self._call_trusted(ref, fn(HookEvent(event, ctx, doctype, doc.name, view, old_view, get, tx)))  # type: ignore[arg-type]
        return tx.writes

    async def _settle(self, ctx: RequestContext, writes: _TxWrites) -> None:
        """Après le commit, ce que les hooks ont écrit dans la transaction : les règles de notification le voient, et les hooks `after_insert` /
        `after_save` des documents écrits s'exécutent (journalisés en cas d'échec, comme ceux d'une écriture ordinaire). Jamais si la transaction échoue."""
        self._dispatch(writes.events)
        if writes.jobs and self.jobs is not None:
            self.jobs.wake()  # les tâches déposées dans la transaction sont maintenant visibles de l'exécuteur
        await self.realtime.doc_changed(ctx.tenant_id, {e.doctype for e in writes.events})  # ce que les hooks ont écrit change aussi à l'écran
        for compiled, doc, old in writes.saved:
            await self._after_hooks(ctx, compiled, doc, old)

    # ── Interne ───────────────────────────────────────────────
    def _with_today(self, compiled: CompiledDocType, data: Any) -> Any:
        """Pose la date du jour dans les champs Date dont le défaut est `today` ET que le payload n'a pas renseignés.

        Côté serveur (et non dans le modèle) : la date dépend du jour de la création et du fuseau de l'organisation, pas de la définition.
        Un payload qui n'est pas un objet est laissé tel quel : la validation le refusera avec son message.
        """
        if not isinstance(data, dict):
            return data
        # Un champ OBLIGATOIRE qui a un défaut le reçoit ici, à la création, quand le payload ne dit rien (traoreera/doctype#69) : le
        # modèle ne le pose pas lui-même, pour qu'une mise à jour qui l'oublie soit refusée au lieu de le remettre à son défaut.
        fixed = {k: v for k, v in required_defaults(compiled.definition).items() if k not in data}
        dates = [f.fieldname for f in compiled.definition.fields if f.fieldtype == "Date" and f.default == TODAY]
        instants = [f.fieldname for f in compiled.definition.fields if f.fieldtype == "Datetime" and f.default == fieldtypes.NOW]
        if not (dates or instants):
            return {**fixed, **data} if fixed else data
        today = self._clock().astimezone(self._timezone).date().isoformat()
        now = fieldtypes.format_instant(self._clock())  # un Datetime est TOUJOURS en UTC
        return {**fixed, **{k: today for k in dates if k not in data}, **{k: now for k in instants if k not in data}, **data}

    def _with_defaults(self, compiled: CompiledDocType, data: Any, rules: FormRules, *, prefill: bool = False) -> Any:
        """Pose les défauts de l'habillage de l'organisation (`rules.defaults`) dans les champs que le payload ne renseigne pas : à la CRÉATION
        seulement, AVANT ceux du YAML (que le modèle ou `_with_today` posent ensuite, sur ce qui reste absent). `today` / `now` se résolvent ici,
        dans le fuseau de l'organisation pour une date, comme ceux du YAML.

        Jamais sur un champ obligatoire du YAML : celui de l'organisation le rendrait facultatif pour elle, ce qu'un habillage ne peut pas
        faire (il ne fait que resserrer). Il n'y est qu'un PRÉ-REMPLISSAGE du Desk (`/meta`), et du document unique pas encore enregistré
        (`prefill`), que le Desk renvoie tel quel. Le défaut du YAML, lui, est posé par le serveur à la création (`_with_today`)."""
        if not rules.defaults or not isinstance(data, dict):
            return data
        fields = compiled.definition.field_map
        out: dict[str, Any] = {}
        for name, value in rules.defaults.items():
            if name in data or name not in fields:
                continue
            if not prefill and fields[name].required and fields[name].depends_on is None:
                continue
            kind = fields[name].fieldtype
            if kind == "Date" and value == TODAY:
                value = self._clock().astimezone(self._timezone).date().isoformat()
            elif kind == "Datetime" and value == fieldtypes.NOW:
                value = fieldtypes.format_instant(self._clock())
            out[name] = value
        return {**out, **data}

    async def _tenant_view(self, ctx: RequestContext, compiled: CompiledDocType) -> tuple[CompiledDocType, FormRules]:
        """Le type tel que CETTE organisation le voit — ses champs ajoutés compris (§3.5) — et ce que son habillage resserre.

        Une seule lecture pour les deux : l'habillage porte les retouches d'écriture ET les champs ajoutés. Le type fusionné
        repasse par le schéma (`registry.with_custom_fields`), donc tout ce qui suit — validation stricte, conditions, historique,
        hooks — travaille sur une définition ordinaire et ignore qu'un champ vient d'une organisation.
        """
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, compiled.definition.name)
        config = (found or {}).get("config")
        merged = self._registry.with_custom_fields(compiled.definition.name, (config or {}).get("added") or [], (config or {}).get("options") or {})
        return merged, form_rules(merged, config)

    async def _form_rules(self, ctx: RequestContext, compiled: CompiledDocType) -> FormRules:
        """Ce que l'habillage de formulaire de l'ORGANISATION resserre à l'écriture (`overrides.form_rules`) : lu à chaque écriture d'un client,
        jamais gardé en mémoire (un autre processus peut l'avoir changé). Un DocType sans habillage n'a pas de règle."""
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, compiled.definition.name)
        return form_rules(compiled, (found or {}).get("config"))

    def _submittable(self, name: str) -> CompiledDocType:
        compiled = self._doctype(name)
        if not compiled.definition.submittable:
            raise ValidationFailed(f"{name} n'est pas un DocType soumettable", code="not_submittable")
        return compiled

    def _doctype(self, name: str) -> CompiledDocType:
        """Un DocType atteignable depuis l'API. Un DocType enfant (`istable`) n'existe que dans son parent : il répond
        exactement comme un DocType inconnu, sans révéler qu'il existe."""
        compiled = self._registry.get(name)
        if compiled.definition.istable:
            raise NotFound("doctype_not_found", f"DocType inconnu : {name!r}")
        return compiled

    def _enter(self, ctx: RequestContext, op: str, doctype: str | None = None, name: str | None = None) -> None:
        ctx.require_identity()
        if ctx.is_system:
            # D20 : un contexte système est explicite et journalisé.
            self._log.info(
                "system context operation",
                op=op,
                tenant=ctx.tenant_id,
                reason=ctx.reason,
                doctype=doctype,
                name=name,
            )

    # ── Propriétés de champ (palier 70 %, phase H2) ───────────────────────
    @staticmethod
    def _check_frozen(compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any]) -> None:
        """Un document SOUMIS ne laisse changer que ses champs `allow_on_submit` : tout autre champ doit être resté tel qu'il était. Un secret renvoyé
        masqué est resté tel qu'il était (`sealing.kept` : `_seal`, plus loin, remet le secret enregistré)."""
        allowed, secrets = set(compiled.definition.editable_after_submit), set(compiled.definition.secret_fields)
        errors = [
            {"field": f.fieldname, "msg": "Champ figé : le document est soumis", "type": "locked_after_submit"}
            for f in compiled.definition.fields
            if f.fieldname not in allowed
            and not same_value(f, clean.get(f.fieldname), old.get(f.fieldname), secret=f.fieldname in secrets)
        ]
        if errors:
            raise ValidationFailed(details=errors)

    async def _sync_unique(self, q: Query, compiled: CompiledDocType, doc: StoredDoc) -> None:
        """Réserve les valeurs `unique` du document (et libère celles qu'il a quittées). La base est juge : une valeur déjà prise ailleurs refuse l'écriture entière."""
        fields = compiled.definition.unique_fields
        if not fields:
            return
        wanted: dict[str, str] = {}
        errors = []
        for field in fields:
            value = doc.data.get(field)
            if value is None:
                continue
            text = str(value)
            if len(text) > MAX_UNIQUE_VALUE:
                errors.append({"field": field, "msg": f"Valeur trop longue pour être unique ({MAX_UNIQUE_VALUE} caractères au plus)", "type": "unique"})
            wanted[field] = text
        if errors:
            raise ValidationFailed(details=errors)
        try:
            await q.sync_unique(compiled.definition.name, doc.name, wanted)
        except UniqueViolation as e:
            raise ValidationFailed(
                details=[{"field": e.field, "msg": f"Cette valeur est déjà utilisée : {wanted[e.field]!r}", "type": "unique"}]
            ) from None

    async def _fetched(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: dict[str, Any], old: Mapping[str, Any] | None, finalize: Finalize | None = None,
    ) -> dict[str, Any]:
        """Remplit les champs `fetch_from` (`lien.champ`) depuis le document que le Link désigne, à CHAQUE écriture : la valeur envoyée par le client est écrasée.

        Le document visé se lit avec les droits de l'appelant. Introuvable ou illisible : la valeur déjà enregistrée reste si le lien n'a pas bougé (la
        copie existait avant), sinon le champ reste vide. Un lien changé vers un document illisible est refusé plus loin, par le contrôle des liens.
        """
        d = compiled.definition
        has_rows = any(f.fieldtype == "Table" and any(cf.fetch_from for cf in compiled.children[str(f.options)].fields) for f in d.fields)
        # Les champs CALCULÉS (`compute:`) sont écrits ici aussi, et après les copies : un calcul peut lire une
        # valeur que `fetch_from` vient de poser (`amount = qty * rate` où `rate` est copié de l'article). Les
        # deux mécanismes partagent donc leurs points d'appel — c'est structurel, pas à retenir.
        computes = compute.has_computes(d, compiled.children_by_field.get)
        if not has_rows and not computes and not any(f.fetch_from for f in d.fields):
            return clean
        cache: dict[tuple[str, str], StoredDoc | None] = {}

        async def target(link: FieldDef, value: str) -> StoredDoc | None:
            key = (str(link.options), value)
            if key not in cache:
                tcompiled = self._registry.get(str(link.options))
                tscope = scope_for(tcompiled.definition, ctx, "read")
                cache[key] = await self._peek(ctx, tcompiled, q, value, tscope) if tscope.granted else None
            return cache[key]

        async def fill(container: dict[str, Any], fields: Sequence[FieldDef], before: Mapping[str, Any] | None) -> None:
            by_name = {f.fieldname: f for f in fields}
            for f in fields:
                if f.fetch_from is None:
                    continue
                link_name, _, source = f.fetch_from.partition(".")
                link_value = container.get(link_name)
                found = await target(by_name[link_name], link_value) if link_value is not None else None
                if found is not None:
                    value = found.data.get(source)
                elif before is not None and link_value is not None and before.get(link_name) == link_value:
                    value = before.get(f.fieldname)  # le document visé n'est plus lisible, la copie d'avant demeure
                else:
                    value = None
                if value is None:
                    container.pop(f.fieldname, None)
                else:
                    container[f.fieldname] = value

        out = dict(clean)
        await fill(out, d.fields, old)
        for f in d.fields:
            if f.fieldtype != "Table" or not out.get(f.fieldname):
                continue
            child = compiled.children[str(f.options)]
            if not any(cf.fetch_from for cf in child.fields):
                continue
            previous = (old or {}).get(f.fieldname) or []
            rows = []
            for i, row in enumerate(out[f.fieldname]):
                row = dict(row)
                await fill(row, child.fields, previous[i] if i < len(previous) else None)
                rows.append(row)
            out[f.fieldname] = rows
        if computes:
            out = compute.apply_computes(d, compiled.children_by_field.get, out)
        if out == clean:
            return clean
        if finalize is not None:
            try:
                return finalize(out)
            except ValidationFailed as e:  # une copie refusée par le champ qui la reçoit : défaut de la définition, pas une saisie
                self._log.error("server-written field is invalid", doctype=d.name, errors=e.details)
                raise DoctypeError(
                    "computed_field_invalid", f"un champ rempli par le serveur (fetch_from ou compute) de {d.name} est invalide", status=500, details=e.details
                ) from None
        return out

    # ── Secrets (champs Password : sealing.py) ────────────────
    def _present(self, doc: StoredDoc, ctx: RequestContext | None = None) -> dict[str, Any]:
        """Un document tel que l'API le rend : un secret posé s'y lit `********`, jamais en clair ni chiffré.

        `ctx` : celui à qui on RÉPOND. Les champs qu'il ne lit pas (droits par champ, `permissions.field_access`) quittent `data` ici,
        à la seule sortie des documents : fiche, liste, résultat d'une écriture, et tout ce qui passe par `get`/`list` (impression,
        import, lot, titres de liens). Sans `ctx` : un hook de confiance relit le document, il voit tout.

        Une valeur CHIFFRÉE est masquée même si son champ n'est plus dans la définition (le champ Password d'une extension dont le plugin
        est parti, D26) : la lecture est tolérante aux clés inconnues, elle ne doit pas l'être pour un secret.
        """
        out = doc.as_dict()
        definition = self._registry.get(doc.doctype).definition
        out["data"] = self._masked(definition.secret_fields, doc.data)
        if ctx is not None and (access := field_access(definition, ctx)).hidden:
            out["data"] = access.readable(out["data"])
        return out

    def _access(self, ctx: RequestContext, compiled: CompiledDocType) -> FieldAccess:
        """Ce que les droits par champ ferment à cet appelant sur ce type (rien pour un type sans champ réservé, ni en contexte système)."""
        return field_access(compiled.definition, ctx)

    def _guard_fields(self, access: FieldAccess, compiled: CompiledDocType, data: Any, old: Mapping[str, Any] | None) -> Any:
        """L'entrée d'un CLIENT, avant validation : un champ qu'il ne LIT pas ne s'envoie pas — même avec la bonne valeur, sinon le
        refus ou l'acceptation dirait laquelle c'est —, et le serveur y remet ce qui est enregistré (une mise à jour REMPLACE `data` :
        sans cela, enregistrer la fiche effacerait ce qu'il ne voit pas). `old` : le document avant (rien à la création)."""
        if not access.hidden or not isinstance(data, dict):
            return data
        if sent := sorted(access.hidden & set(data)):
            raise FieldNotWritable(sent)
        secrets_ = compiled.definition.secret_fields
        kept = {k: (MASK if k in secrets_ else v) for k, v in (old or {}).items() if k in access.hidden}  # un secret repart MASQUÉ : « inchangé » (`_seal`)
        return {**data, **kept}

    def _check_field_writes(
        self, access: FieldAccess, compiled: CompiledDocType, clean: Mapping[str, Any], base: Mapping[str, Any], *, sent: Any = None,
    ) -> None:
        """Après validation : un champ qu'il lit sans pouvoir l'écrire doit valoir ce qu'il valait (`base` : le document enregistré). La
        comparaison canonique de `read_only` (`builder.same_value`), et le même sort pour un champ que le serveur écrit (`compute`,
        `fetch_from`) : il n'est pas comparé. Une mise à jour remplace `data` : l'OMETTRE, c'est le vider, donc le changer.

        `sent` (la création) : seuls les champs que le client a ENVOYÉS se jugent, contre ce que le serveur aurait posé de lui-même
        (`base` : les défauts du YAML et de l'organisation) — ce qu'il n'envoie pas reçoit ces défauts, et ce n'est pas lui qui écrit."""
        if not access.read_only:
            return
        secrets_ = compiled.definition.secret_fields
        changed = [
            f.fieldname for f in compiled.definition.fields
            if f.fieldname in access.read_only and f.compute is None and f.fetch_from is None
            and (sent is None or (isinstance(sent, dict) and f.fieldname in sent))
            and not same_value(f, clean.get(f.fieldname), base.get(f.fieldname), secret=f.fieldname in secrets_)
        ]
        if changed:
            raise FieldNotWritable(changed)

    def _server_defaults(self, access: FieldAccess, compiled: CompiledDocType, data: Any, rules: FormRules) -> dict[str, Any]:
        """Ce que cette création contiendrait si l'appelant n'avait RIEN envoyé dans les champs qu'il ne peut pas écrire : les défauts
        de l'organisation puis du YAML. La base à laquelle `_check_field_writes` compare ce qu'il a envoyé."""
        without = {k: v for k, v in data.items() if k not in access.read_only} if isinstance(data, dict) else {}
        try:
            return compiled.model.model_validate(self._with_today(compiled, self._with_defaults(compiled, without, rules))).model_dump(mode="json", exclude_none=True)
        except ValueError:  # sans ces champs le modèle ne valide pas (l'un d'eux est exigé) : le serveur n'y pose rien de lui-même
            return {}

    @staticmethod
    def _masked(secret_fields: Sequence[str], data: Mapping[str, Any]) -> dict[str, Any]:
        return {k: (MASK if (k in secret_fields and v) or _sealed(v) else v) for k, v in data.items()}

    def _mask_data(self, compiled: CompiledDocType, data: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """Ce qu'on montre à un code qui n'a pas à lire un secret (hook sandboxé, `old` d'un hook) : le document, secrets masqués."""
        if data is None:
            return None
        return self._masked(compiled.definition.secret_fields, data)

    @staticmethod
    def _check_sealed_lookalikes(compiled: CompiledDocType, data: Any, old: Mapping[str, Any] | None) -> None:
        """Un client n'écrit pas, dans un champ qui n'est pas un secret, une valeur qui commence par `enc:v1:` : c'est la forme d'un secret chiffré, que
        toute lecture masque (`_present`), et le formulaire ou « Détacher » renverrait `********` à sa place, qui l'écraserait sans bruit. Une valeur
        déjà enregistrée telle quelle (écrite avant ce contrôle) reste permise : renvoyer le document n'est pas l'écrire de nouveau."""
        if not isinstance(data, dict):
            return  # le schéma dira ce qui ne va pas
        known, secrets = compiled.definition.field_map, set(compiled.definition.secret_fields)
        errors = [
            {"field": k, "msg": f"Une valeur ne peut pas commencer par « {SEALED_PREFIX} » : c'est la forme d'un secret chiffré", "type": "sealed_prefix"}
            for k, v in data.items()
            if k in known and k not in secrets and _sealed(v) and (old is None or old.get(k) != v)
        ]
        if errors:
            raise ValidationFailed(details=errors)

    def _seal(self, compiled: CompiledDocType, clean: dict[str, Any], old: Mapping[str, Any] | None) -> dict[str, Any]:
        """Avant l'écriture : `********` garde le secret enregistré, toute autre valeur est un NOUVEAU secret, chiffré. Sans clé, jamais de secret en clair."""
        fields = compiled.definition.secret_fields
        if not fields:
            return clean
        out = dict(clean)
        for field in fields:
            value = out.get(field)
            if value is None:
                continue
            if value == MASK:
                kept = (old or {}).get(field)
                if kept is None:
                    raise ValidationFailed(details=[{"field": field, "msg": "Aucun secret enregistré : saisissez-le", "type": "secret_placeholder"}])
                out[field] = kept
            elif not self._sealer.available:
                self._log.error("secret refused: no doctype.secret_key", doctype=compiled.definition.name, field=field)
                raise DoctypeError("secret_key_missing", "le chiffrement des secrets n'est pas configuré (doctype.secret_key)", status=503)
            else:
                out[field] = self._sealer.seal(value)
        return out

    def reveal_secret(self, ctx: RequestContext, compiled: CompiledDocType, stored: Mapping[str, Any], field: str) -> str | None:
        """Le secret EN CLAIR : réservé au contexte système (un plugin de confiance), journalisé à chaque lecture."""
        if not ctx.is_system:
            raise PermissionDenied()
        if field not in compiled.definition.secret_fields:
            raise ValidationFailed(f"{field!r} n'est pas un champ Password de {compiled.definition.name}")
        value = stored.get(field)
        if value is None:
            return None
        self._log.info("secret revealed", doctype=compiled.definition.name, field=field, reason=ctx.reason, tenant=ctx.tenant_id)
        try:
            return self._sealer.unseal(value)
        except ValueError as e:
            raise DoctypeError("secret_unreadable", str(e), status=500) from None

    # ── Contrôle rétroactif de l'unicité (D25) ────────────────
    async def check_unique(self, *, doctypes: Sequence[str] | None = None, tenant: str | None = None) -> list[dict[str, Any]]:
        """Les valeurs `unique` déjà en double : `[{doctype, tenant, field, value, names}]` (voir `integrity.py`).

        L'installation entière, ou les seuls types nommés. Rien n'est écrit ni corrigé : c'est un contrôle, pas un
        nettoyage. Sous RLS, le scan doit nommer l'organisation (la politique ne laisserait voir qu'elle sans cela).
        """
        targets: list[tuple[str, tuple[str, ...]]] = []
        for name in self._registry.names() if doctypes is None else doctypes:
            compiled = self._registry.get(name)
            fields = compiled.definition.unique_fields
            if fields and not compiled.definition.istable and compiled.definition.source is None:
                targets.append((compiled.definition.name, fields))
        out: list[dict[str, Any]] = []
        async with self._db.session() as session:
            if self._rls:
                if tenant is None:
                    raise DoctypeError("tenant_required", "RLS actif : nommez l'organisation (tenant) à contrôler", status=400)
                await bind_tenant(session, tenant)  # AVANT toute autre instruction, comme partout sous RLS
            for name, fields in sorted(targets):
                out.extend(await integrity.unique_conflicts(session, self._tables.documents, name, fields, tenant=tenant))
        return out

    async def ensure_unique_clean(self, compiled: CompiledDocType) -> None:
        """Avant d'ACTIVER un champ `unique` sur un type qui a déjà des documents : un double existant refuse le chargement.

        Rien n'est écrit ni corrigé : le message dit le champ et le nombre de documents, jamais les noms ni l'organisation
        (un chargement n'a pas d'appelant à qui les nommer). Sous RLS, le scan ne verrait qu'un tenant : prévenir faux
        serait pire que ne pas prévenir, on préfère ne pas prévenir du tout.
        """
        fields = compiled.definition.unique_fields
        if not fields or compiled.definition.source is not None:
            return
        if self._rls:
            self._log.warning("retroactive unique check skipped (RLS would hide other organisations)", doctype=compiled.definition.name)
            return
        async with self._db.session() as session:
            conflicts = await integrity.unique_conflicts(session, self._tables.documents, compiled.definition.name, fields)
        if conflicts:
            summary = ", ".join(f"{c['field']} ({len(c['names'])} documents)" for c in conflicts[:5])
            more = f" et {len(conflicts) - 5} autres" if len(conflicts) > 5 else ""
            raise InvalidDefinition(
                f"{compiled.definition.name}: `unique: true` rétroactif rencontre des valeurs déjà prises — "
                f"{summary}{more} : corrigez les données avant d'activer le champ"
            )

    async def purge_history(self, tenant: str, before: datetime, doctype: str | None = None) -> int:
        """L'historique du tenant plus vieux que `before` disparaît (action opérateur `ops.history.purge`, D24).

        La rétention par document (`max_versions`) ne purge qu'à l'écriture du document ; celle-ci atteint ce qu'aucune écriture ne
        revoit (un document qu'on n'écrit plus après une baisse de `max_versions`, un document supprimé), entrées de soumission et
        d'annulation comprises : c'est la décision de l'opérateur. `before` est un instant (naïf = UTC). Renvoie le nombre d'entrées supprimées.
        """
        ctx = RequestContext.system(tenant, "history purge")
        async with self._query(ctx) as q:
            return await q.purge_versions_before(before, doctype=doctype)

    def _finalizer(self, compiled: CompiledDocType, scope: Scope, owner: str, facts: Facts | None = None, name: str | None = None) -> Finalize:
        # `rules` : l'habillage de l'organisation (`_form_rules`), passé pour l'entrée d'un CLIENT seulement ; le résultat d'un hook en est exempt.
        # `facts` : restrictions et partage de l'appelant (`_facts`), chargés une fois avant l'écriture.
        def finalize(data: Any, *, old: Mapping[str, Any] | None = None, rules: FormRules | None = None) -> dict[str, Any]:
            clean = compiled.validate_data(data, old=old, rules=rules)
            self._check_written(scope, owner, clean, facts, name)
            return clean

        return finalize

    async def _record(
        self, q: Query, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, action: str,
        old: Mapping[str, Any] | None, new: Mapping[str, Any] | None,
    ) -> None:
        """Une entrée d'historique, dans la transaction du document : écrite et annulée avec lui.

        Une modification qui ne change rien (mêmes valeurs) n'en produit pas : l'historique ne garde que ce qui a bougé.
        """
        if not compiled.definition.track_changes:
            return
        changes = diff(old, new)
        for field_name, change in changes.items():
            # L'historique dit QU'un secret a changé, jamais sa valeur (ni claire ni chiffrée) : un champ Password de la définition, ou une
            # valeur chiffrée d'un champ qu'elle ne connaît plus (extension retirée).
            if field_name in compiled.definition.secret_fields or _sealed(change.get("old")) or _sealed(change.get("new")):
                changes[field_name] = {"old": MASK if change.get("old") else None, "new": MASK if change.get("new") else None}
        if not changes and action == "update":
            return
        who = ctx.user_id or f"system:{ctx.reason}"
        await q.add_version(
            compiled.definition.name, doc.name, version=doc.version, action=action, user=who, doc_owner=doc.owner, changes=changes
        )
        # Rétention (D24) : les `max_versions` entrées les plus récentes de la génération du document survivent, dans la MÊME transaction.
        await q.purge_versions(compiled.definition.name, doc.name, keep=compiled.definition.max_versions, ended=action == "delete")

    async def _check_link_filters(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """`link_filters` (D29) : un lien MODIFIÉ doit viser un document qui satisfait les filtres déclarés sur le champ.

        Le Desk ne propose déjà que ceux-là, mais un client d'API ne passe pas par le Desk : la contrainte est donc vérifiée ici,
        comme `target_status`. La valeur d'un filtre `$champ` est lue dans le MÊME conteneur (le document, ou la ligne pour un champ
        de table) — sans valeur, rien n'est exigé, puisque rien n'a été restreint. La cible se lit avec le périmètre de l'appelant :
        un document qu'il ne peut pas lire a déjà échoué au contrôle des liens.

        Le même interprète que les listes : les filtres passent par `coerce_filter` (typage) puis par `memory.select` (la version
        Python des filtres SQL, tenue en parité par `test_virtual_doctypes.py`). Une seule lecture par lien modifié qui en porte.
        """
        d = compiled.definition
        rows_with = {
            f.fieldname: compiled.children[str(f.options)] for f in d.fields
            if f.fieldtype == "Table" and any(cf.link_filters for cf in compiled.children[str(f.options)].fields)
        }
        if not rows_with and not any(f.link_filters for f in d.fields):
            return
        errors: list[dict[str, str]] = []

        async def check(container: Mapping[str, Any], before: Mapping[str, Any] | None, fields: Sequence[FieldDef], prefix: str) -> None:
            for f in fields:
                value = container.get(f.fieldname)
                if not f.link_filters or not isinstance(value, str) or (before is not None and before.get(f.fieldname) == value):
                    continue  # pas de filtre, pas de valeur, ou lien inchangé : rien à revérifier
                target = self._registry.get(str(f.options))
                wanted: dict[str, Any] = {}
                for key, raw in f.link_filters.items():
                    if isinstance(raw, str) and raw.startswith(LINK_FILTER_REF):
                        mine = container.get(raw[len(LINK_FILTER_REF):])
                        if mine is None:
                            continue  # le champ qui filtre est vide : il ne restreint rien
                        wanted[key] = mine
                    else:
                        wanted[key] = raw
                if not wanted:
                    continue
                scope = scope_for(target.definition, ctx, "read")
                found = await self._peek(ctx, target, q, value, scope) if scope.granted else None
                if found is None or not memory.select(target.definition, [found], {k: target.coerce_filter(k, v) for k, v in wanted.items()}):
                    label = target.definition.label or target.definition.name
                    errors.append({"field": f"{prefix}{f.fieldname}", "msg": f"{label} {value!r} ne convient pas ici", "type": "link_filtered"})

        await check(clean, old, d.fields, "")
        for fieldname, child in rows_with.items():
            previous = (old or {}).get(fieldname) or []
            for i, row in enumerate(clean.get(fieldname) or []):
                await check(row, previous[i] if i < len(previous) else None, child.fields, f"{fieldname}.{i}.")
        if errors:
            raise ValidationFailed("un lien ne satisfait pas les filtres de son champ", details=errors)

    async def _check_mapping_rows(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """La provenance qu'une ligne revendique (`reference`, `document`) doit être VRAIE (process/mapper.md §4).

        C'est ce qui rend le reste à faire digne de confiance. Sans ce contrôle, n'importe quel client pourrait inventer
        une référence et faire baisser la quantité restante d'une source — `read_only` ne protège rien dans une table
        (il n'est appliqué qu'aux champs de haut niveau, et seulement contre la valeur stockée).

        Jugé comme un Link : seules les provenances CHANGÉES sont contrôlées, une source devenue illisible n'empêche donc
        pas de corriger autre chose dans le document. « Introuvable » couvre « illisible » : on ne révèle pas l'existence
        d'un document hors périmètre.

        Ce qui N'EST PAS vérifié, volontairement : que la somme servie ne dépasse pas la quantité commandée. Sur-livrer
        est une décision métier (ERPNext en fait un réglage de tolérance), pas une faute d'intégrité ; un hook la refusera
        si l'entreprise le veut.
        """
        for m in compiled.definition.created_from or []:
            source = self._registry.get(m.source) if self._registry.has(m.source) else None
            if source is None:
                continue
            seen: dict[str, Any] = {}
            for table, lines in m.lines.items():
                if lines.reference is None and lines.document is None:
                    continue
                rows = clean.get(table)
                if not isinstance(rows, list):
                    continue
                before = {self._provenance(r, lines) for r in ((old or {}).get(table) or []) if isinstance(r, Mapping)}
                for index, row in enumerate(rows):
                    if not isinstance(row, Mapping):
                        continue
                    claim = self._provenance(row, lines)
                    if claim == (None, None) or claim in before:
                        continue  # aucune provenance revendiquée, ou déjà là : rien à juger
                    await self._check_one_provenance(ctx, q, m, lines, source, table, index, claim, seen)

    @staticmethod
    def _provenance(row: Mapping[str, Any], lines: Any) -> tuple[Any, Any]:
        ref = row.get(lines.reference) if lines.reference else None
        doc = row.get(lines.document) if lines.document else None
        return (ref or None, doc or None)

    async def _check_one_provenance(
        self, ctx: RequestContext, q: Query, m: Any, lines: Any, source: CompiledDocType,
        table: str, index: int, claim: tuple[Any, Any], seen: dict[str, Any],
    ) -> None:
        ref, doc_name = claim
        at = f"{table}.{index}.{lines.reference or lines.document}"

        def refuse(msg: str) -> None:
            raise ValidationFailed(details=[{"field": at, "msg": msg, "type": "mapping_reference"}])

        # Une provenance est un COUPLE : une moitié seule ne désigne rien.
        if lines.reference and lines.document and (ref is None or doc_name is None):
            refuse(f"provenance incomplète : {lines.reference!r} et {lines.document!r} vont ensemble")
        if doc_name is not None:
            if doc_name not in seen:
                seen[doc_name] = await q.get(source.definition.name, str(doc_name), scope=self._scope(ctx, source, "read", single=True))
            stored = seen[doc_name]
            if stored is None:
                refuse(f"{source.definition.name} {doc_name!r} introuvable")
            if not self._status_allows(m, stored.docstatus):
                refuse(f"{source.definition.name} {doc_name!r} est {STATUS_WORDS[stored.docstatus]} : la provenance exige un document "
                       f"{'soumis' if m.source_status == 'submitted' else 'brouillon'}")
        if ref is None:
            return
        if not isinstance(ref, str) or not ref.isdigit():
            refuse(f"{ref!r} n'est pas un indice de ligne")
        if doc_name is not None:
            rows = (seen[doc_name].data or {}).get(lines.from_)
            if not isinstance(rows, list) or int(ref) >= len(rows):
                refuse(f"la ligne {ref} n'existe pas dans {source.definition.name} {doc_name!r}")

    async def _check_links(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None,
        *, copied: Mapping[str, Any] | None = None, constrained_only: bool = False,
    ) -> None:
        """Chaque champ Link modifié doit viser un document qui existe ET que l'utilisateur peut lire (D6, doc §7.2).

        Cela vaut aussi pour les Link des LIGNES d'un champ Table (`items.0.item`). Une valeur inchangée n'est pas
        recontrôlée : le lien est déjà là, et un document que l'utilisateur ne peut plus lire ne doit pas l'empêcher de
        corriger autre chose. « Introuvable » couvre aussi « illisible » : on ne révèle pas l'existence d'un document hors
        périmètre. Les lignes cibles sont verrouillées (`lock`) jusqu'au commit : voir `_check_not_referenced`.
        Quand un champ porte `target_status` (D23), l'état de la cible est lu dans la même requête et un état refusé
        échoue avec le type `link_status` (distinct de `link_not_found` : la cible existe, c'est son état qui gêne).

        `copied` (un amendement) : les valeurs RECOPIÉES du document annulé se jugent sur l'existence et la lisibilité, pas sur l'état
        de leur cible (elle a pu être annulée depuis : la soumission de l'amendement le dira). `constrained_only` (une soumission) : seuls
        les liens qui portent `target_status` se jugent, TOUS, comme une écriture neuve (`old` est alors `None`).

        L'état est jugé au moment de l'écriture, rien de plus : une annulation concurrente de la cible n'attend pas (`FOR KEY SHARE` ne
        retient pas un UPDATE de `docstatus` sur PostgreSQL) et l'histoire vaut alors « lien, puis annulation », qu'une annulation
        n'interdit pas (un document annulé reste cité par ceux qui le citaient).
        """
        # DocType cible -> valeur -> où elle est portée (chemin du champ : `country` ou `items.0.item`) et l'état exigé de la cible
        wanted: dict[str, dict[str, list[tuple[str, frozenset[int] | None]]]] = {}
        errors: list[dict[str, str]] = []

        def want(target: Any, value: Any, path: str, allowed: frozenset[int] | None = None) -> None:
            wanted.setdefault(str(target), {}).setdefault(value, []).append((path, allowed))

        def want_dynamic(kind: Any, value: Any, path: str, allowed: frozenset[int] | None = None) -> None:
            """Un DynamicLink vise le DocType que dit son champ de type : il doit exister et être un DocType qu'on peut citer."""
            try:
                known = isinstance(kind, str) and not self._registry.get(kind).definition.istable
            except NotFound:
                known = False
            if known:
                want(kind, value, path, allowed)
            else:
                errors.append({"field": path, "msg": "Choisissez d'abord le type de document visé", "type": "link_not_found"})

        # Une valeur déjà là n'est pas rejugée, même déplacée (une ligne réordonnée garde son lien) : on compte les occurrences par champ, et
        # chaque occurrence ancienne n'en excuse qu'UNE nouvelle (une seconde ligne qui cite la même cible est un lien nouveau). Un
        # DynamicLink se compare avec son type : le même nom visant un autre DocType est un autre lien.
        before = Counter(slot for slot, *_ in _link_slots(compiled, old)) if old is not None else Counter()
        recopied = Counter(slot for slot, *_ in _link_slots(compiled, copied)) if copied is not None else Counter()
        for slot, field, value, kind, path in _link_slots(compiled, clean):
            if before[slot]:
                before[slot] -= 1
                continue
            allowed = field.allowed_docstatus
            if recopied[slot]:
                recopied[slot] -= 1
                allowed = None  # recopiée telle quelle : son existence et sa lisibilité, pas son état
            if constrained_only and allowed is None:
                continue
            if field.fieldtype == "Link":
                want(field.options, value, path, allowed)
            else:
                want_dynamic(kind, value, path, allowed)
        for target, values in wanted.items():
            target_compiled = self._registry.get(target)
            target_def = target_compiled.definition
            scope = scope_for(target_def, ctx, "read")
            if not scope.granted:
                found, statuses = set(), {}
            elif self._source(target_compiled) is not None:
                # Un DocType virtuel n'a pas d'état que le moteur pourrait juger : l'existence suffit (la source porte sa
                # vérité). Ses documents sont des brouillons pour l'état : `not_cancelled` les accepte, `submitted` non.
                found = await self._existing(ctx, target_compiled, q, list(values), scope)
                statuses = {name: DRAFT for name in found}
            elif any(allowed is not None for paths in values.values() for _, allowed in paths):
                statuses = await q.existing_docstatus(target, list(values), scope=scope, lock=True)
                found = set(statuses)
            else:
                found, statuses = await self._existing(ctx, target_compiled, q, list(values), scope), {}
            for value, paths in values.items():
                if value not in found:
                    errors.extend(
                        {"field": path, "msg": f"{target_def.label or target} introuvable : {value!r}", "type": "link_not_found"}
                        for path, _ in paths
                    )
                    continue
                state = statuses.get(value)
                errors.extend(
                    {"field": path, "msg": f"{target_def.label or target} {value!r} est {STATUS_WORDS[state]} : ce lien n'accepte pas cet état", "type": "link_status"}
                    for path, allowed in paths
                    if allowed is not None and state not in allowed
                )
        if errors:
            raise ValidationFailed(details=errors)

    async def _check_tree(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], name: str | None,
        old: Mapping[str, Any] | None,
    ) -> None:
        """Un `views.tree` : un parent qui créerait une boucle, ou un arbre plus profond que `MAX_TREE_DEPTH`, est refusé.

        Seul un CHANGEMENT de parent se juge (comme les liens) : la valeur déjà en place n'est pas recontrôlée. La marche suit les
        ancêtres du NOUVEAU parent ; un ancêtre illisible ou absent termine la marche — la forêt le rend racine à la lecture, on ne
        refuse pas sur ce qu'on ne peut pas voir. `name` est `None` à la création (série non encore tirée) : un document qui n'existe
        pas ne peut pas être son propre ancêtre, et un parent déjà profond est jugé pareil."""
        views = compiled.definition.views
        if views is None or views.tree is None:
            return
        parent_field = views.tree.parent
        new_parent = clean.get(parent_field)
        if not isinstance(new_parent, str) or not new_parent:
            return
        if old is not None and old.get(parent_field) == new_parent:
            return
        scope = scope_for(compiled.definition, ctx, "read")
        cursor: str | None = new_parent
        depth = 0
        while cursor is not None:
            if cursor == name:
                raise ValidationFailed(details=[{"field": parent_field, "msg": "Ce parent créerait une boucle dans l'arborescence", "type": "tree_cycle"}])
            depth += 1
            if depth > MAX_TREE_DEPTH:
                raise ValidationFailed(details=[{"field": parent_field, "msg": f"Arbre trop profond : plus de {MAX_TREE_DEPTH} niveaux", "type": "tree_too_deep"}])
            node = await q.get(compiled.definition.name, cursor, scope=scope)
            if node is None:
                return
            cursor = node.data.get(parent_field)
            if not isinstance(cursor, str) or not cursor:
                return

    async def _check_files(
        self, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """Chaque champ Image ou Attach MODIFIÉ doit citer un fichier téléversé, dans ce tenant, POUR ce champ de ce type (jamais le fichier
        d'un autre champ, d'un autre type ou d'un autre tenant : « introuvable » dans tous les cas)."""
        wanted = {
            f.fieldname: clean[f.fieldname]
            for f in compiled.definition.fields
            if f.fieldtype in FILE_TYPES and clean.get(f.fieldname) is not None and not (old is not None and old.get(f.fieldname) == clean[f.fieldname])
        }
        if not wanted:
            return
        found = await q.get_files(set(wanted.values()))
        errors = []
        for fieldname, file_id in wanted.items():
            row = found.get(file_id)
            if row is None or row["doctype"] != compiled.definition.name or row["fieldname"] != fieldname:
                errors.append({"field": fieldname, "msg": "Fichier introuvable : téléversez-le d'abord", "type": "file_not_found"})
        if errors:
            raise ValidationFailed(details=errors)

    async def _release_files(self, ctx: RequestContext, compiled: CompiledDocType, before: Mapping[str, Any], after: Mapping[str, Any] | None) -> None:
        """Après une modification ou une suppression : les fichiers que le document ne cite plus. Au mieux (voir `FileService.release`)."""
        if self.files is None:
            return
        gone: dict[str, tuple[str, str]] = {}
        for f in compiled.definition.fields:
            if f.fieldtype in FILE_TYPES and before.get(f.fieldname) and before.get(f.fieldname) != (after or {}).get(f.fieldname):
                gone[before[f.fieldname]] = (compiled.definition.name, f.fieldname)
        if not gone:
            return
        try:
            await self.files.release(ctx, gone)
        except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression de document qui échoue après coup
            self._log.error("file release failed", doctype=compiled.definition.name, error=repr(e))

    async def _check_not_referenced(self, q: Query, doctype: str, name: str, data: Mapping[str, Any]) -> None:
        """Refuse de supprimer un document que d'autres documents du tenant citent encore (champs Link).

        Pas de clé étrangère dans la table générique : c'est ici que l'intégrité se tient. La ligne est d'abord verrouillée
        (`FOR UPDATE`) : une écriture concurrente qui créerait une référence a pris son `FOR KEY SHARE` avant (elle attend la
        fin de cette suppression, ou on attend la sienne puis on voit sa référence). Sur SQLite, qui n'a pas de verrou de
        ligne, une fenêtre très étroite subsiste entre ce contrôle et la suppression.
        La réponse nomme les types et champs, jamais les documents : l'appelant n'a peut-être pas le droit de les lire.
        """
        used = await self._citations(q, doctype, name)
        if not used:
            return
        target = self._registry.get(doctype).definition
        raise DocumentInUse(
            f"Suppression impossible : {target.label or doctype} {self._shown(target, name, data)} est utilisé par {', '.join(self._citation_labels(used))}",
            details=[{"doctype": d, "field": f, **({"table": t} if t else {})} for d, f, t in used],
        )

    async def _check_not_cited(self, q: Query, compiled: CompiledDocType, name: str, data: Mapping[str, Any]) -> None:
        """Refuse d'ANNULER un document qu'un document SOUMIS du tenant cite encore : une facture payée ne s'annule pas tant que son
        paiement tient (on annule d'abord le paiement). Les brouillons et les annulés ne comptent pas ; les types de `cancel_ignores`
        non plus — les propres écritures du document (grand livre, stock), qui le citent et que ses hooks `on_cancel` extournent ; ni
        les liens `blocks_cancel: false`, de simples références (« remplacé par ») qui restent valides vers une cible annulée.

        Appelé APRÈS l'écriture de l'état et AVANT les hooks. La pièce a été verrouillée comme pour une suppression (`FOR UPDATE`) AVANT
        cette écriture (voir `_transition`) : sous PostgreSQL l'UPDATE de l'état ne gêne pas le `FOR KEY SHARE` qu'une soumission concurrente
        pose sur ce qu'elle cite, ce verrou-ci si — l'une des deux attend l'autre et voit son résultat (la citante refusée par son
        `target_status`, ou celle-ci par la citante). `test_cancel_cited.py` le prouve par une course.
        Les références se cherchent sans le périmètre de l'appelant (comme pour la suppression) ; la réponse nomme les types, jamais
        les documents.
        """
        d = compiled.definition
        used = await self._citations(q, d.name, name, docstatus=SUBMITTED, ignore=frozenset(d.cancel_ignores), cancelling=True)
        if not used:
            return
        raise DocumentCited(
            f"Annulation impossible : {d.label or d.name} {self._shown(d, name, data)} est cité par des documents soumis "
            f"({', '.join(self._citation_labels(used))}) — annulez-les d'abord",
            details=[{"doctype": dt, "field": f, **({"table": t} if t else {})} for dt, f, t in used],
        )

    async def _citations(
        self, q: Query, doctype: str, name: str, *, docstatus: int | None = None, ignore: frozenset[str] = frozenset(), cancelling: bool = False,
    ) -> list[tuple[str, str, str | None]]:
        """Les références `(DocType, champ, table)` qui pointent encore vers ce document, après l'avoir verrouillé (`FOR UPDATE`).

        `cancelling` : seules comptent les références qui bloquent une annulation (pas les liens `blocks_cancel: false`)."""
        referrers = [r for r in self._registry.referrers(doctype) if r.doctype not in ignore and (r.blocks_cancel or not cancelling)]
        if not referrers:
            return []
        await q.lock_for_delete(doctype, name)
        return [(dt, f, t) for dt, f, t, *_ in await q.references_to(doctype, name, [r.key() for r in referrers], docstatus=docstatus)]

    @staticmethod
    def _shown(target: DocTypeDef, name: str, data: Mapping[str, Any]) -> str:
        # L'utilisateur reconnaît « Vis à bois », pas « 2a120aa438f9 » : le titre quand le DocType en a un, sinon le nom.
        title = data.get(target.title_field) if target.title_field else None
        return f"« {title} »" if isinstance(title, str) and title else repr(name)

    def _citation_labels(self, used: Sequence[tuple[str, str, str | None]]) -> list[str]:
        labels = []
        for ref_doctype, fieldname, table in used:
            d = self._registry.get(ref_doctype).definition
            if table is None:
                labels.append(f"{d.label or d.name} ({d.field_map[fieldname].label or fieldname})")
            else:  # un Link dans les lignes : « Facture (Lignes › Article) »
                child = self._registry.get(ref_doctype).children[str(d.field_map[table].options)]
                labels.append(f"{d.label or d.name} ({d.field_map[table].label or table} › {child.field_map[fieldname].label or fieldname})")
        return labels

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


def _cites_hidden(block: Mapping[str, Any], hidden: frozenset[str]) -> bool:
    """Ce bloc (carte de nombre, graphique, liste rapide) mesure, regroupe ou filtre-t-il sur un champ que l'appelant ne lit pas ? Il
    n'est alors pas servi : sa requête serait refusée (`field_not_readable`), et son seul libellé (« Masse salariale ») promettrait un chiffre."""
    cited = {block.get("field"), block.get("group_by")} | {str(k).split(".", 1)[0] for k in (block.get("filters") or {})}
    return bool(cited & hidden)


def _restrict_meta(meta: dict[str, Any], access: FieldAccess) -> None:
    """Le méta tel que CET appelant doit le recevoir, en place (droits par champ, traoreera/doctype#74).

    Un champ qu'il ne lit pas n'y est pas du tout — ni dans `fields`, ni dans la disposition, ni dans les colonnes de la liste, ni les
    lignes d'une table cachée : le Desk n'a rien à masquer, il ne sait pas que le champ existe. Un champ qu'il lit sans pouvoir l'écrire
    porte `read_only: true`, que le Desk applique déjà. Chaque champ RÉSERVÉ qui reste dit ce qu'il en a : `access: read | write`. Les
    grants eux-mêmes ne sortent jamais (comme les `permissions` du type). Ce n'est qu'un affichage : chaque porte du serveur rejuge.
    """
    hidden = access.hidden
    kept = []
    for field in meta["fields"]:
        reserved = field.pop("permissions", None) is not None
        name = field["fieldname"]
        if name in hidden:
            continue
        if reserved:
            field["access"] = "read" if name in access.read_only else "write"
        if name in access.read_only:
            field["read_only"] = True
        kept.append(field)
    for child in (meta.get("children") or {}).values():
        for field in child["fields"]:
            field.pop("permissions", None)  # jamais posé (refusé au chargement) : ceinture
    if not hidden:
        return
    meta["fields"] = kept
    sections = []
    for section in meta.get("layout") or []:
        columns = [[n for n in column if n not in hidden] for column in section.get("columns", [])]
        columns = [c for c in columns if c]
        if columns:
            sections.append({**section, "columns": columns})
    meta["layout"] = sections
    columns = [c for c in meta.get("list_columns") or [] if c not in hidden]
    meta["list_columns"] = columns or [f["fieldname"] for f in kept if not f.get("hidden") and f["fieldtype"] != "Table"][:4]
    if "children" in meta:
        used = {str(f.get("options")) for f in kept if f["fieldtype"] == "Table"}
        meta["children"] = {name: child for name, child in meta["children"].items() if name in used}
        if not meta["children"]:
            del meta["children"]
    views = meta.get("views") or {}
    if isinstance(views.get("dashboard"), list):
        views["dashboard"] = [b for b in views["dashboard"] if not _cites_hidden(b, hidden)]
    for extension in meta.get("extended_by") or []:
        extension["fields"] = [n for n in extension["fields"] if n not in hidden]


def _canonical_defaults(fields: list[dict[str, Any]]) -> None:
    """Le défaut d'un champ Decimal part sous sa forme canonique (`0` écrit en YAML -> `"0.000"`) : le Desk le traite comme n'importe
    quelle valeur du champ, une chaîne, et ne doit pas connaître les règles de conversion."""
    for f in fields:
        if f["fieldtype"] in ("Decimal", "Currency") and f.get("default") is not None:
            f["default"] = canonical(f["default"], f["decimals"])


_VIEW_KEYS = {"columns", "filters", "order_by", "descending"}


def _view_name(name: Any) -> str:
    """Nom d'une vue sauvegardee : un texte court, sans caractere de controle (colonne indexee, jamais du SQL brut)."""
    if not isinstance(name, str):
        raise ValidationFailed("le nom d'une vue doit etre un texte")
    clean = name.strip()
    if not 1 <= len(clean) <= 140:
        raise ValidationFailed("le nom d'une vue doit faire de 1 a 140 caracteres")
    if any(ord(c) < 32 for c in clean):
        raise ValidationFailed("le nom d'une vue ne doit pas contenir de caractere de controle")
    return clean


def _view_config(compiled: CompiledDocType, config: Any, hidden: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Valide la configuration d'une liste (colonnes, filtres, tri) contre la definition : rien d'inconnu n'est stocke.

    Les filtres passent par le meme validateur que la liste (`aggregation.validate_filters`) : une vue enregistree ne peut pas
    porter un filtre que la liste refuserait, et la cle stockee est une valeur canonique.
    """
    d = compiled.definition
    if config is None:
        config = {}
    if not isinstance(config, Mapping):
        raise ValidationFailed("config doit être un objet")
    unknown = set(config) - _VIEW_KEYS
    if unknown:
        raise ValidationFailed(f"config : clés inconnues {sorted(unknown)}")
    allowed = set(SYSTEM_SORTABLE) | set(d.field_map)
    columns = config.get("columns", d.list_columns())
    if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns):
        raise ValidationFailed("config.columns doit être une liste de noms de champs")
    if len(columns) > 50:
        raise ValidationFailed("config.columns : 50 colonnes au plus")
    for c in columns:
        if c not in allowed:
            raise ValidationFailed(f"config.columns : champ inconnu {c!r}")
    order_by = config.get("order_by", "modified")
    if not isinstance(order_by, str) or (order_by not in SYSTEM_SORTABLE and order_by not in d.field_map):
        raise ValidationFailed(f"config.order_by : tri impossible sur {order_by!r}")
    descending = config.get("descending", True)
    if not isinstance(descending, bool):
        raise ValidationFailed("config.descending doit être un booléen")
    if secret := sorted(({order_by} | set(columns)) & hidden):
        raise FieldNotReadable(secret, "Vue")  # une vue ne garde pas un tri ou une colonne que la liste refuserait de servir
    filters = aggregation.validate_filters(compiled, config.get("filters"), hidden=hidden)
    return {"columns": columns, "order_by": order_by, "descending": descending, "filters": filters}


def _tree(defn: DocTypeDef, parent_field: str, docs: list[StoredDoc], total: int) -> dict[str, Any]:
    """Rattache chaque document à son parent et rend les racines. Un parent hors page, soi-même ou une boucle -> racine."""
    parents: dict[str, str | None] = {}
    for doc in docs:
        raw = doc.data.get(parent_field)
        parents[doc.name] = raw if isinstance(raw, str) and raw else None
    nodes = {
        doc.name: {
            "name": doc.name,
            "title": (doc.data.get(defn.title_field) if defn.title_field else None) or doc.name,
            "children": [],
        }
        for doc in docs
    }

    def reaches(start: str, target: str) -> bool:
        seen: set[str] = set()
        cur: str | None = start
        while cur is not None and cur not in seen:
            if cur == target:
                return True
            seen.add(cur)
            cur = parents.get(cur)
        return False

    roots: list[dict[str, Any]] = []
    for doc in docs:
        node = nodes[doc.name]
        parent = parents[doc.name]
        if parent is None or parent == doc.name or parent not in nodes or reaches(parent, doc.name):
            roots.append(node)
        else:
            nodes[parent]["children"].append(node)
    return {"parent": parent_field, "items": roots, "total": total, "truncated": total > len(docs)}


def _relabel(compiled: CompiledDocType, referrers: Sequence[Any], data: Mapping[str, Any], target: str, old: str, new: str) -> dict[str, Any]:
    """Le contenu d'un document dont chaque Link (ou ligne de table) qui citait `target`/`old` cite désormais `new`. Ne modifie pas `data`."""
    out = dict(data)
    for ref in referrers:
        def hit(holder: Mapping[str, Any]) -> bool:
            return holder.get(ref.fieldname) == old and (ref.type_field is None or holder.get(ref.type_field) == target)

        if ref.table is None:
            if hit(out):
                out[ref.fieldname] = new
        elif out.get(ref.table):
            out[ref.table] = [{**row, ref.fieldname: new} if hit(row) else row for row in out[ref.table]]
    return out


def _search_states(raw: Any) -> frozenset[int] | None:
    """Les états qu'une recherche de lien admet (`None` : tous). Une liste non vide d'états connus, sinon un refus."""
    if raw is None:
        return None
    states = (DRAFT, SUBMITTED, CANCELLED)
    if not isinstance(raw, list) or not raw or not all(isinstance(s, int) and not isinstance(s, bool) and s in states for s in raw):
        raise ValidationFailed("docstatus : une liste d'états parmi 0 (brouillon), 1 (soumis) et 2 (annulé)")
    return frozenset(raw)


def _link_slots(compiled: CompiledDocType, data: Mapping[str, Any]) -> list[tuple[tuple[Any, ...], FieldDef, Any, Any, str]]:
    """Chaque lien que porte `data`, dans l'ordre : `(emplacement, champ, valeur, type visé, chemin)`.

    L'emplacement (le champ, ou le champ Table et le champ de ligne, avec la valeur et, pour un DynamicLink, son type) est ce que
    `_check_links` compare d'une version à l'autre ; le chemin (`invoice`, `lines.1.invoice`) est celui des erreurs.
    """
    out: list[tuple[tuple[Any, ...], FieldDef, Any, Any, str]] = []
    # Une valeur de lien est un nom (une chaîne) : ce qui n'en est pas une (un contenu stocké sous une définition d'avant) ne se compare à rien.
    for f in compiled.definition.fields:
        value = data.get(f.fieldname)
        if value is None:
            continue
        if f.fieldtype in ("Link", "DynamicLink") and isinstance(value, str):
            kind = data.get(str(f.options)) if f.fieldtype == "DynamicLink" else None
            kind = kind if isinstance(kind, str) else None
            out.append(((f.fieldname, value, kind), f, value, kind, f.fieldname))
        elif f.fieldtype == "Table" and isinstance(value, list):
            child = compiled.children[str(f.options)]
            for i, row in enumerate(value):
                if not isinstance(row, Mapping):
                    continue
                for cf in child.fields:
                    v = row.get(cf.fieldname)
                    if not isinstance(v, str) or cf.fieldtype not in ("Link", "DynamicLink"):
                        continue
                    kind = row.get(str(cf.options)) if cf.fieldtype == "DynamicLink" else None
                    kind = kind if isinstance(kind, str) else None
                    out.append(((f.fieldname, cf.fieldname, v, kind), cf, v, kind, f"{f.fieldname}.{i}.{cf.fieldname}"))
    return out


def _sealed(value: Any) -> bool:
    """Une valeur chiffrée par `Sealer` (un secret) : elle ne sort jamais, même sous un champ que la définition ne connaît plus."""
    return isinstance(value, str) and value.startswith(SEALED_PREFIX)


def _extension_key(block: Any) -> str:
    """Ce qui identifie un bloc d'extension pour un habillage : son composant, son titre, ce qu'il reçoit (pas sa largeur, qu'on règle)."""
    return json.dumps([block.component, block.label, block.props], sort_keys=True, ensure_ascii=False)


def _amended_name(source: StoredDoc) -> str:
    """Le nom de l'amendement d'un document annulé : `FA-1` -> `FA-1-1`, et l'amendement `FA-1-1` -> `FA-1-2`."""
    m = _AMENDMENT.match(source.name) if source.amended_from else None
    return f"{m['root']}-{int(m['n']) + 1}" if m else f"{source.name}-1"


MAX_TX_DEPTH = 5  # profondeur des hooks en chaîne (un hook écrit un document soumis dont `on_update_after_submit` en écrit un autre…)


@dataclass
class _TxWrites:
    """Ce que les hooks ont écrit dans une transaction, pour l'après-commit (`DocumentService._settle`) : les événements des règles de notification,
    et les documents dont les hooks `after_insert` / `after_save` restent à appeler."""

    events: list[DocEvent] = field(default_factory=list)
    saved: list[tuple[CompiledDocType, StoredDoc, Mapping[str, Any] | None]] = field(default_factory=list)
    jobs: bool = False  # une tâche de fond a été déposée (`tx.enqueue`) : l'exécuteur est réveillé au commit

    def extend(self, other: _TxWrites) -> None:
        self.events += other.events
        self.saved += other.saved
        self.jobs = self.jobs or other.jobs


# Les champs qui REGROUPENT une somme (`tx.sum(…, by=)`) : une clé lue de la même façon sur les deux bases, c'est-à-dire une chaîne
# JSON — un texte, un choix, un lien, une date (forme canonique `AAAA-MM-JJ`). Ni un nombre (un nombre JSON revient en texte d'un
# côté, en nombre de l'autre), ni une case (absente, nulle et fausse sont un seul état pour `same_value`, trois clés pour un groupe),
# ni un lien DYNAMIQUE : sa valeur n'est qu'un nom, que deux types visés peuvent porter (le client et le fournisseur « ACME ») — leurs
# montants iraient sous une seule clé. Ajouter un type ici élargit un contrat publié ; en retirer un le casserait.
SUM_BY_TYPES = ("Text", "Select", "Link", "Date")


def _summable(compiled: CompiledDocType, field: Any, by: Any) -> FieldDef:
    """Le champ à sommer (un Decimal ou Currency du type) et, s'il y en a une, la clé qui regroupe (`SUM_BY_TYPES`) : la même règle pour
    `tx.sum` et pour `DocumentService.sum`. Rend le champ sommé, dont l'échelle fait celle du total."""
    target = compiled.definition.field_map.get(field) if isinstance(field, str) else None
    if target is None or target.fieldtype not in DECIMAL_TYPES:
        raise ValidationFailed(f"{compiled.definition.name}.{field} n'est pas un champ Decimal ou Currency : il ne se somme pas", code="not_summable")
    if by is not None:
        key = compiled.definition.field_map.get(by) if isinstance(by, str) else None
        if key is None or key.fieldtype not in SUM_BY_TYPES:
            raise ValidationFailed(
                f"{compiled.definition.name}.{by} ne regroupe pas une somme : il faut un champ {', '.join(SUM_BY_TYPES)}",
                code="not_groupable",
            )
    return target


def _exact_sum(values: Any, field: FieldDef) -> Decimal:
    """La somme EXACTE de valeurs brutes d'un champ Decimal ou Currency, à l'échelle que le champ déclare.

    En `Decimal`, valeur par valeur : le SUM du SQL passe par un double sous SQLite. Chaque valeur stockée se lit exactement (chaîne
    canonique) ; le total sort à l'échelle que le champ déclare AUJOURD'HUI (`quantize`, pas `canonical`, qui lèverait pour une valeur
    écrite quand le champ avait plus de décimales). Dans un contexte LARGE : le contexte par défaut arrondit à 28 chiffres significatifs,
    et une valeur fait déjà 18 chiffres (`decimals.MAX_DIGITS`) — additionner beaucoup de grands montants y perdrait des unités en
    silence, alors que `sum` promet un total EXACT. `MAX_DIGITS` de valeur + 20 chiffres de marge couvrent 10^20 lignes."""
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 20
        total = sum((Decimal(v) for v in values if v is not None), Decimal(0))
        return total.quantize(Decimal(1).scaleb(-int(field.decimals or 0)))


def _exact_sums(pairs: Any, field: FieldDef) -> dict[Any, Decimal]:
    """La même somme exacte, une par clé, en un seul passage sur les paires (clé, valeur brute) de `Query.grouped_values`.

    Un total COURANT par clé, jamais la liste de ses valeurs : la lecture tient déjà toutes les paires en mémoire (comme `sum` tient
    toutes ses valeurs), une seconde copie par clé la doublerait. Même contexte large et même échelle que `_exact_sum` ; une clé dont
    aucun document ne porte de montant vaut 0 à l'échelle du champ."""
    unit = Decimal(1).scaleb(-int(field.decimals or 0))
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 20
        totals: dict[Any, Decimal] = {}
        for key, value in pairs:
            totals[key] = totals.get(key, Decimal(0)) + (Decimal(value) if value is not None else Decimal(0))
        return {key: total.quantize(unit) for key, total in totals.items()}


class _Readings:
    """`HookReadings` : ce qu'un hook LIT dans la transaction ouverte par le service, sans le droit d'y écrire.

    C'est la moitié lecture de `_Transaction`, dont elle est la base : `validate`, `before_save` et `before_insert` la reçoivent
    (`HookEvent.find` / `.sum`), les hooks transactionnels l'ont à travers leur `tx`. Une seule implémentation, donc les mêmes
    filtres typés, la même limite et le même périmètre système partout.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext, q: Query, event: str) -> None:
        self._svc, self._ctx, self._q, self._event = service, ctx, q, event

    @cached_property
    def _system(self) -> RequestContext:
        """Les liens se vérifient comme le ferait le système : la cible doit exister, pas être lisible par celui qui soumet (un
        magasinier soumet une sortie sans avoir le droit de lire les articles). Construit à la première lecture : toute écriture
        passe par `_Readings`, même sans hook qui cherche quoi que ce soit."""
        return RequestContext.system(self._ctx.tenant_id, f"hook:{self._event}")

    @property
    def today(self) -> date:
        return self._svc._clock().astimezone(self._svc._timezone).date()

    async def get(self, doctype: str, name: str, *, lock: bool = False) -> dict[str, Any] | None:
        compiled = self._svc._doctype(doctype)
        if (source := self._svc._source(compiled)) is not None:
            found = await self._svc._peek(self._system, compiled, None, name, Scope.everything("read"), source)
            return self._svc._present(found) if found else None
        doc = await self._q.get(doctype, name, scope=Scope.everything("read"), lock=lock)
        return self._svc._present(doc) if doc else None

    def _searchable(self, doctype: str) -> CompiledDocType:
        compiled = self._svc._doctype(doctype)
        if self._svc._source(compiled) is not None:
            # Un type virtuel vit chez son plugin, pas dans cette transaction : ce qu'on y lirait ne serait pas « dans » la transaction.
            raise ValidationFailed(f"{compiled.definition.name} est un DocType virtuel : il ne se cherche pas dans une transaction", code="not_in_transaction")
        return compiled

    async def find(
        self, doctype: str, filters: Mapping[str, Any] | None = None, *, order_by: str = "name", descending: bool = False,
        limit: int = MAX_FIND, lock: bool = False,
    ) -> list[dict[str, Any]]:
        compiled = self._searchable(doctype)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_FIND:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_FIND}")
        if order_by not in SYSTEM_SORTABLE and order_by not in compiled.definition.field_map:
            raise ValidationFailed(f"tri impossible sur {order_by!r}")
        if compiled.definition.field_map.get(order_by) is not None and compiled.definition.field_map[order_by].fieldtype == "Table":
            raise ValidationFailed(f"tri impossible sur {order_by!r} : un champ Table n'a pas d'ordre")
        # Les MÊMES filtres typés que la liste et les agrégats : un seul interprète, pas un second qui divergerait.
        coerced = aggregation.validate_filters(compiled, filters)
        docs = await self._q.find(
            compiled.definition, filters=coerced, order_by=order_by, descending=descending, limit=limit, scope=Scope.everything("read"), lock=lock,
        )
        return [self._svc._present(d) for d in docs]

    @overload
    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: None = None) -> Decimal: ...
    @overload
    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str) -> dict[Any, Decimal]: ...
    async def sum(
        self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None,
    ) -> Decimal | dict[Any, Decimal]:
        compiled = self._searchable(doctype)
        target = _summable(compiled, field, by)
        coerced = aggregation.validate_filters(compiled, filters)
        if by is None:
            return _exact_sum(await self._q.field_values(compiled.definition, field, filters=coerced, scope=Scope.everything("read")), target)
        # UNE lecture pour toutes les clés : une somme par clé relirait tout le type autant de fois (le JSON n'est pas indexé) —
        # 440 lectures d'un grand livre de 40 000 écritures pour les comptes de gestion d'un plan SYSCOHADA, 20 s sous SQLite.
        return _exact_sums(await self._q.grouped_values(compiled.definition, field, by, filters=coerced, scope=Scope.everything("read")), target)


class _Transaction(_Readings):
    """`HookTransaction` : les écritures d'un hook transactionnel (`on_submit`, `on_cancel`…), dans la transaction ouverte par le service.

    Le service les a toutes sous la main (validation, liens, historique) : cette classe ne fait que les enchaîner dans l'ordre de
    `DocumentService._create` / `update`, sans permission (code de confiance). Le DocType écrit garde ses règles : ses hooks de confiance
    `validate`, `before_save` (et `before_insert` à la création) passent dans la transaction, `after_insert` / `after_save` après le commit,
    et `on_update_after_submit` quand on change un champ `allow_on_submit` d'un document soumis. Ses hooks `action:` (plugins sandboxés,
    hors transaction par construction) ne le peuvent pas : un tel type se refuse (`hook_not_supported`), plutôt que de s'écrire sans eux.

    Elle LIT par `_Readings`, dont elle hérite : `get`, `find` et `sum` sont les mêmes pour un hook qui écrit et pour un `before_save`.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext, q: Query, event: str, *, depth: int = 0) -> None:
        super().__init__(service, ctx, q, event)
        self._depth = depth
        self.writes = _TxWrites()  # ce que le hook a écrit : les règles de notification et les hooks `after_*` le voient APRÈS le commit, jamais avant

    @property
    def written(self) -> list[DocEvent]:
        return self.writes.events

    async def create(self, doctype: str, data: Mapping[str, Any], *, name: str | None = None) -> dict[str, Any]:
        compiled = self._writable(doctype)
        series = compiled.definition.series
        owner_named = compiled.definition.naming == "owner"
        # Le nom que les hooks du type voient : celui qu'on impose, sinon aucun pour une série (il n'existe qu'à l'insertion), comme pour un client.
        naming = compiled.definition.naming
        templated = naming if isinstance(naming, NamingTemplate) and not name else None
        known = name or (self._ctx.owner_id if owner_named else None if (series or templated) else secrets.token_hex(6))
        clean = await self._prepare(compiled, self._svc._with_today(compiled, data), None, known)
        if templated is not None:  # composé une fois les hooks du type passés, comme pour un client
            known = await self._svc._templated_name(self._q, compiled, templated, clean, None)
        if known is None and series:
            now = self._svc._clock().astimezone(self._svc._timezone)
            known = series.render(now, await self._q.next_number(doctype, series.key(now)))
        doc = await self._q.insert(doctype, known or secrets.token_hex(6), clean)
        await self._done(compiled, doc, None, "create")
        return self._svc._present(doc)

    async def enqueue(self, job: str, payload: Mapping[str, Any] | None = None, *, key: str | None = None, delay: float = 0.0) -> dict[str, Any]:
        """Dépose une tâche de fond DANS cette transaction (traoreera/doctype#71) : elle existe si et seulement si le document est
        validé. Un courriel « après soumission » ne part donc jamais pour un document resté brouillon, et n'est jamais perdu si le
        processus meurt juste après le commit — c'est l'exécuteur, plus tard, qui le prend dans la base."""
        if self._svc.jobs is None:
            raise DoctypeError("jobs_unavailable", "Les tâches de fond ne sont pas disponibles sur cette installation", status=503)
        made = await self._svc.jobs.enqueue_in(self._q._session, self._ctx.tenant_id, job, payload, key=key, owner=self._ctx.owner_id, delay=delay)
        self.writes.jobs = True  # au commit : réveiller l'exécuteur plutôt que d'attendre son prochain tour
        return made

    async def ensure(self, doctype: str, name: str, data: Mapping[str, Any]) -> bool:
        compiled = self._writable(doctype)
        clean = await self._prepare(compiled, self._svc._with_today(compiled, data), None, name)
        if not await self._q.insert_if_absent(doctype, name, clean):
            return False
        doc = await self._q.get(doctype, name, scope=Scope.everything("read"))
        assert doc is not None  # insérée à l'instant, dans cette transaction
        await self._done(compiled, doc, None, "create")
        return True

    async def update(self, doctype: str, name: str, data: Mapping[str, Any], version: int) -> dict[str, Any]:
        compiled = self._writable(doctype)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire pour une mise à jour", code="version_required")
        current = await self._q.get(doctype, name, scope=Scope.everything("read"))
        if current is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        # Soumis, un document ne laisse changer que ses champs `allow_on_submit` (le reste d'une facture est figé, son reste dû non) ; annulé, rien.
        after_submit = current.docstatus == SUBMITTED and bool(compiled.definition.editable_after_submit)
        if current.docstatus != DRAFT and not after_submit:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il n'est plus modifiable")
        clean = await self._prepare(compiled, data, current.data, name, frozen=after_submit)
        doc = await self._q.update(doctype, name, clean, version, scope=Scope.everything("write"), docstatus=current.docstatus)
        await self._done(compiled, doc, current.data, "update")
        if after_submit:
            self.writes.extend(
                await self._svc._tx_hooks(self._ctx, compiled, self._q, doc, "on_update_after_submit", old=current.data, depth=self._depth + 1)
            )
        return self._svc._present(doc)

    async def _done(self, compiled: CompiledDocType, doc: StoredDoc, old: Mapping[str, Any] | None, action: str) -> None:
        """Ce qui suit toute écriture : valeurs uniques, historique, et l'après-commit (règles de notification, hooks `after_*` du type)."""
        await self._unique(compiled, doc)
        await self._svc._record(self._q, self._ctx, compiled, doc, action, old, doc.data)
        self.writes.events.append(self._svc._doc_event(self._ctx, compiled, doc, action, old))
        self.writes.saved.append((compiled, doc, old))

    async def _unique(self, compiled: CompiledDocType, doc: StoredDoc) -> None:
        """Les valeurs `unique` d'un document écrit par un hook : une valeur déjà prise est un défaut du hook (500), comme tout document invalide écrit d'ici."""
        try:
            await self._svc._sync_unique(self._q, compiled, doc)
        except ValidationFailed as e:
            self._svc._log.error("hook wrote a duplicate", doctype=compiled.definition.name, errors=e.details)
            raise DoctypeError("hook_invalid_write", f"un hook a écrit un {compiled.definition.name} en double", status=500, details=e.details) from None

    async def _prepare(
        self, compiled: CompiledDocType, data: Mapping[str, Any], old: Mapping[str, Any] | None, name: str | None, *, frozen: bool = False,
    ) -> dict[str, Any]:
        """Schéma strict, hooks de confiance du type écrit, puis liens et fichiers ; le secret scellé à la fin. Un document invalide ici est un
        défaut du HOOK qui écrit, pas une saisie de l'utilisateur : 500, pas 422. Un REFUS d'un hook du type écrit (`DocumentValidationError`)
        reste ce qu'il est : il défait toute la transaction, comme ailleurs. `frozen` : un document soumis, dont seuls les champs `allow_on_submit`
        changent et qui ne relit plus ses liens (`fetch_from`), comme `DocumentService.update`."""
        def schema(d: Any, **_: Any) -> dict[str, Any]:
            return compiled.validate_data(dict(d))

        try:
            clean = schema(data)
            clean = await self._svc._trusted_phase(self._ctx, compiled, self._q, name, clean, old, schema)
            if frozen:
                self._svc._check_frozen(compiled, clean, old or {})  # après ses hooks : ni l'appelant ni un hook du type ne dégèle rien
            else:
                clean = await self._svc._fetched(self._system, self._q, compiled, clean, old)
            await self._svc._check_links(self._system, self._q, compiled, clean, old)
            await self._svc._check_files(self._q, compiled, clean, old)
        except DocumentValidationError:
            raise
        except ValidationFailed as e:
            self._svc._log.error("hook wrote an invalid document", doctype=compiled.definition.name, errors=e.details)
            raise DoctypeError(
                "hook_invalid_write", f"un hook a écrit un {compiled.definition.name} invalide", status=500, details=e.details
            ) from None
        return self._svc._seal(compiled, clean, old)

    def _writable(self, doctype: str) -> CompiledDocType:
        compiled = self._svc._doctype(doctype)
        if compiled.definition.source:
            raise DoctypeError(
                "hook_not_supported",
                f"{doctype} est un DocType virtuel (source externe) : un hook n'y écrit pas dans sa transaction, écrivez-le par l'API",
                status=500,
            )
        if any(ref.startswith("action:") for ref in compiled.definition.hooks.all_refs()):
            raise DoctypeError(
                "hook_not_supported",
                f"{doctype} déclare des hooks `action:` (plugins sandboxés, hors transaction) : un hook ne l'écrit pas dans sa transaction, écrivez-le par l'API",
                status=500,
            )
        self._svc._require_hooks(compiled)  # un hook du type écrit indisponible refuse l'écriture (503), jamais ne la laisse passer sans lui
        return compiled


class SystemReader:
    """Lecture SEULE des documents d'un tenant, en contexte système : ce que voit un plugin de confiance qui vérifie ou rapporte.

    Un contrôle (recalculer des soldes depuis le journal, comparer deux totaux) doit lire TOUS les documents du tenant, pas ceux
    qu'un utilisateur a le droit de voir. Le contexte système (D20) est fait pour cela : explicite, nommé par sa raison, et journalisé
    à chaque appel. Aucune écriture n'est exposée ici : un plugin qui doit écrire passe par un hook de transition (`HookTransaction`)
    ou par l'API avec l'identité d'un utilisateur.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext) -> None:
        self._svc, self._ctx = service, ctx

    async def get(self, doctype: str, name: str) -> dict[str, Any]:
        return await self._svc.get(self._ctx, doctype, name)

    async def list(self, doctype: str, **kw: Any) -> dict[str, Any]:
        return await self._svc.list(self._ctx, doctype, **kw)

    async def find(self, doctype: str, filters: Mapping[str, Any] | None = None, **kw: Any) -> list[dict[str, Any]]:
        """Tout ce qui répond, en une passe (`DocumentService.find`)."""
        return await self._svc.find(self._ctx, doctype, filters, **kw)

    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None) -> Any:
        """La somme exacte, regroupée par `by` (`DocumentService.sum`)."""
        return await self._svc.sum(self._ctx, doctype, field, filters, by=by)

    async def history(self, doctype: str, name: str, **kw: Any) -> dict[str, Any]:
        return await self._svc.history(self._ctx, doctype, name, **kw)

    async def secret(self, doctype: str, name: str, field: str) -> str | None:
        """Le secret d'un champ `Password`, EN CLAIR (`None` s'il n'est pas posé) : la seule porte vers un secret, réservée au code de confiance, journalisée."""
        compiled = self._svc._doctype(doctype)
        async with self._svc._query(self._ctx) as q:
            stored = await q.get(doctype, name, scope=Scope.everything("read"))
        if stored is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return self._svc.reveal_secret(self._ctx, compiled, stored.data, field)


class SystemReaders:
    """Le service exporté `doctype_documents` : `self.get_service("doctype_documents").system(tenant, "ma raison")`.

    Même confiance que `doctype_hooks` ou `doctype_registry` : n'importe quel plugin de confiance chargé dans le processus peut l'appeler
    (il pourrait de toute façon ouvrir la base lui-même). Le tenant est validé comme partout (`RequestContext.system`).
    """

    def __init__(self, service: DocumentService) -> None:
        self._svc = service

    def system(self, tenant_id: str, reason: str) -> SystemReader:
        return SystemReader(self._svc, RequestContext.system(tenant_id, reason))


class TenantDocumentProxy:
    """Lie les portes publiques de `DocumentService` au registre compilé pour le tenant de leur `RequestContext`."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def list_meta(self, ctx: RequestContext) -> list[dict[str, Any]]:
        service = await self._service.for_context(ctx)
        return await service.fetch_meta_list(ctx)

    async def for_context(self, ctx: RequestContext) -> DocumentService:
        return await self._service.for_context(ctx)

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._service, name)
        if name.startswith("_") or name == "for_context" or not inspect.iscoroutinefunction(target):
            return target

        async def invoke(*args: Any, **kwargs: Any) -> Any:
            ctx = args[0] if args and isinstance(args[0], RequestContext) else kwargs.get("ctx")
            if not isinstance(ctx, RequestContext):
                return await target(*args, **kwargs)
            service = await self._service.for_context(ctx)
            return await getattr(service, name)(*args, **kwargs)

        return invoke


class TenantServiceProxy:
    """Lie un service secondaire (fichiers, collaboration, impression) au registre du tenant de chaque opération."""

    def __init__(self, service: Any, documents: DocumentService) -> None:
        self._service, self._documents = service, documents

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._service, name)
        if name.startswith("_") or not inspect.iscoroutinefunction(target):
            return target

        async def invoke(*args: Any, **kwargs: Any) -> Any:
            ctx = args[0] if args and isinstance(args[0], RequestContext) else kwargs.get("ctx")
            if not isinstance(ctx, RequestContext):
                return await target(*args, **kwargs)
            service = copy(self._service)
            if getattr(service, "_docs", None) is self._documents:
                service._docs = await self._documents.for_context(ctx)
            for attr in ("_files", "_collab"):
                nested = getattr(service, attr, None)
                if nested is not None and not isinstance(nested, TenantServiceProxy) and hasattr(nested, "_docs"):
                    setattr(service, attr, TenantServiceProxy(nested, self._documents))
            return await getattr(service, name)(*args, **kwargs)

        return invoke
