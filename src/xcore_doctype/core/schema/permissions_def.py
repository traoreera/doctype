"""Les modèles de PERMISSIONS d'une définition (process/architecture.md)."""


from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Callable, Iterable, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.features.dashboards import VIEW_NAMES, ViewsDef, default_dashboard
from xcore_doctype.core.decimals import MAX_DECIMALS, MAX_DIGITS, canonical
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.core import fieldtypes
from xcore_doctype.core.expr import ExprError, compile_expr, referenced_fields
from xcore_doctype.core.naming import SeriesPattern

from .fields import *  # noqa: F401,F403
from .fields import _ACTIONS, _CONVENTION_LABEL, _DocTypeName, _FieldGrant, _Fieldname, _FIELDNAME_RE, _Grant, _Module, _PrincipalAttr  # noqa: F401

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


