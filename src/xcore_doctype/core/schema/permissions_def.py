"""Les modèles de PERMISSIONS d'une définition (process/architecture.md)."""


from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Iterable, Iterator

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.core.expr import compile_expr, referenced_fields
from xcore_doctype.core.schema.fields import CONVENTION, FieldDef, LINK_FILTER_REF, MatchRule, TENANT_OWNER_ROLE
from .fields import _ACTIONS, _CONVENTION_LABEL, _DocTypeName, _FieldGrant, _Fieldname, _FIELDNAME_RE, _Grant, _Module, _PrincipalAttr  # noqa: F401

if TYPE_CHECKING:  # pragma: no cover - doctype_def importe ce module
    from xcore_doctype.core.schema.doctype_def import DocTypeDef


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def conventional_grant(module: str, doctype: str, action: str) -> str:
    return f"{module}:{slugify(doctype)}:{CONVENTION[action]}"


class PermissionEntry(BaseModel):
    """Ce qui ouvre une action : un grant, éventuellement restreint aux documents dont on est propriétaire.

    Écrite en YAML, une entrée est une simple chaîne (`"sales:customer:read"`) ou, pour un cas particulier, un objet
    (`{ grant: "sales:customer:own", if_owner: true }`). Le grant se vérifie dans `principal["permissions"]` : auth a déjà
    composé les rôles en grants, par tenant. `description` et `tenant_grantable` ne servent qu'à la DÉCLARATION du grant
    auprès d'auth (voir `grants.GrantCatalog`).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    grant: _Grant
    if_owner: StrictBool = False
    match: MatchRule | None = None
    description: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None
    tenant_grantable: StrictBool | None = None  # None = non précisé (accordable par un tenant)

    @model_validator(mode="after")
    def _not_a_role(self) -> "PermissionEntry":
        if self.grant.split(":", 1)[0] == "role":
            raise ValueError(
                f"{self.grant!r}: les rôles ne sont pas pris en charge, citez un grant (auth compose les rôles en grants)"
            )
        return self


def _entry_from_str(value: Any) -> Any:
    return {"grant": value} if isinstance(value, str) else value


_Entry = Annotated[PermissionEntry, BeforeValidator(_entry_from_str)]


class PermissionsDef(BaseModel):
    """`permissions: {read: [...], write: [...], create: [...], delete: [...], submit: [...], cancel: [...], import: [...], export: [...], print: [...], email: [...], restore: [...]}`.

    Une action absente retombe sur la convention ; `[]` ne l'ouvre à PERSONNE. Les entrées d'une action s'additionnent (OU).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    read: list[_Entry] | None = None
    write: list[_Entry] | None = None
    create: list[_Entry] | None = None
    delete: list[_Entry] | None = None
    submit: list[_Entry] | None = None  # DocType `submittable` seulement
    cancel: list[_Entry] | None = None  # id.
    import_: list[_Entry] | None = PydanticField(default=None, alias="import")
    export: list[_Entry] | None = None
    print: list[_Entry] | None = None
    email: list[_Entry] | None = None
    restore: list[_Entry] | None = None  # sortir de la corbeille ; absente, ce sont les règles de `create` qui jugent (#95)

    @model_validator(mode="before")
    @classmethod
    def _reject_row_form(cls, data: Any) -> Any:
        if isinstance(data, list):
            raise ValueError(
                "`permissions` est un objet {read, write, create, delete, submit, cancel, import, export, print, email, restore} dont chaque clé liste des grants ; "
                "l'ancienne liste de lignes {grant, read, write…} n'existe plus (process/phase1.md §7)"
            )
        return data

    @model_validator(mode="after")
    def _no_duplicates(self) -> "PermissionsDef":
        for action in _ACTIONS:
            seen: set[tuple] = set()
            for e in self.for_action(action) or []:
                key = (e.grant, e.if_owner, e.match)
                if key in seen:
                    raise ValueError(f"permissions.{action}: entrée dupliquée {e.grant!r}")
                seen.add(key)
        return self

    def for_action(self, action: str) -> list[PermissionEntry] | None:
        return getattr(self, "import_" if action == "import" else action)


@dataclass(frozen=True, slots=True)
class GrantSpec:
    """Un grant tel qu'auth l'attend dans `rbac.declare` : nom, description, groupe d'affichage, délégable ou non."""

    name: str
    description: str
    group: str
    tenant_grantable: bool

    @property
    def namespace(self) -> str:
        return self.name.split(":", 1)[0]

    def as_declaration(self) -> dict[str, Any]:
        """Le grant au format de `rbac.declare`.

        `default_roles` (revue d'authentification du 26 oct. 2026) : auth verse d'office tout grant déclaré au rôle `admin` de la
        PLATEFORME, et à personne d'autre. Sans cette ligne, celui qui crée une organisation en est propriétaire — il invite, il
        lit le journal — mais ne peut ni lire ni créer un seul document chez lui : il faut qu'un administrateur plateforme le
        débloque. On demande donc que les grants DÉLÉGABLES aillent aussi à `tenant_admin`, le rôle du propriétaire. Un grant
        fermé (`tenant_grantable: false` — le journal de stock, les soldes) n'y va pas : ce qu'un tenant ne peut pas déléguer,
        il ne l'obtient pas d'office non plus.
        """
        out: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "group": self.group,
            "tenant_grantable": self.tenant_grantable,
        }
        if self.tenant_grantable:
            out["default_roles"] = [TENANT_OWNER_ROLE]
        return out


def check_field_permissions(defn: "DocTypeDef") -> None:
    """Droits par champ (traoreera/doctype#74) : ce que la définition ne doit pas pouvoir révéler par un détour, refusé au chargement.

    Une règle : **rien de visible ne dérive d'un champ réservé en lecture**. Ce qui est montré à tout lecteur du document (son nom,
    son titre, son image, les champs de ses vues, les actions de son workflow) ne peut pas le citer ; ce qui en dérive pour un champ
    (un calcul, une condition, un `link_filters`, une copie) doit être AU MOINS aussi réservé que lui (`FieldDef.covers`). Les
    contrôles qui regardent un AUTRE DocType (`fetch_from`, `link_filters` sur la cible, saut d'un `naming.template`) sont dans le registre.
    """
    if defn.istable:
        if bad := sorted(f.fieldname for f in defn.fields if f.permissions is not None):
            raise ValueError(
                f"istable: {', '.join(bad)}: `permissions` n'est pas pris en charge sur un champ de ligne (une ligne n'a pas d'identité : "
                "impossible de lui rendre une cellule que l'appelant n'a pas reçue). Réservez le champ Table du parent : ses lignes le suivent"
            )
        return
    reserved = {f.fieldname for f in defn.fields if f.read_grants is not None}
    if not reserved:
        return
    for where, names in _seen_by_every_reader(defn):
        if cited := sorted(set(names) & reserved):
            raise ValueError(
                f"{where}: {', '.join(cited)} est réservé en lecture (`permissions.read`) : tout lecteur du document le verrait par là"
            )
    by_name = defn.field_map
    for f in defn.fields:
        for what, sources in _derived_from(f, by_name):
            for name in sorted(set(sources)):
                source = by_name.get(name)
                if source is None or source is f or f.covers(source):
                    continue
                raise ValueError(
                    f"{f.fieldname}.{what}: lit {name!r}, réservé en lecture ; {f.fieldname!r} doit l'être au moins autant "
                    f"(`permissions.read` parmi : {', '.join(sorted(source.read_grants or []))}), sinon il le révèle"
                )


def _seen_by_every_reader(defn: "DocTypeDef") -> Iterator[tuple[str, Iterable[str]]]:
    """Où un champ cité se voit sans autre droit que de lire le document : (l'endroit, les champs cités), dans l'ordre des refus."""
    yield "title_field", [defn.title_field or ""]
    yield "image_field", [defn.image_field or ""]
    yield "naming", defn.naming_fields
    v = defn.views
    if v is not None:
        if v.kanban is not None:
            yield "views.kanban", [v.kanban.field, *(v.kanban.card_fields or [])]
        if v.calendar is not None:
            yield "views.calendar", [x for x in (v.calendar.start, v.calendar.end, v.calendar.title, v.calendar.color) if x]
        if v.gantt is not None:
            yield "views.gantt", [x for x in (v.gantt.start, v.gantt.end, v.gantt.title, v.gantt.color) if x]
        if v.tree is not None:
            yield "views.tree", [v.tree.parent]
    names = [f.fieldname for f in defn.fields]
    for t in defn.workflow.transitions if defn.workflow is not None else ():
        if t.condition is not None:
            yield f"workflow.transitions[{t.action}].condition", referenced_fields(compile_expr(t.condition, names))
    for action in _ACTIONS:
        yield f"permissions.{action}.match", [e.match.field for e in defn.permissions.for_action(action) or [] if e.match is not None]


def _derived_from(f: FieldDef, names: Iterable[str]) -> Iterator[tuple[str, Iterable[str]]]:
    """Ce dont la valeur ou l'affichage de `f` dépend : (la propriété, les champs qu'elle lit), dans l'ordre des refus."""
    for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on"):
        if (src := getattr(f, kind)) is not None:
            yield kind, referenced_fields(compile_expr(src, names))
    if f.compute is not None:
        from xcore_doctype.core.compute import parse_compute  # import tardif : `compute` lit DECIMAL_TYPES de `schema`

        yield "compute", parse_compute(f.compute).reads
    if f.fetch_from is not None:
        yield "fetch_from", [f.fetch_from.split(".")[0]]
    if f.picker_from is not None:
        yield "picker_from", [f.picker_from]
    for value in (f.link_filters or {}).values():
        if isinstance(value, str) and value.startswith(LINK_FILTER_REF):
            yield "link_filters", [value[len(LINK_FILTER_REF):]]
