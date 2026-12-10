"""Les gabarits d'impression et leurs sources."""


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


class _PrintKit:
    def load_print_templates(self, directory: Path, *, owner: str) -> list[str]:
        """Charge les gabarits d'impression d'un plugin (`<plugin>/print/*.yaml`). Tout ou rien, comme `load_dir`.

        À appeler APRÈS `load_dir` : un gabarit vise un DocType chargé, et ses blocs visent ses champs. Les fautes
        sortent ICI (process/impression.md §8), jamais à la première impression.

        Un gabarit est identifié par (DocType, `name`) : deux plugins ne peuvent pas livrer le même « standard »
        pour le même type. L'habillage d'une organisation n'entre pas ici — il vit en base et prime au service.
        """
        if not _OWNER_RE.match(owner):
            raise InvalidDefinition(f"plugin {owner!r}: son nom ne peut pas apporter de gabarit d'impression")
        directory = Path(directory)
        if not directory.is_dir():
            raise InvalidDefinition(f"dossier de gabarits d'impression introuvable : {directory}")
        parsed: list[tuple[Any, str]] = []
        for path in sorted(p for p in directory.iterdir() if p.suffix in _SUFFIXES):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
            except (OSError, ValueError, yaml.YAMLError) as e:
                raise InvalidDefinition(f"{path}: illisible ({e})") from e
            template = parse_template(raw, source=str(path))
            compiled: Any = self._print_sources.get(template.doctype)  # un ÉTAT (`<plugin>.<état>`) se met en page comme un type
            if compiled is not None and compiled.owner != owner:
                raise InvalidDefinition(f"{path}: l'état {template.doctype!r} appartient au plugin {compiled.owner!r} : lui seul en livre les gabarits")
            if compiled is None:
                compiled = self._items.get(template.doctype)
            if compiled is None:
                raise InvalidDefinition(f"{path}: DocType ou état {template.doctype!r} inconnu (chargez-le avant, ou nommez-le dans `requires`)")
            d = compiled.definition
            if d.istable or d.single or d.source is not None:
                what = "enfant" if d.istable else ("unique" if d.single else "virtuel")
                raise InvalidDefinition(f"{path}: {template.doctype!r} est un DocType {what} : il ne s'imprime pas")
            key = (template.doctype, template.name)
            if key in self._print_templates:
                _, other, who = self._print_templates[key]
                raise InvalidDefinition(f"{path}: le gabarit {template.name!r} de {template.doctype!r} est déjà livré par {who} ({other})")
            if any(k == key for t, _ in parsed for k in [(t.doctype, t.name)]):
                raise InvalidDefinition(f"{path}: deux gabarits {template.name!r} pour {template.doctype!r} dans ce dossier")
            if problems := template_fields_problems(template, d, lambda f, c=compiled: c.children.get(str(c.definition.field_map[f].options))):
                raise InvalidDefinition(f"{path}: gabarit invalide :\n" + "\n".join(f"  - {p}" for p in problems))
            parsed.append((template, str(path)))
        for template, source in parsed:
            self._print_templates[(template.doctype, template.name)] = (template, source, owner)
        return [f"{t.doctype}:{t.name}" for t, _ in parsed]
    def load_print_sources(self, directory: Path, *, owner: str) -> list[str]:
        """Charge les ÉTATS d'un plugin (`<plugin>/print-sources/*.yaml`) : des schémas légers, pas des DocTypes (§15).

        Tout ou rien, comme `load_dir`. À appeler AVANT `load_print_templates`, dont les gabarits peuvent viser ces états.
        Un état porte le nom de son plugin (`<plugin>.<état>`) : un plugin ne décrit pas l'état d'un autre.
        """
        if not _OWNER_RE.match(owner):
            raise InvalidDefinition(f"plugin {owner!r}: son nom ne peut pas apporter d'état imprimable")
        directory = Path(directory)
        if not directory.is_dir():
            raise InvalidDefinition(f"dossier d'états imprimables introuvable : {directory}")
        parsed: dict[str, PrintSource] = {}
        for path in sorted(p for p in directory.iterdir() if p.suffix in _SUFFIXES):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
            except (OSError, ValueError, yaml.YAMLError) as e:
                raise InvalidDefinition(f"{path}: illisible ({e})") from e
            made = compile_source(raw, owner=owner, source=str(path))
            if made.name in parsed or made.name in self._print_sources:
                raise InvalidDefinition(f"{path}: l'état {made.name!r} est déjà déclaré")
            parsed[made.name] = made
        self._print_sources.update(parsed)
        return sorted(parsed)
    def register_print_source(self, raw: object, *, owner: str) -> PrintSource:
        """Un état déclaré en CODE (le schéma est un dict) : pour un plugin qui construit ses colonnes au chargement."""
        if not _OWNER_RE.match(owner):
            raise InvalidDefinition(f"plugin {owner!r}: son nom ne peut pas apporter d'état imprimable")
        made = compile_source(raw, owner=owner, source=f"état de {owner}")
        if made.name in self._print_sources:
            raise InvalidDefinition(f"l'état {made.name!r} est déjà déclaré")
        self._print_sources[made.name] = made
        return made
    def print_source(self, name: str) -> PrintSource | None:
        return self._print_sources.get(name)
    def print_sources(self) -> list[PrintSource]:
        return [self._print_sources[n] for n in sorted(self._print_sources)]
    def print_templates(self, doctype: str) -> list[Any]:
        """Les gabarits LIVRÉS pour ce type, par nom. Le service y ajoute l'habillage de l'organisation et, à défaut, le gabarit fabriqué."""
        return [t for (dt, _), (t, _, _) in sorted(self._print_templates.items()) if dt == doctype]
    def print_template(self, doctype: str, name: str) -> Any | None:
        found = self._print_templates.get((doctype, name))
        return found[0] if found else None
