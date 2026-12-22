"""Habillages `workspace` — extrait de `features/overrides.py` (découpe architecture.md §4)."""

from __future__ import annotations

from typing import Any
from xcore_doctype.features.dashboards import check_measured
from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.features.workspaces import WorkspaceDef, parse_workspace

from xcore_doctype.features.overrides._common import check_size


def validate_workspace_override(registry: Any, name: str, config: object) -> dict[str, Any]:
    """Valide le corps d'un habillage d'espace (`config`) et rend sa forme canonique (sans `schema_version`/`name`).

    Mêmes contrôles que `DocTypeRegistry.load_workspaces` : chaque bloc vise un DocType chargé qui n'est pas une table enfant, et
    chaque carte/graphique se mesure contre le DocType visé.
    """
    if not isinstance(config, dict):
        raise ValidationFailed("habillage d'espace : le corps doit être un objet")
    check_size(config, "habillage d'espace")
    if "name" in config or "schema_version" in config:
        raise ValidationFailed("habillage d'espace : `name` et `schema_version` viennent de la cible, pas du corps")
    raw = {"schema_version": 1, "name": name, **config}
    try:
        ws = parse_workspace(raw, source=f"habillage de {name!r}")
    except Exception as e:  # InvalidDefinition porte déjà un message lisible
        raise ValidationFailed(str(e)) from e
    problems: list[str] = []
    for target in ws.doctypes():
        item = registry.get(target) if target in registry.names() else None
        if item is None:
            problems.append(f"bloc qui vise un DocType inconnu : {target!r}")
        elif item.definition.istable:
            problems.append(f"bloc qui vise {target!r} : c'est un DocType enfant")
    for i, block in enumerate(ws.blocks):
        if block.type in ("number_card", "chart") or (block.type == "quick_list" and block.doctype in registry.names()):
            resolve = lambda t: registry.get(t) if t in registry.names() else None  # noqa: E731
            problems += [f"blocs.{i} ({getattr(block, 'label', '')}): {p}" for p in check_measured(block, resolve, None)]
    if problems:
        raise ValidationFailed("habillage d'espace invalide : " + "; ".join(problems))
    body = ws.model_dump(mode="json", exclude_none=True)
    body.pop("schema_version", None)
    body.pop("name", None)
    return body


def workspace_from_override(name: str, config: Any) -> WorkspaceDef | None:
    """Rend l'espace décrit par un habillage stocké, ou `None` s'il n'est plus valide (le YAML d'origine reprend la main)."""
    if not isinstance(config, dict):
        return None
    try:
        return parse_workspace({"schema_version": 1, "name": name, **config}, source=f"habillage de {name!r}")
    except Exception:
        return None


