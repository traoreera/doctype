"""Habillages `dashboard` — extrait de `features/overrides.py` (découpe architecture.md §4)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence
from pydantic import TypeAdapter, ValidationError
from xcore_doctype.features.dashboards import MAX_BLOCKS, DashboardBlock, check_measured
from xcore_doctype.core.errors import ValidationFailed, said

from xcore_doctype.features.overrides._common import check_size


_DASHBOARD = TypeAdapter(list[DashboardBlock])



def validate_dashboard_override(compiled: Any, config: object) -> dict[str, Any]:
    """Valide l'habillage du tableau de bord d'un DocType et rend sa forme canonique (`{"blocks": [...]}`).

    Mêmes règles que `views.dashboard` d'une définition : en-têtes, cartes de chiffres et graphiques ; `doctype` n'y figure pas (c'est ce
    type-ci) ; chaque carte se mesure contre le type (champ connu, calcul permis, filtres valides). Un tableau vide n'est pas un habillage :
    pour retrouver le tableau généré, on retire l'habillage.
    """
    if not isinstance(config, dict):
        raise ValidationFailed("habillage de tableau de bord : le corps doit être un objet")
    check_size(config, "habillage de tableau de bord")
    unknown = set(config) - {"blocks"}
    if unknown:
        raise ValidationFailed(f"habillage de tableau de bord : clés inconnues {sorted(unknown)}")
    raw = config.get("blocks")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BLOCKS:
        raise ValidationFailed(f"habillage de tableau de bord : `blocks` est une liste de 1 à {MAX_BLOCKS} blocs (pour retrouver le tableau généré, retirez l'habillage)")
    try:
        blocks = _DASHBOARD.validate_python(raw)
    except ValidationError as e:
        shown = "; ".join(f"blocs.{'.'.join(str(x) for x in err['loc'])}: {said(err)}" for err in e.errors()[:5])
        raise ValidationFailed(f"habillage de tableau de bord invalide : {shown}") from e
    name = compiled.definition.name
    problems: list[str] = []
    for i, block in enumerate(blocks):
        if block.type in ("number_card", "chart"):
            problems += [f"blocs.{i} ({block.label}): {p}" for p in check_measured(block, lambda n: compiled if n == name else None, name)]
    if problems:
        raise ValidationFailed("habillage de tableau de bord invalide : " + "; ".join(problems))
    return {"blocks": [b.model_dump(mode="json", exclude_none=True) for b in blocks]}

def apply_dashboard_override(meta: dict[str, Any], config: Any, doctype: str) -> bool:
    """Remplace `views.dashboard` du méta rendu, en place. Un habillage devenu illisible est ignoré : le tableau d'origine reste (retourne `False`)."""
    blocks = config.get("blocks") if isinstance(config, dict) else None
    if not isinstance(blocks, list) or not blocks:
        return False
    try:
        checked = _DASHBOARD.validate_python(blocks)
    except ValidationError:
        return False
    views = meta.setdefault("views", {})
    views["dashboard"] = [
        {**b, "doctype": doctype} if b["type"] in ("number_card", "chart") else b for b in (c.model_dump(mode="json", exclude_none=True) for c in checked)
    ]
    return True


def _loose_key(block: Mapping[str, Any]) -> tuple[Any, ...]:
    """Ce qui identifie un bloc malgré les retouches de mise en page (largeur, couleur) ou de libellé résolu : pour retrouver sa place."""
    kind = block.get("type")
    if kind == "header" or kind == "paragraph":
        return (kind, block.get("text"))
    if kind == "card":
        return (kind, block.get("title"))
    if kind == "shortcut":
        return (kind, block.get("doctype"))
    return (kind, block.get("doctype"), block.get("label"))


def keep_hidden(base: Sequence[Mapping[str, Any]], shown: set[int], submitted: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Les blocs `submitted` (ce que l'utilisateur a vu et arrangé), PLUS ceux qu'il ne voit pas et que `base` contient.

    Il n'enregistre que ce qu'il voit : sans cela, enregistrer sa disposition effacerait, pour tout le monde, les blocs que ses droits lui
    cachent. Un bloc caché (`base[i]`, `i` hors de `shown`) retrouve sa place à côté de son voisin visible : après le bloc visible qui le
    précédait s'il est encore là, sinon avant celui qui le suivait, sinon à la fin. Il n'est jamais modifié : l'utilisateur ne le contrôle pas.
    """
    out = [dict(b) for b in submitted]
    keys = [_loose_key(b) for b in out]
    for i, hidden in enumerate(base):
        if i in shown:
            continue
        spot = None
        for j in range(i - 1, -1, -1):  # le voisin visible qui précédait
            if j in shown and _loose_key(base[j]) in keys:
                spot = keys.index(_loose_key(base[j])) + 1
                break
        if spot is None:
            for j in range(i + 1, len(base)):  # sinon celui qui suivait
                if j in shown and _loose_key(base[j]) in keys:
                    spot = keys.index(_loose_key(base[j]))
                    break
        if spot is None:
            spot = len(out)
        out.insert(spot, dict(hidden))
        keys.insert(spot, _loose_key(hidden))
    return out
