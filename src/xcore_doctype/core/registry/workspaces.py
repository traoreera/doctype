"""Les espaces de travail : chargement, contributions, couche organisation."""


import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

import yaml

from xcore_doctype.core.builder import SYSTEM_FILTERS, CompiledDocType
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
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.workspaces import WorkspaceContribution, WorkspaceDef, parse_contribution, parse_workspace, with_contributions

from .base import *  # noqa: F401,F403
from .base import _OWNER_RE  # noqa: F401
from .base import _SUFFIXES  # noqa: F401


class _Workspaces:
    # ── Espaces de travail ────────────────────────────────────
    def load_workspaces(self, directory: Path, *, owner: str) -> list[str]:
        """Charge les espaces de travail d'un plugin (`*.yaml|yml|json`). Tout ou rien, comme `load_dir`.

        Règles : le NOM de l'espace est le module, donc le nom du plugin (il ne peut pas prendre la page d'un autre module) ; chaque
        raccourci vise un DocType déjà chargé (le sien, ou celui d'un plugin dont il dépend), jamais une table de lignes.
        Un fichier qui porte `contributes_to` au lieu de `name` ajoute ses blocs à l'espace d'un AUTRE module (D27) ; il est rendu
        sous la forme `+<module>` dans la liste retournée.
        """
        if not _OWNER_RE.match(owner):
            raise InvalidDefinition(f"plugin {owner!r}: son nom ne peut pas servir de module d'espace de travail")
        directory = Path(directory)
        if not directory.is_dir():
            raise InvalidDefinition(f"dossier d'espaces de travail introuvable : {directory}")
        parsed: list[WorkspaceDef] = []
        contributed: list[WorkspaceContribution] = []
        for path in sorted(p for p in directory.iterdir() if p.suffix in _SUFFIXES):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
            except (OSError, ValueError, yaml.YAMLError) as e:
                raise InvalidDefinition(f"{path}: illisible ({e})") from e
            if isinstance(raw, dict) and "contributes_to" in raw:
                # D27 : des blocs pour l'espace d'un AUTRE module.
                contribution = parse_contribution(raw, source=str(path))
                target = contribution.contributes_to
                if target == owner:
                    raise InvalidDefinition(f"{path}: `contributes_to` vise le module du plugin lui-même : mettez ces blocs dans son espace")
                if not self._module_exists(target):
                    raise InvalidDefinition(f"{path}: `contributes_to` vise un module inconnu {target!r} (son plugin doit être chargé avant : `requires`)")
                if any(o == owner for o, _ in self._contributions.get(target, [])) or any(c.contributes_to == target for c in contributed):
                    raise InvalidDefinition(f"{path}: ce plugin contribue déjà à l'espace {target!r} (une contribution par module)")
                if problems := self._block_problems(contribution):
                    raise InvalidDefinition(f"{path}: " + "; ".join(problems))
                base = len(self._workspaces[target].blocks) if target in self._workspaces else 0
                total = base + sum(len(c.blocks) for c in self.contributions_to(target)) + len(contribution.blocks)
                if total > MAX_COMPOSED_BLOCKS:
                    raise InvalidDefinition(f"{path}: l'espace {target!r} dépasserait {MAX_COMPOSED_BLOCKS} blocs avec cette contribution")
                contributed.append(contribution)
                continue
            ws = parse_workspace(raw, source=str(path))
            if len(ws.blocks) > MAX_BLOCKS:
                raise InvalidDefinition(f"{path}: un fichier d'espace a au plus {MAX_BLOCKS} blocs (il en a {len(ws.blocks)})")
            if ws.name != owner:
                raise InvalidDefinition(f"{path}: `name` doit être {owner!r} (le plugin qui l'apporte), pas {ws.name!r}")
            if ws.name in self._workspaces or any(p.name == ws.name for p in parsed):
                raise InvalidDefinition(f"{path}: espace de travail {ws.name!r} déjà défini")
            if problems := self._block_problems(ws):
                raise InvalidDefinition(f"{path}: " + "; ".join(problems))
            parsed.append(ws)
        for ws in parsed:
            self._workspaces[ws.name] = ws
            self._workspace_owners[ws.name] = owner
        for contribution in contributed:
            self._contributions.setdefault(contribution.contributes_to, []).append((owner, contribution))
        return [ws.name for ws in parsed] + [f"+{c.contributes_to}" for c in contributed]
    def _module_exists(self, module: str) -> bool:
        """Un module « existe » s'il a un espace déclaré ou au moins un DocType qui lui fabrique son espace."""
        # (Un réglage, `single`, ne fait pas d'espace : un module qui n'a que des réglages n'en montre aucun, une contribution y serait perdue.)
        return module in self._workspaces or any(
            (c.definition.module or "other") == module and not c.definition.istable and not c.definition.single for c in self._items.values()
        )
    def _block_problems(self, ws: WorkspaceDef | WorkspaceContribution) -> list[str]:
        """Ce que les blocs d'un espace (ou d'une contribution) visent doit exister : DocTypes chargés, champs et filtres des mesures."""
        problems = []
        for target in ws.doctypes():
            item = self._items.get(target)
            if item is None and target in self._waiting:
                continue  # attend la table d'un module frère : invisible jusqu'à son arrivée (comme un DocType non chargé)
            if item is None:
                problems.append(f"bloc qui vise un DocType inconnu : {target!r}")
            elif item.definition.istable:
                problems.append(f"bloc qui vise {target!r} : c'est un DocType enfant (ses lignes n'ont pas de liste)")
        for i, block in enumerate(ws.blocks):
            # Un bloc qui calcule se juge contre son DocType. Celui qui ATTEND la table d'un module frère n'est pas encore compilé : ses
            # champs ne se jugent pas, et le bloc reste invisible jusqu'à son arrivée (`registry.has`), comme un raccourci — sinon un
            # espace qui compte les brouillons d'un tel type ferait échouer son plugin selon l'ORDRE de chargement des modules.
            if block.type in ("number_card", "chart", "quick_list") and getattr(block, "doctype", None) in self._waiting:
                continue
            if block.type in ("number_card", "chart"):  # (les autres sont contrôlés plus haut, par `doctypes()`)
                problems += [f"blocs.{i} ({block.label}): {p}" for p in check_measured(block, self._items.get, None)]
            elif block.type == "quick_list" and block.doctype in self._items:
                problems += [f"blocs.{i} ({block.label}): {p}" for p in check_measured(block, self._items.get, None)]
        return problems
    def contributions_to(self, module: str) -> list[WorkspaceContribution]:
        """Les blocs que d'autres plugins ajoutent à l'espace de `module`, dans l'ordre de chargement."""
        return [c for _, c in self._contributions.get(module, [])]
    def workspaces(self) -> list[WorkspaceDef]:
        """Dans l'ordre de la barre latérale : `order`, puis le libellé. Chacun suivi des blocs que d'autres plugins y ajoutent (D27)."""
        return [
            with_contributions(w, self.contributions_to(w.name))
            for w in sorted(self._workspaces.values(), key=lambda w: (w.order, w.label.lower()))
        ]
    def owner_of(self, name: str) -> str | None:
        return self._owners.get(name)
    def _remove(self, name: str) -> None:
        self._items.pop(name, None)
        self._owners.pop(name, None)
        self._origins.pop(name, None)
        self._broken.pop(name, None)
        self._peered.discard(name)

