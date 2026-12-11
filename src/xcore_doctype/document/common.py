"""Les constantes, les petits utilitaires et les helpers module de document/ (process/architecture.md)."""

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
MAX_TREE_DEPTH = 200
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


# Revalide une valeur (schéma strict, puis périmètre d'écriture) et retourne les données à stocker. `old` n'est fourni
# que pour l'entrée d'un CLIENT : il active `read_only_depends_on`, qu'un hook a le droit de contourner. `rules` (l'habillage
# de l'organisation : obligatoire, lecture seule) aussi, pour l'entrée d'un client seulement.
Finalize = Callable[..., dict[str, Any]]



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

