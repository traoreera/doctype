"""Le catalogue des DocTypes : enregistrement, compilation, chargement de dossiers, attente des liens."""


import asyncio
from copy import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

import yaml

from xcore_doctype.core.builder import SYSTEM_FILTERS, CompiledDocType
from xcore_doctype.features import aggregation
from xcore_doctype.features.dashboards import MAX_BLOCKS, MAX_COMPOSED_BLOCKS, check_measured
from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.core.errors import InvalidDefinition, NotFound, ValidationFailed
from xcore_doctype.core.expr import ExprError
from xcore_doctype.features.extensions import Extension, merge, parse_extension, target_problem
from xcore_doctype.core.mapping import mappable_types, same_number_kind
from xcore_doctype.core.compute import compute_order, compute_problems, parse_compute
from xcore_doctype.features.printing.print_data import PrintSource, compile_source
from xcore_doctype.features.printing.template import parse_template, template_fields_problems
from xcore_doctype.core.schema import LINK_FILTER_REF, NAMING_FIELD_TYPES, PARENT_PREFIX, DocTypeDef, NamingTemplate, parse_definition
from xcore_doctype.features.reports import ReportRegistry
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.workspaces import WorkspaceContribution, WorkspaceDef, parse_contribution, parse_workspace, with_contributions

from .base import *  # noqa: F401,F403
from .base import _OWNER_RE  # noqa: F401
from .base import _SUFFIXES  # noqa: F401

from .validate import _Validate
from .workspaces import _Workspaces
from .print_templates import _PrintKit
from .extensions import _Extensions


class DocTypeRegistry(_Validate, _Workspaces, _PrintKit, _Extensions):
    def __init__(self) -> None:
        self._items: dict[str, CompiledDocType] = {}
        self._owners: dict[str, str] = {}  # DocType -> plugin propriétaire (absent : DocType de l'opérateur, `doctypes_dirs`)
        self._workspaces: dict[str, WorkspaceDef] = {}  # espace de travail -> définition (nom == module == plugin propriétaire)
        self._workspace_owners: dict[str, str] = {}
        # Extensions de DocType (D26) : la définition d'ORIGINE de chaque DocType, et ce que d'autres plugins y ajoutent (par DocType visé,
        # dans l'ordre de chargement). `_items` tient la FUSION compilée. Les extensions survivent au retrait du DocType visé : elles se
        # réappliquent quand son propriétaire le recharge.
        self._origins: dict[str, tuple[DocTypeDef, str]] = {}
        self._extensions: dict[str, list[Extension]] = {}
        # Contributions d'espace (D27) : module visé -> [(plugin, contribution)], dans l'ordre de chargement. Gardées si le module visé part.
        self._contributions: dict[str, list[tuple[str, WorkspaceContribution]]] = {}
        # Modules FRÈRES (`load_dir(…, peers=True)`) : des plugins qui se citent en cycle (accounts ↔ stock ↔ selling…) ne peuvent pas se
        # charger l'un après l'autre. Un parent dont la table enfant vient d'un frère pas encore chargé ATTEND ici (invisible, aucune écriture),
        # et s'enregistre à l'arrivée de cet enfant ; une définition dont un contrôle échoue à l'arrivée d'un frère est BRISÉE (écritures refusées).
        # Gabarits d'impression LIVRÉS par un plugin (process/impression.md §2) : (DocType, nom) -> (gabarit, source, propriétaire).
        # L'habillage d'une organisation, lui, vit en base et PRIME sur ceux-ci : il n'a rien à faire dans le registre.
        self._print_templates: dict[tuple[str, str], tuple[Any, str, str]] = {}
        # États : des données calculées par un plugin, qu'il imprime sans qu'elles soient un DocType (`print_data.py`, §15).
        # Nom `<plugin>.<état>` -> source compilée. Un gabarit livré peut viser un état comme il vise un type.
        self._print_sources: dict[str, PrintSource] = {}
        self._reports = ReportRegistry()  # rapports déclaratifs fournis par les plugins, sans SQL ni code exécutable
        self._waiting: dict[str, tuple[DocTypeDef, str, str | None]] = {}  # DocType -> (définition d'origine, source, propriétaire)
        self._broken: dict[str, list[str]] = {}
        self._peered: set[str] = set()  # chargés avec `peers=True` : eux seuls peuvent être incomplets (une cible absente ailleurs est une erreur de chargement)

    def clone(self) -> "DocTypeRegistry":
        """Copie le registre pour y ajouter une définition isolée (p. ex. un DocType propre à un tenant)."""
        cloned = copy(self)
        for name, value in vars(self).items():
            if isinstance(value, dict):
                setattr(cloned, name, value.copy())
            elif isinstance(value, set):
                setattr(cloned, name, value.copy())
        cloned._reports = self._reports.clone()
        return cloned
    def register(self, defn: DocTypeDef, *, source: str = "<code>", owner: str | None = None) -> CompiledDocType:
        """Enregistre un DocType. Les DocTypes enfants qu'il cite (champs Table) doivent l'être AVANT lui.

        `owner` : le plugin qui l'apporte. Son `module` DOIT alors être le nom de ce plugin : c'est lui qui déclare les grants
        du module à auth (`doctype_grants.for_plugin`), un plugin ne peut donc pas écrire des DocTypes dans le module d'un autre.
        """
        if defn.name in self._items or (defn.name in self._waiting and self._waiting[defn.name][1] != source):
            raise InvalidDefinition(f"{source}: DocType {defn.name!r} déjà défini")
        # Un DocType enfant n'a pas de `module` (il hérite de son parent, voir schema._child_rules) : il appartient au plugin qui l'apporte.
        if owner is not None and not defn.istable and defn.module != owner:
            raise InvalidDefinition(
                f"{source}: DocType {defn.name!r} : `module` doit être {owner!r} (le plugin qui l'apporte), pas {defn.module!r}"
            )
        # Ce que d'autres plugins ont ajouté à ce DocType avant qu'il (re)vienne : s'il ne s'applique plus, le chargement échoue (D26).
        for ext in self._extensions.get(defn.name, []):
            if (why := target_problem(defn, owner, ext.owner)) is not None:
                raise InvalidDefinition(f"{source}: {defn.name!r} est étendu par {ext.owner} ({ext.source}), ce qui n'est plus possible : {why}")
        compiled = self._compile(merge(defn, self._extensions.get(defn.name, [])), source)
        self._items[defn.name] = compiled
        self._origins[defn.name] = (defn, source)
        if owner is not None:
            self._owners[defn.name] = owner
        return compiled
    def origin(self, name: str) -> DocTypeDef:
        """La définition D'ORIGINE d'un type (son YAML), sans les extensions d'autres plugins (D26) : le constructeur de DocTypes part de là."""
        self.get(name)  # inconnu : la même erreur que partout
        return self._origins[name][0]
    def origins(self) -> list[tuple[DocTypeDef, str]]:
        """Toutes les définitions d'origine chargées, avec leur source (le registre d'essai du mode développeur les recharge)."""
        return list(self._origins.values())
    def with_custom_fields(self, name: str, added: Sequence[Mapping[str, Any]], options: Mapping[str, Sequence[str]] | None = None) -> CompiledDocType:
        """Le DocType vu par UNE organisation : sa définition, plus les champs qu'elle a ajoutés (process/programme.md §3.5).

        La fusion repasse par `parse_definition` puis par la compilation, comme une extension de plugin (D26) : toutes les règles
        du schéma s'appliquent au résultat, et le reste du moteur n'a pas à savoir qu'un champ vient d'une organisation. Une
        faute de définition sort donc ici, en `InvalidDefinition`, et l'appelant la rend à celui qui a enregistré l'habillage.
        """
        compiled = self.get(name)
        if not added and not options:
            return compiled
        raw = compiled.definition.model_dump(mode="json", exclude_none=True)
        raw["fields"] = [*raw["fields"], *[dict(f) for f in added]]
        for field in raw["fields"]:
            additions = (options or {}).get(field["fieldname"])
            if additions and field.get("fieldtype") == "Select":
                field["options"] = list(dict.fromkeys([*(field.get("options") or []), *additions]))
        return self._compile(parse_definition(raw, source=f"habillage de {name}"), f"habillage de {name}")
    def _compile(self, defn: DocTypeDef, source: str) -> CompiledDocType:
        """Compile une définition (l'origine, ou sa fusion avec des extensions) : lignes de tables, conditions, tableau de bord."""
        children: dict[str, DocTypeDef] = {}
        for f in defn.fields:
            if f.fieldtype != "Table":
                continue
            child = self._items.get(str(f.options))
            if child is None or not child.definition.istable:
                why = "inconnu (enregistrez-le avant celui-ci)" if child is None else "n'est pas un DocType enfant (`istable: true`)"
                raise InvalidDefinition(f"{source}: {defn.name}.{f.fieldname}: le DocType de lignes {f.options!r} {why}")
            if f.multiselect:
                links = [cf for cf in child.definition.fields if cf.fieldtype == "Link"]
                if len(child.definition.fields) != 1 or len(links) != 1:
                    raise InvalidDefinition(
                        f"{source}: {defn.name}.{f.fieldname}: une sélection multiple (`multiselect`) exige un DocType de lignes à UN seul champ, un Link ; "
                        f"{f.options!r} en a {len(child.definition.fields)}"
                    )
            children[child.definition.name] = child.definition
        try:
            compiled = CompiledDocType.compile(defn, children)
        except ExprError as e:  # une condition de ligne qui cite un champ du parent qui n'existe pas
            raise InvalidDefinition(f"{source}: {defn.name}: condition invalide dans une ligne : {e}") from None
        if defn.views is not None and defn.views.dashboard:
            # Les blocs d'un tableau de bord de DocType parlent de CE DocType : ses champs, ses filtres (le reste est dans `schema`).
            problems = []
            for i, block in enumerate(defn.views.dashboard):
                if block.type != "header":
                    problems += [f"views.dashboard.{i} ({block.label}): {p}" for p in check_measured(block, lambda n: compiled if n == defn.name else None, defn.name)]
            if problems:
                raise InvalidDefinition(f"{source}: {defn.name}:\n" + "\n".join(f"  - {p}" for p in problems))
        if defn.views is not None and defn.views.matrix is not None and defn.views.matrix.filters is not None:
            # Les filtres d'une matrice sont ceux de la liste : ils se valident contre le DocType COMPIlÉ (types, champs de lignes).
            try:
                aggregation.validate_filters(compiled, defn.views.matrix.filters)
            except ValidationFailed as e:
                raise InvalidDefinition(f"{source}: {defn.name}: views.matrix.filters: {e.message}") from None
        return compiled
    def load_dir(self, directory: Path, *, owner: str | None = None, peers: bool = False) -> list[str]:
        """Charge `*.yaml|*.yml|*.json`, SOUS-DOSSIERS COMPRIS. Une définition invalide fait échouer tout le chargement, ET n'en laisse aucune.

        Les DocTypes enfants passent d'abord : un parent compile ses lignes avec la définition de leur DocType. Ce tri
        porte sur TOUT l'arbre, et il suffit toujours : un enfant ne peut pas avoir de champ Table (tables imbriquées
        refusées, voir `schema`), c'est donc une feuille du graphe parent→enfant, qui ne peut pas avoir de cycle. Un jeu de
        DocTypes rangé en sous-dossiers (un par module, pour la lecture) se charge ainsi d'un seul appel, et un parent peut
        citer l'enfant d'un autre dossier sans que l'ordre des dossiers compte.

        Tout fichier de l'arbre est lu comme un DocType : les espaces de travail d'un plugin vivent à côté de son dossier
        de DocTypes (`load_workspaces`), jamais dedans.
        `owner` : voir `register`. `peers` : un parent dont la table enfant appartient à un module frère PAS ENCORE chargé attend
        (`_waiting`) au lieu d'échouer, et s'enregistre à l'arrivée de l'enfant (`settle`). Rend les noms ENREGISTRÉS.
        """
        if owner is not None and not _OWNER_RE.match(owner):
            raise InvalidDefinition(
                f"plugin {owner!r}: son nom ne peut pas servir de `module` (attendu : minuscules, chiffres et `_`, "
                "comme le premier segment d'un grant d'auth)"
            )
        directory = Path(directory)
        if not directory.is_dir():
            raise InvalidDefinition(f"dossier de DocTypes introuvable : {directory}")
        parsed = []
        for path in sorted(p for p in directory.rglob("*") if p.suffix in _SUFFIXES and p.is_file()):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
            except (OSError, ValueError, yaml.YAMLError) as e:
                raise InvalidDefinition(f"{path}: illisible ({e})") from e
            parsed.append((parse_definition(raw, source=str(path)), str(path)))
        loaded: list[str] = []
        parked: list[str] = []
        try:
            for defn, source in sorted(parsed, key=lambda item: not item[0].istable):  # tri stable : l'ordre des fichiers est gardé
                if peers and self._missing_children(defn):
                    self._park(defn, source, owner)
                    parked.append(defn.name)
                    continue
                loaded.append(self.register(defn, source=source, owner=owner).definition.name)
        except Exception:
            for name in loaded:  # tout ou rien : un dossier à moitié chargé laisserait des DocTypes sans leurs voisins
                self._remove(name)
            for name in parked:
                self._waiting.pop(name, None)
            raise
        if peers:
            self._peered.update(loaded + parked)
        return loaded

    # ── Modules frères (un plugin par module, liens en cycle) ─────────────
    def _missing_children(self, defn: DocTypeDef) -> list[str]:
        return [str(f.options) for f in defn.fields if f.fieldtype == "Table" and str(f.options) not in self._items]
    def _park(self, defn: DocTypeDef, source: str, owner: str | None) -> None:
        if defn.name in self._items or defn.name in self._waiting:
            raise InvalidDefinition(f"{source}: DocType {defn.name!r} déjà défini")
        if owner is not None and not defn.istable and defn.module != owner:
            raise InvalidDefinition(f"{source}: DocType {defn.name!r} : `module` doit être {owner!r} (le plugin qui l'apporte), pas {defn.module!r}")
        self._waiting[defn.name] = (defn, source, owner)
    def waiting(self) -> dict[str, list[str]]:
        """Les DocTypes qui attendent la table enfant d'un module frère : DocType -> tables manquantes."""
        return {name: self._missing_children(defn) for name, (defn, _, _) in sorted(self._waiting.items())}
    def owner_waiting(self, name: str) -> str | None:
        entry = self._waiting.get(name)
        return entry[2] if entry else None
    def waiting_definitions(self) -> list[DocTypeDef]:
        """Leurs définitions : un plugin déclare les grants de TOUS ses DocTypes à son chargement, y compris ceux qui attendent encore."""
        return [defn for defn, _, _ in self._waiting.values()]
    def settle(self) -> tuple[list[str], dict[str, list[str]]]:
        """Enregistre les parents dont toutes les tables sont maintenant chargées (jusqu'à ce que plus rien ne bouge). Un parent qui échoue
        alors (sa définition ne compile pas avec l'enfant arrivé) est BRISÉ, pas levé : le frère qui vient d'arriver n'en répond pas.
        Rend (enregistrés, brisés -> raisons)."""
        done: list[str] = []
        failed: dict[str, list[str]] = {}
        progress = True
        while progress:
            progress = False
            for name, (defn, source, owner) in list(self._waiting.items()):
                if self._missing_children(defn):
                    continue
                del self._waiting[name]
                progress = True
                try:
                    self.register(defn, source=source, owner=owner)
                except InvalidDefinition as e:
                    failed[name] = [str(e)]
                    continue
                done.append(name)
        return done, failed
    def citing(self, arrived: Sequence[str]) -> list[str]:
        """Les DocTypes enregistrés qui citent l'un de ces DocTypes (Link, ligne, DynamicLink par Select, `created_from`) : leurs contrôles
        dépendant de la cible (fetch_from, link_filters, unit_from, target_status, mappings) se refont à son arrivée."""
        wanted = set(arrived)
        out = []
        for name, compiled in self._items.items():
            if name in wanted:
                continue
            if self._cited_targets(compiled) & wanted:
                out.append(name)
        return sorted(out)
    def _cited_targets(self, compiled: CompiledDocType) -> set[str]:
        d = compiled.definition
        targets: set[str] = {m.source for m in d.created_from or []}
        for f in d.fields:
            if f.fieldtype == "Link":
                targets.add(str(f.options))
            elif f.fieldtype == "DynamicLink":
                holder = d.field_map.get(str(f.options))
                targets.update((holder.options if holder is not None and holder.fieldtype == "Select" else None) or [])
        return targets
    def mark_broken(self, name: str, problems: list[str]) -> None:
        """Pose (ou, vide, retire) la raison pour laquelle un DocType n'est plus écrivable depuis l'arrivée d'un frère."""
        if problems:
            self._broken[name] = problems
        else:
            self._broken.pop(name, None)
    def incomplete(self, name: str) -> list[str]:
        """Pourquoi on n'écrit pas encore ce DocType : les DocTypes qu'il cite et qui ne sont pas chargés (un module frère attendu), ou le
        contrôle qui a échoué à l'arrivée d'un frère. Vide : il est complet. Toute écriture d'un type incomplet est refusée (fermé, 503)."""
        if name in self._broken:
            return list(self._broken[name])
        compiled = self._items.get(name)
        if compiled is None or name not in self._peered:
            return []
        missing = {t for t in self._cited_targets(compiled) if t not in self._items}
        for child in compiled.children.values():
            for cf in child.fields:
                if cf.fieldtype == "Link" and str(cf.options) not in self._items:
                    missing.add(str(cf.options))
        return [f"DocType {t!r} pas encore chargé" for t in sorted(missing)]
    def load_reports(self, directory: Path, *, owner: str) -> list[str]:
        """Charge les rapports déclaratifs d'un plugin après ses DocTypes : `reports/*.yaml`, sans SQL ni code libre."""
        definitions = {name: compiled.definition for name, compiled in self._items.items()}
        return self._reports.load_dir(Path(directory), owner=owner, definitions=definitions)

    def reports(self) -> ReportRegistry:
        return self._reports

    def unregister_owner(self, owner: str) -> list[str]:
        """Retire les DocTypes et les espaces de travail qu'un plugin a apportés (à son `on_unload`). Les documents, eux, restent en base."""
        mine = [name for name, who in self._owners.items() if who == owner]
        for name in mine:
            self._remove(name)
        for name in [n for n, (_, _, who) in self._waiting.items() if who == owner]:
            del self._waiting[name]
            self._peered.discard(name)
        # Un parent d'un AUTRE plugin qui avait une table de celui-ci retourne en attente : il revient quand le plugin revient.
        for name, compiled in list(self._items.items()):
            if any(str(f.options) not in self._items for f in compiled.definition.fields if f.fieldtype == "Table"):
                defn, source = self._origins[name]
                who, peered = self._owners.get(name), name in self._peered
                self._remove(name)
                self._waiting[name] = (defn, source, who)
                if peered:
                    self._peered.add(name)
        self._broken = {n: why for n, why in self._broken.items() if n in self._items}
        for key in [k for k, (_, _, who) in self._print_templates.items() if who == owner]:
            del self._print_templates[key]
        for name in [n for n, s in self._print_sources.items() if s.owner == owner]:
            del self._print_sources[name]
        self._reports.unregister_owner(owner)
        self._drop_extensions(owner)
        for name in [n for n, who in self._workspace_owners.items() if who == owner]:
            self._workspaces.pop(name, None)
            self._workspace_owners.pop(name, None)
        for target in list(self._contributions):
            kept = [(o, c) for o, c in self._contributions[target] if o != owner]
            if kept:
                self._contributions[target] = kept
            else:
                del self._contributions[target]
        return sorted(mine)

    def referrers(self, target: str) -> list[Referrer]:
        """Les champs Link qui visent `target`, dans les documents ET dans les lignes de leurs tables (le sien compris).

        Les champs DynamicLink y sont TOUS : ils peuvent viser n'importe quel DocType, `type_field` dit au moment de chercher lequel.
        """
        out = []
        for name in self.names():
            compiled = self._items[name]
            if compiled.definition.istable:
                continue  # les lignes sont atteintes par le champ Table du parent, jamais seules
            for f in compiled.definition.fields:
                if f.fieldtype == "Link" and f.options == target:
                    out.append(Referrer(name, f.fieldname, blocks_cancel=f.blocks_cancel))
                elif f.fieldtype == "DynamicLink":
                    out.append(Referrer(name, f.fieldname, None, str(f.options), blocks_cancel=f.blocks_cancel))
                elif f.fieldtype == "Table":
                    child = compiled.children[str(f.options)]
                    for cf in child.fields:
                        if cf.fieldtype == "Link" and cf.options == target:
                            out.append(Referrer(name, cf.fieldname, f.fieldname, blocks_cancel=cf.blocks_cancel))
                        elif cf.fieldtype == "DynamicLink":
                            out.append(Referrer(name, cf.fieldname, f.fieldname, str(cf.options), blocks_cancel=cf.blocks_cancel))
        return out
    def get(self, name: str) -> CompiledDocType:
        try:
            return self._items[name]
        except KeyError:
            raise NotFound("doctype_not_found", f"DocType inconnu : {name!r}") from None
    def has(self, name: str) -> bool:
        """Le DocType est-il chargé ? (Un habillage enregistré peut citer le type d'un plugin parti depuis.)"""
        return name in self._items
    def names(self) -> list[str]:
        return sorted(self._items)
    def clear(self) -> None:
        self._peered.clear()
        self._waiting.clear()
        self._broken.clear()
        self._items.clear()
        self._owners.clear()
        self._workspaces.clear()
        self._workspace_owners.clear()
        self._origins.clear()
        self._extensions.clear()
        self._contributions.clear()


class DocTypeChannel:
    """Ce que voient les AUTRES plugins du registre : le service exporté `doctype_registry`.

    Un plugin métier qui déclare `requires: [xcore-doctype]` y apporte son dossier de DocTypes, puis le retire à son départ :

        # dans on_load (AVANT de demander ses grants à `doctype_grants`, pour qu'ils les incluent)
        self.get_service("doctype_registry").load_dir(self.ctx.name, Path(__file__).parent.parent / "doctypes")
        # dans on_unload
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)

    Le plugin passe SON nom (comme pour `doctype_hooks.register(owner=…)`) : tout DocType du dossier doit avoir `module: <ce nom>`.
    Les cibles de ses champs Link doivent déjà être chargées (les siennes, ou celles d'un plugin dont il dépend par `requires`) :
    xcore charge un plugin après ceux qu'il requiert, c'est ce qui donne l'ordre.
    Le registre n'est pas exposé : ni lecture des définitions compilées, ni retrait d'un DocType qu'on n'a pas apporté.
    """
