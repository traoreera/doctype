"""Les index qu'un DocType déclare (`indexes:`, process/index-declares.md) : quels champs, et ce qu'une base sait vraiment indexer.

Un index est une liste ORDONNÉE de champs : il sert les lectures qui fixent les premiers et bornent le suivant. Il ne change jamais une
réponse, seulement le temps qu'elle prend : une déclaration n'est donc refusée que si elle est inutile ou dangereuse pour une ÉCRITURE.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import Field, StringConstraints

if TYPE_CHECKING:
    from xcore_doctype.core.schema.doctype_def import DocTypeDef

MAX_INDEXES = 6  # chaque index se paie à CHAQUE écriture du type
MAX_INDEX_FIELDS = 4
# PostgreSQL refuse une ligne dont l'entrée d'index dépasse 2704 octets : l'enregistrement échouerait. On garde une marge.
MAX_ENTRY_BYTES = 2600
_TENANT_BYTES = 63 * 4

# La place qu'une valeur peut prendre, en octets (quatre par caractère au pire). Seuls des types TEXTUELS à longueur bornée : leur lecture
# n'est pas une conversion, qui pourrait échouer sur une vieille valeur et bloquer alors toute écriture du document.
_TEXTUAL_BYTES = {"Link": 140 * 4, "DynamicLink": 140 * 4, "Date": 10, "Datetime": 20, "Time": 8, "Color": 7}
_FORMAT_BYTES = {"email": 254 * 4, "phone": 40, "ean13": 13, "upc": 12, "code39": 48, "code128": 48}
# Les colonnes système qu'une lecture filtre ou trie.
SYSTEM_INDEXABLE = {"docstatus": 2, "workflow_state": 60 * 4, "creation": 8, "modified": 8, "owner": 255 * 4}

IndexFields = Annotated[
    list[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]], Field(min_length=1, max_length=MAX_INDEX_FIELDS)
]


def _entry_bytes(defn: DocTypeDef, name: str) -> int:
    """La place maximale de ce champ dans une entrée d'index, ou `ValueError` s'il ne s'indexe pas."""
    if name in SYSTEM_INDEXABLE:
        return SYSTEM_INDEXABLE[name]
    field = next((f for f in defn.fields if f.fieldname == name), None)
    if field is None:
        raise ValueError(f"indexes: champ inconnu : {name!r}")
    if field.fieldtype in _TEXTUAL_BYTES:
        return _TEXTUAL_BYTES[field.fieldtype]
    if field.fieldtype == "Select":
        # Une organisation peut ajouter ses propres valeurs à la liste (80 caractères au plus) : on compte tout de suite la plus longue possible.
        return max(80 * 4, *(len(option.encode()) for option in field.options or [""]))
    if field.fieldtype == "Text" and field.format in _FORMAT_BYTES:
        return _FORMAT_BYTES[field.format]
    if field.fieldtype == "Text":
        raise ValueError(f"indexes: {name!r} est un texte libre, sans longueur maximale : une longue valeur ferait échouer l'enregistrement")
    raise ValueError(f"indexes: un champ {field.fieldtype} ne s'indexe pas ({name!r})")


def check_indexes(defn: DocTypeDef) -> None:
    if not defn.indexes:
        return
    if defn.istable or defn.single or defn.source is not None:
        raise ValueError("indexes: réservé à un type dont le moteur garde une liste de documents (ni enfant, ni unique, ni virtuel)")
    for fields in defn.indexes:
        if len(set(fields)) != len(fields):
            raise ValueError(f"indexes: un champ est cité deux fois dans {fields}")
        size = _TENANT_BYTES + sum(_entry_bytes(defn, name) for name in fields)
        if size > MAX_ENTRY_BYTES:
            raise ValueError(f"indexes: {fields} peut dépasser la taille d'une entrée d'index ({size} octets, au plus {MAX_ENTRY_BYTES})")
    for i, fields in enumerate(defn.indexes):
        for j, other in enumerate(defn.indexes):
            if i != j and other[: len(fields)] == fields:
                raise ValueError(f"indexes: {fields} est déjà servi par {other}")
