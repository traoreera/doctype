"""Habillages `print` — extrait de `features/overrides.py` (découpe architecture.md §4)."""

from __future__ import annotations

from typing import Any
from xcore_doctype.core.errors import InvalidDefinition, ValidationFailed

from xcore_doctype.features.overrides._common import check_size


def validate_print_override(compiled: Any, config: object) -> dict[str, Any]:
    """Valide le gabarit d'impression d'une ORGANISATION et rend sa forme canonique (process/impression.md §2).

    Les mêmes règles qu'un gabarit livré par un plugin, à la lettre : un seul contrôle, `printing`. C'est ce qui
    garantit qu'un gabarit édité à l'écran ne peut pas être moins sûr qu'un gabarit versionné — en particulier le
    refus des URL externes et des champs qui ne s'impriment pas (§6, §8).
    """
    from xcore_doctype.features.printing import parse_template, template_fields_problems

    if not isinstance(config, dict):
        raise ValidationFailed("gabarit d'impression : le corps doit être un objet")
    check_size(config, "gabarit d'impression")
    definition = compiled.definition
    # Le `doctype` n'est pas celui que le client dit : c'est celui de la cible, sinon on imprimerait un autre type.
    raw = {**config, "schema_version": 1, "doctype": definition.name}
    try:
        template = parse_template(raw, source="gabarit d'impression")
    except InvalidDefinition as e:
        raise ValidationFailed(str(e)) from None
    problems = template_fields_problems(
        template, definition, lambda f: compiled.children.get(str(definition.field_map[f].options))
    )
    if problems:
        raise ValidationFailed("gabarit d'impression invalide : " + "; ".join(problems[:5]))
    return template.model_dump(mode="json", exclude_none=True)

