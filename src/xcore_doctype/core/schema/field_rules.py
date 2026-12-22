"""Ce qu'un champ exige de ses VOISINS et du DocType qui le porte (process/architecture.md).

`FieldDef._check` juge un champ seul ; ici il faut la définition entière : le Link que nomme un `fetch_from`, le champ qui dit la cible d'un
DynamicLink, les champs que lit une condition. Ce qui regarde un AUTRE DocType est plus haut encore, dans le registre. Vérifié au
chargement, jamais découvert à la première saisie."""

from __future__ import annotations

from typing import TYPE_CHECKING, Mapping

from xcore_doctype.core.expr import ExprError, compile_expr, referenced_fields
from xcore_doctype.core.schema.fields import DECIMAL_TYPES, FILE_TYPES, LINK_FILTER_REF, PARENT_PREFIX, ROW_PICKERS, FieldDef

if TYPE_CHECKING:  # pragma: no cover - doctype_def importe ce module
    from xcore_doctype.core.schema.doctype_def import DocTypeDef


def check_field_properties(defn: "DocTypeDef") -> None:
    """Les propriétés de champ, champ APRÈS champ : c'est le premier champ fautif qui est nommé, pas la première propriété."""
    by_name = defn.field_map
    for f in defn.fields:
        if defn.istable:
            _check_row_field(f)
        if defn.source is not None:
            _check_virtual_field(f)
        if f.allow_on_submit and not defn.submittable:
            raise ValueError(f"{f.fieldname}: `allow_on_submit` n'a de sens que pour un DocType `submittable: true`")
        if f.allow_on_submit and f.fetch_from is not None:
            raise ValueError(f"{f.fieldname}: `allow_on_submit` et `fetch_from` ne vont pas ensemble (un document soumis ne relit plus ses liens)")
        if f.fetch_from is not None:
            _check_fetch_link(f, by_name)
        if f.fieldtype == "DynamicLink":
            holder = by_name.get(str(f.options))
            if holder is None or holder.fieldtype not in ("Text", "Select"):
                raise ValueError(f"{f.fieldname}: DynamicLink `options` {f.options!r} doit nommer un champ Text ou Select de ce DocType (le nom du DocType visé)")
        _check_filter_sources(f, by_name)
        if f.picker_from is not None:
            _check_picker_source(f, by_name)


def _check_row_field(f: FieldDef) -> None:
    for prop in ("unique", "set_only_once", "allow_on_submit", "no_copy"):
        if getattr(f, prop):
            raise ValueError(f"istable: {f.fieldname}.{prop} : pas pris en charge dans les lignes (une ligne n'a pas d'identité propre)")
    if f.picker is not None and f.picker not in ROW_PICKERS:
        raise ValueError(f"istable: {f.fieldname}: `picker: {f.picker}` n'est pas pris en charge dans les lignes (permis : {', '.join(ROW_PICKERS)})")


def _check_virtual_field(f: FieldDef) -> None:
    for prop in ("unique", "allow_on_submit"):
        if getattr(f, prop):
            raise ValueError(f"source: {f.fieldname}.{prop} n'a pas de sens pour un DocType virtuel (le moteur ne stocke pas ses documents)")
    if f.fetch_from is not None or f.fieldtype == "DynamicLink":
        raise ValueError(f"source: {f.fieldname} ({'fetch_from' if f.fetch_from else 'DynamicLink'}) n'a pas de sens pour un DocType virtuel")


def _check_fetch_link(f: FieldDef, by_name: Mapping[str, FieldDef]) -> None:
    link = by_name.get(f.fetch_from.split(".")[0])
    if link is None or link.fieldtype != "Link":
        raise ValueError(f"{f.fieldname}: `fetch_from` {f.fetch_from!r} : {f.fetch_from.split('.')[0]!r} doit être un champ Link de ce DocType")
    if f.fieldtype in ("Table", "Password", *FILE_TYPES):
        raise ValueError(f"{f.fieldname}: un champ {f.fieldtype} ne peut pas être rempli par `fetch_from`")


def _check_filter_sources(f: FieldDef, by_name: Mapping[str, FieldDef]) -> None:
    # `link_filters: {champ: "$autre"}` : `$autre` est un champ de CE document (ou de cette ligne). Les champs de la CIBLE,
    # eux, sont vérifiés au chargement du registre (`registry._check_link_filters`), qui seul connaît les autres DocTypes.
    for key, value in (f.link_filters or {}).items():
        if not (isinstance(value, str) and value.startswith(LINK_FILTER_REF)):
            continue
        source = by_name.get(value[len(LINK_FILTER_REF):])
        if source is None:
            raise ValueError(f"{f.fieldname}: `link_filters.{key}` : {value!r} ne nomme aucun champ de ce DocType")
        if source.fieldtype in ("Table", "Password", *FILE_TYPES):
            raise ValueError(f"{f.fieldname}: `link_filters.{key}` : un champ {source.fieldtype} ne peut pas servir de valeur de filtre")


def _check_picker_source(f: FieldDef, by_name: Mapping[str, FieldDef]) -> None:
    source = by_name.get(str(f.picker_from))
    if source is None:
        raise ValueError(f"{f.fieldname}: `picker_from` {f.picker_from!r} ne nomme aucun champ de ce DocType")
    if source.fieldtype != "Text" or source.picker != "doctype":
        raise ValueError(f"{f.fieldname}: `picker_from` {f.picker_from!r} doit nommer un champ Text avec `picker: doctype` (celui où l'on choisit le type)")


def check_field_conditions(defn: "DocTypeDef") -> None:
    """`depends_on`, `mandatory_depends_on`, `read_only_depends_on` (D22) : elles se compilent, et ne lisent que ce qui se compare."""
    names = [f.fieldname for f in defn.fields]
    tables = {f.fieldname for f in defn.fields if f.fieldtype == "Table"}
    opaque = {f.fieldname for f in defn.fields if f.fieldtype in ("Password", "JSON")}
    decimals = {f.fieldname for f in defn.fields if f.fieldtype in DECIMAL_TYPES}
    for f in defn.fields:
        for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on"):
            src = getattr(f, kind)
            if src is None:
                continue
            try:
                # Une ligne peut lire son parent (`parent_purpose`) : ces noms-là ne se vérifient qu'à l'enregistrement du parent.
                used = referenced_fields(compile_expr(src, names, allow_prefix=PARENT_PREFIX if defn.istable else None))
            except ExprError as e:
                raise ValueError(f"{f.fieldname}.{kind}: {e}") from None
            if used & tables:
                raise ValueError(f"{f.fieldname}.{kind}: un champ Table ({', '.join(sorted(used & tables))}) n'a pas de valeur comparable")
            if used & opaque:
                raise ValueError(f"{f.fieldname}.{kind}: un champ Password ou JSON ({', '.join(sorted(used & opaque))}) n'a pas de valeur comparable")
            if used & decimals:
                # Une chaîne décimale ne se compare pas à un nombre sans perdre l'exactitude, et la grammaire est typée strictement.
                raise ValueError(f"{f.fieldname}.{kind}: un champ Decimal ({', '.join(sorted(used & decimals))}) ne peut pas servir dans une condition")
