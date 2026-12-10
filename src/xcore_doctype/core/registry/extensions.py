"""Les extensions de DocType (D26)."""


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


class _Extensions:
    # ── Extensions de DocType (D26) ───────────────────────────
    def load_extensions(self, directory: Path, *, owner: str) -> list[str]:
        """Charge les extensions d'un plugin (`*.yaml|yml|json`) : des champs et des hooks ajoutés aux DocTypes d'AUTRES plugins.

        Tout ou rien : si une seule ne s'applique pas, aucune ne reste. Retourne les DocTypes étendus. À appeler APRÈS `load_dir` (un champ
        ajouté peut viser un DocType du plugin) ; les DocTypes visés doivent être chargés (ceux d'un plugin dont il dépend, par `requires`).
        """
        if not _OWNER_RE.match(owner):
            raise InvalidDefinition(f"plugin {owner!r}: son nom ne peut pas préfixer des champs ajoutés (attendu : minuscules, chiffres et `_`)")
        directory = Path(directory)
        if not directory.is_dir():
            raise InvalidDefinition(f"dossier d'extensions introuvable : {directory}")
        parsed: list[Extension] = []
        for path in sorted(p for p in directory.iterdir() if p.suffix in _SUFFIXES):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
            except (OSError, ValueError, yaml.YAMLError) as e:
                raise InvalidDefinition(f"{path}: illisible ({e})") from e
            ext = Extension(owner, parse_extension(raw, owner=owner, source=str(path)), str(path))
            target = ext.definition.doctype
            compiled = self._items.get(target)
            why = None
            if compiled is None:
                why = "DocType inconnu (son plugin doit être chargé avant : `requires`)"
            elif (problem := target_problem(compiled.definition, self._owners.get(target), owner)) is not None:
                why = problem
            elif any(x.owner == owner for x in self._extensions.get(target, [])) or any(x.definition.doctype == target for x in parsed):
                why = "ce plugin l'étend déjà (une extension par DocType)"
            if why is not None:
                raise InvalidDefinition(f"{path}: extension de {target!r} : {why}")
            parsed.append(ext)
        before = {x.definition.doctype: (self._items[x.definition.doctype], list(self._extensions.get(x.definition.doctype, []))) for x in parsed}
        try:
            for ext in parsed:
                target = ext.definition.doctype
                origin, source = self._origins[target]
                chain = [*self._extensions.get(target, []), ext]
                self._items[target] = self._compile(merge(origin, chain), source)
                self._extensions[target] = chain
            self.validate_links(list(before))  # un Link ajouté vise un DocType chargé, un `fetch_from` un champ qui existe…
        except Exception:
            for target, (compiled, chain) in before.items():
                self._items[target] = compiled
                if chain:
                    self._extensions[target] = chain
                else:
                    self._extensions.pop(target, None)
            raise
        return sorted(before)
    def _drop_extensions(self, owner: str) -> None:
        """Retire les extensions d'un plugin et recompile les DocTypes qu'elles visaient (s'ils sont là)."""
        for target in [t for t, chain in self._extensions.items() if any(x.owner == owner for x in chain)]:
            chain = [x for x in self._extensions[target] if x.owner != owner]
            if chain:
                self._extensions[target] = chain
            else:
                self._extensions.pop(target)
            if target in self._origins:
                origin, source = self._origins[target]
                try:
                    self._items[target] = self._compile(merge(origin, chain), source)
                except InvalidDefinition:
                    # Une autre extension citait un champ de celle-ci (une condition…) : on garde la fusion d'avant. Ses hooks, dont le
                    # plugin vient de partir, font REFUSER les sauvegardes (503) : jamais une règle silencieusement oubliée.
                    pass
    def extensions_of(self, doctype: str) -> list[dict[str, Any]]:
        """Qui étend ce DocType, et avec quoi : `[{plugin, label, fields, hooks}]` (pour `/meta` et les messages)."""
        return [
            {"plugin": x.owner, "label": x.definition.label, "fields": [f.fieldname for f in x.definition.fields],
             "hooks": x.definition.hooks.all_refs()}
            for x in self._extensions.get(doctype, [])
        ]
