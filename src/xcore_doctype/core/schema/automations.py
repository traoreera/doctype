"""Les automatisations déclaratives d'un DocType (`automations:`), vocabulaire fermé (process/palier90.md).

Les modèles, et leur contrôle contre les champs du DocType (`check_automations`, appelé par `DocTypeDef._property_rules`). Rien ne
s'exécute ici : features/automations.py s'en charge après le commit."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints, model_validator
from pydantic import Field as PydanticField

from xcore_doctype.core.expr import ExprError, compile_expr, referenced_fields
from .fields import DECIMAL_TYPES, FILE_TYPES, FieldDef, _Fieldname

if TYPE_CHECKING:  # pragma: no cover - doctype_def importe ce module
    from xcore_doctype.core.schema.doctype_def import DocTypeDef

# Ce qu'une automatisation ne sait ni écrire ni recopier dans un texte : une table, un secret, un contenu riche ou un fichier.
_OPAQUE_TYPES = ("Table", "Password", "JSON", "TextEditor", *FILE_TYPES)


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


def _automation_template_fields(value: str) -> list[str] | None:
    """Les champs cités, dans l'ordre du texte (un refus nomme ainsi toujours le même), ou `None` si un placeholder est invalide."""
    stripped = _AUTOMATION_TEMPLATE.sub("", value)
    if "{{" in stripped or "}}" in stripped:
        return None
    return [match.group(1)[4:] for match in _AUTOMATION_TEMPLATE.finditer(value) if match.group(1).startswith("doc.")]


def check_automations(defn: "DocTypeDef", *, stored: bool = False) -> None:
    """Chaque règle ne cite que des champs qui existent, du bon type, et que tout lecteur du document peut voir (jamais un champ réservé).

    `stored` : la définition vient de la base d'une organisation. La VALEUR d'un `set` a été jugée à l'enregistrement et ne l'est plus à la
    relecture : la refuser là fermerait tous les documents de l'organisation, pour une règle qui échoue seule, après le commit."""
    if not defn.automations:
        return
    if defn.istable or defn.source is not None:
        raise ValueError("automations: un DocType enfant ou virtuel n'a pas d'événements documentaires du moteur")
    names = [automation.name for automation in defn.automations]
    if len(set(names)) != len(names):
        raise ValueError("automations: les noms doivent être uniques dans le DocType")
    by_name = defn.field_map
    for automation in defn.automations:
        if automation.when:
            _check_when(automation, by_name)
        for action in automation.do:
            if isinstance(action, AutomationSet):
                _check_set(automation, action, by_name, judge_values=not stored)
            else:
                _check_recipient(automation, action, by_name)
                _check_texts(automation, action, by_name)


def _check_when(automation: AutomationDef, by_name: Mapping[str, FieldDef]) -> None:
    try:
        used = referenced_fields(compile_expr(automation.when, by_name))
    except ExprError as error:
        raise ValueError(f"automations.{automation.name}.when: {error}") from error
    for fieldname, field in by_name.items():  # l'ordre des champs du DocType, pas celui d'un ensemble : le refus nomme toujours le même
        if fieldname not in used:
            continue
        if field.fieldtype in (*_OPAQUE_TYPES, *DECIMAL_TYPES):
            raise ValueError(f"automations.{automation.name}.when: {fieldname!r} ({field.fieldtype}) n'est pas utilisable")
        if field.hidden or field.permissions is not None:
            raise ValueError(f"automations.{automation.name}.when: {fieldname!r} est réservé en lecture")


def _check_set(automation: AutomationDef, action: AutomationSet, by_name: Mapping[str, FieldDef], *, judge_values: bool) -> None:
    """Une valeur que l'écriture refuserait ferait échouer l'action à CHAQUE document, avec le journal pour seule trace : c'est donc le
    contrôle même des écritures qui la juge ici, et sa raison qu'on rapporte."""
    from xcore_doctype.core.builder import checked_value, resting_value, same_value  # import tardif : `builder` lit ce paquet

    for fieldname, value in action.values.items():
        field = by_name.get(fieldname)
        if field is None:
            raise ValueError(f"automations.{automation.name}.set: champ inconnu {fieldname!r}")
        if field.hidden or field.permissions is not None or field.fetch_from is not None or field.compute is not None:
            raise ValueError(f"automations.{automation.name}.set: {fieldname!r} est réservé ou calculé")
        if field.fieldtype in _OPAQUE_TYPES:
            raise ValueError(f"automations.{automation.name}.set: type {field.fieldtype} refusé pour {fieldname!r}")
        if "cancel" in automation.on or ("submit" in automation.on and not field.allow_on_submit):
            raise ValueError(f"automations.{automation.name}.set: {fieldname!r} est figé pour l'un des événements")
        if not judge_values:
            continue
        if field.fieldtype == "Select" and value not in (field.options or []):
            raise ValueError(f"automations.{automation.name}.set: valeur {value!r} absente des options de {fieldname!r}")
        try:
            written = checked_value(field, value)
        except ValueError as error:
            raise ValueError(f"automations.{automation.name}.set: valeur refusée pour {fieldname!r} ({field.fieldtype}) : {error}") from error
        # Une automatisation écrit par la porte des clients (`DocumentService.update`), qui ne laisse pas CHANGER un champ en lecture seule.
        # La valeur que le champ porte déjà sans que personne n'y touche, elle, passe : on ne refuse pas une action qui marche.
        if field.read_only and not same_value(field, written, resting_value(field)):
            raise ValueError(f"automations.{automation.name}.set: {fieldname!r} est en lecture seule, une automatisation ne peut pas le changer")


def _check_recipient(automation: AutomationDef, action: AutomationAssign | AutomationNotify, by_name: Mapping[str, FieldDef]) -> None:
    fieldname = action.assignee_field if isinstance(action, AutomationAssign) else action.recipient_field
    if fieldname is None:
        return
    field = by_name.get(fieldname)
    if field is None or field.fieldtype not in ("Text", "Link", "Select"):
        raise ValueError(f"automations.{automation.name}: {fieldname!r} doit être un champ Texte ou Lien")
    if field.hidden or field.permissions is not None:
        raise ValueError(f"automations.{automation.name}: {fieldname!r} est réservé en lecture")


def _check_texts(automation: AutomationDef, action: AutomationAssign | AutomationNotify, by_name: Mapping[str, FieldDef]) -> None:
    texts = (action.description,) if isinstance(action, AutomationAssign) else (action.title, action.message)
    for text in texts:
        if text is None:
            continue
        template_fields = _automation_template_fields(text)
        if template_fields is None:
            raise ValueError(f"automations.{automation.name}: placeholder invalide; utilisez {{{{ name }}}}, {{{{ doctype }}}}, {{{{ owner }}}} ou {{{{ doc.champ }}}}")
        for fieldname in template_fields:
            field = by_name.get(fieldname)
            if field is None or field.hidden or field.permissions is not None or field.fieldtype in _OPAQUE_TYPES:
                raise ValueError(f"automations.{automation.name}: champ de modèle interdit {fieldname!r}")
