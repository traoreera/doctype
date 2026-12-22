"""Les helpers module du registre (process/architecture.md)."""


import re
from dataclasses import dataclass
from typing import Any


from xcore_doctype.core.builder import SYSTEM_FILTERS


_SUFFIXES = {".yaml", ".yml", ".json"}


@dataclass(frozen=True, slots=True)
class Referrer:
    """Un champ Link qui pointe vers un DocType : où chercher les documents qui empêchent une suppression.

    `table` : le champ Table de `doctype` dont les LIGNES portent le Link (`fieldname` est alors un champ du DocType enfant) ;
    `None` pour un Link du document lui-même.
    """

    doctype: str
    fieldname: str
    table: str | None = None
    # Un champ DynamicLink : le champ (du document ou de la ligne) qui dit DANS quel DocType chercher. `None` pour un Link ordinaire.
    type_field: str | None = None
    # Faux pour un lien `blocks_cancel: false` : une simple référence, qui n'empêche pas d'ANNULER sa cible (elle empêche toujours de la supprimer).
    blocks_cancel: bool = True

    def key(self) -> tuple[Any, ...]:
        """La forme que `Query.references_to` / `referrers_of` attendent : 3 éléments, 4 avec un champ de type."""
        base = (self.doctype, self.fieldname, self.table)
        return base if self.type_field is None else (*base, self.type_field)


# Les types dont un champ `fetch_from` peut recevoir la valeur : des valeurs simples que la cible a déjà validées (jamais un fichier, un secret, un lien ni un tableau).
FETCHABLE_TYPES = (
    "Text", "LongText", "Select", "Number", "Int", "Percent", "Rating", "Decimal", "Currency", "Date", "Datetime", "Time", "Duration",
    "Boolean", "Color", "Code", "TextEditor",
)


def _filter_incompatible(filtered: Any, source: Any, key: str) -> str | None:
    """Pourquoi la valeur du champ `source` ne peut pas filtrer le champ `filtered` de la cible, ou `None`.

    `filtered` vaut `None` pour un filtre système (`name`, `docstatus`, `owner`…), qui attend alors un texte, un entier ou un booléen.
    """
    if filtered is None:
        expected = SYSTEM_FILTERS.get(key)  # `name` (Text), `docstatus` (Number) : les seuls champs filtrables qui ne sont pas déclarés
        return None if expected is None or source.fieldtype == expected else f"{key} attend un {expected}, pas un {source.fieldtype}"
    if source.fieldtype != filtered.fieldtype:
        return f"{key} est un {filtered.fieldtype} chez la cible, le champ qui le filtre est un {source.fieldtype}"
    if filtered.fieldtype == "Link" and source.options != filtered.options:
        return f"{key} vise {filtered.options!r}, le champ qui le filtre vise {source.options!r}"
    if filtered.fieldtype == "Select" and not set(source.options or []) <= set(filtered.options or []):
        return f"{key} ne propose pas toutes les valeurs du champ qui le filtre"
    if filtered.fieldtype in ("Decimal", "Currency") and filtered.decimals != source.decimals:
        return f"{key} a {filtered.decimals} décimales, le champ qui le filtre en a {source.decimals}"
    return None


def fetch_incompatible(dest: Any, source: Any) -> str | None:
    """Pourquoi `dest` ne peut pas recevoir la valeur de `source` (copiée telle quelle), ou `None`. Une copie refusée à l'écriture serait découverte à la première saisie."""
    if dest.fieldtype not in FETCHABLE_TYPES:
        return f"un champ {dest.fieldtype} ne peut pas être rempli par fetch_from"
    if source.fieldtype != dest.fieldtype and not (dest.fieldtype == "Text" and source.fieldtype == "Select"):
        return f"{dest.fieldtype} ne reçoit pas un {source.fieldtype}"
    if dest.fieldtype in ("Decimal", "Currency") and dest.decimals != source.decimals:
        return f"décimales différentes ({dest.decimals} contre {source.decimals} dans la source)"
    if dest.fieldtype == "Select" and not set(source.options or []) <= set(dest.options or []):
        return "le Select ne propose pas toutes les valeurs de la source"
    if dest.fieldtype == "Rating" and dest.stars != source.stars:
        return f"nombre d'étoiles différent ({dest.stars} contre {source.stars})"
    if dest.fieldtype == "Text" and dest.format is not None and dest.format != getattr(source, "format", None):
        return f"le format {dest.format!r} n'est pas celui de la source"
    return None


# Un plugin propriétaire donne son nom au `module` de ses DocTypes, donc au premier segment de leurs grants (`sales:customer:read`) :
# même forme que pour `rbac.declare` (voir schema._Module). Un plugin au nom tiré (`my-sales`) ne peut donc pas en posséder.
_OWNER_RE = re.compile(r"^[a-z0-9_]+$")


