"""Les automatisations déclaratives d'un DocType (`automations:`), vocabulaire fermé (process/palier90.md).

Un modèle Pydantic à part pour garder `doctype_def.py` sous le plafond de lignes de la refonte ; le DocType le VALIDE dans
`_property_rules`, il ne l'exécute pas ici (features/automations.py s'en charge après le commit)."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints, model_validator
from pydantic import Field as PydanticField

from xcore_doctype.core.decimals import canonical
from .fields import DECIMAL_TYPES, FieldDef, _Fieldname


class AutomationSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["set"]
    values: Annotated[dict[_Fieldname, Any], PydanticField(min_length=1, max_length=20)]


class AutomationAssign(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["assign"]
    assignee: Annotated[str, StringConstraints(min_length=1, max_length=255, strip_whitespace=True)] | None = None
    assignee_field: _Fieldname | None = None
    description: Annotated[str, StringConstraints(max_length=500)] | None = None
    notify: StrictBool = True

    @model_validator(mode="after")
    def _one_recipient(self) -> "AutomationAssign":
        if bool(self.assignee) == bool(self.assignee_field):
            raise ValueError("`assign` indique `assignee` ou `assignee_field`, mais pas les deux")
        return self


class AutomationNotify(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["notify"]
    recipient: Annotated[str, StringConstraints(min_length=1, max_length=255, strip_whitespace=True)] | None = None
    recipient_field: _Fieldname | None = None
    title: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    message: Annotated[str, StringConstraints(max_length=2000)] = ""

    @model_validator(mode="after")
    def _one_recipient(self) -> "AutomationNotify":
        if bool(self.recipient) == bool(self.recipient_field):
            raise ValueError("`notify` indique `recipient` ou `recipient_field`, mais pas les deux")
        return self


AutomationAction = Annotated[AutomationSet | AutomationAssign | AutomationNotify, PydanticField(discriminator="type")]


class AutomationDef(BaseModel):
    """Une règle courte, exécutée après commit : vocabulaire fermé, aucune expression de code."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: _Fieldname
    on: Annotated[list[Literal["create", "update", "submit", "cancel"]], PydanticField(min_length=1, max_length=4)]
    when: str | None = None
    do: Annotated[list[AutomationAction], PydanticField(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def _unique_events(self) -> "AutomationDef":
        if len(set(self.on)) != len(self.on):
            raise ValueError(f"automations.{self.name}.on: événements sans doublons")
        return self


_AUTOMATION_TEMPLATE = re.compile(r"\{\{\s*(name|doctype|owner|doc\.[a-z][a-z0-9_]*)\s*\}\}")


def _automation_template_fields(value: str) -> set[str] | None:
    stripped = _AUTOMATION_TEMPLATE.sub("", value)
    if "{{" in stripped or "}}" in stripped:
        return None
    return {match.group(1)[4:] for match in _AUTOMATION_TEMPLATE.finditer(value) if match.group(1).startswith("doc.")}


def _automation_value_matches(field: FieldDef, value: Any) -> bool:
    kind = field.fieldtype
    if kind in ("Text", "LongText", "Code", "Select", "Link", "DynamicLink", "Color", "Time", "Duration"):
        return isinstance(value, str) and (kind != "Select" or value in (field.options or []))
    if kind == "Boolean":
        return type(value) is bool
    if kind == "Int":
        return type(value) is int
    if kind in ("Number", "Percent", "Rating"):
        return type(value) in (int, float) and math.isfinite(value)
    if kind in DECIMAL_TYPES:
        try:
            canonical(value, field.decimals or 0)
            return True
        except (ValueError, TypeError):
            return False
    if kind == "Date":
        try:
            date.fromisoformat(value)
            return isinstance(value, str)
        except (TypeError, ValueError):
            return False
    if kind == "Datetime":
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return isinstance(value, str)
        except (AttributeError, TypeError, ValueError):
            return False
    return False
