"""Les modèles de WORKFLOW d'une définition (process/architecture.md)."""


from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.core.expr import ExprError, compile_expr, referenced_fields
from xcore_doctype.core.schema.fields import AUTHENTICATED, DECIMAL_TYPES, MAX_WORKFLOW_STATES, MAX_WORKFLOW_TRANSITIONS
from .fields import _ACTIONS, _CONVENTION_LABEL, _DocTypeName, _FieldGrant, _Fieldname, _FIELDNAME_RE, _Grant, _Module, _PrincipalAttr  # noqa: F401

if TYPE_CHECKING:  # pragma: no cover - doctype_def importe ce module
    from xcore_doctype.core.schema.doctype_def import DocTypeDef


class WorkflowState(BaseModel):
    """Un état du workflow, et l'état de document (`docstatus`) qu'il porte.

    C'est la décision centrale (process/programme.md §3.2) : un document a UN automate, pas deux. Un état déclare donc dans quel
    `docstatus` il met le document, et c'est la transition qui fait passer les deux ensemble — plutôt qu'un champ d'état
    parallèle à `docstatus`, qui autoriserait « Approuvé » sur un document annulé.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)]
    docstatus: Literal["draft", "submitted", "cancelled"] = "draft"


FLOW_NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$"  # le nom d'un flux xflow que nomme une transition (`WorkflowTransition.flow`)


class WorkflowTransition(BaseModel):
    """Le passage d'un état à un autre, et qui a le droit de le faire.

    Le droit est un GRANT, jamais un rôle : un nom de rôle est du texte libre propre à chaque organisation chez auth, et aucune
    règle de DocType ne s'y fie (`PermissionEntry._not_a_role`). Sans `grant`, la convention s'applique :
    `<module>:<doctype>:workflow_<action>`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)]
    from_: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)] = PydanticField(alias="from")
    to: Annotated[str, StringConstraints(min_length=1, max_length=60, strip_whitespace=True)]
    grant: _Grant | None = None
    # Une condition du langage `expr.py` jugée sur le document STOCKÉ : la transition n'est ouverte que si elle est vraie. C'est une
    # règle métier (« on n'approuve pas un congé sans motif »), pas un droit : qui a le grant sans la condition ne voit pas l'action.
    condition: str | None = None
    # Séparation des pouvoirs : celui qui a créé le document ne peut pas faire cette transition (approuver sa propre demande).
    not_owner: StrictBool = False
    description: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None
    # Le flux xflow qui SUIT la transition (flows.py) : lancé après le commit, au nom de qui l'a faite ; jamais dans la transaction,
    # et son échec ne défait pas la transition. Il se déploie par organisation chez xflow : seul son NOM se vérifie ici.
    flow: Annotated[str, StringConstraints(pattern=FLOW_NAME)] | None = None


class WorkflowDef(BaseModel):
    """L'automate d'un DocType : des états, des transitions, et rien d'exécutable.

    Le PREMIER état est celui d'un document qui vient d'être créé. Dès qu'un état porte un `docstatus` autre que `draft`, le
    DocType doit être `submittable` : c'est le workflow qui soumet et annule, et `/submit` et `/cancel` lui laissent la place.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    states: Annotated[list[WorkflowState], PydanticField(min_length=2, max_length=MAX_WORKFLOW_STATES)]
    transitions: Annotated[list[WorkflowTransition], PydanticField(min_length=1, max_length=MAX_WORKFLOW_TRANSITIONS)]

    @model_validator(mode="after")
    def _check(self) -> "WorkflowDef":
        names = [st.name for st in self.states]
        if len(set(names)) != len(names):
            raise ValueError("workflow.states: deux états portent le même nom")
        known = set(names)
        actions: set[str] = set()
        for t in self.transitions:
            if t.action in actions:
                raise ValueError(f"workflow.transitions: deux transitions s'appellent {t.action!r}")
            actions.add(t.action)
            for where, state in (("from", t.from_), ("to", t.to)):
                if state not in known:
                    raise ValueError(f"workflow.transitions[{t.action}].{where}: état inconnu {state!r}")
            if t.from_ == t.to:
                raise ValueError(f"workflow.transitions[{t.action}]: `from` et `to` sont le même état")
        reachable = {self.states[0].name} | {t.to for t in self.transitions}
        if orphans := known - reachable:
            raise ValueError(f"workflow.states: {', '.join(sorted(orphans))} : aucun chemin n'y mène (ni état initial, ni cible d'une transition)")
        return self

    @property
    def initial(self) -> str:
        return self.states[0].name

    def docstatus_of(self, state: str) -> int:
        """Le `docstatus` que cet état impose (0 brouillon, 1 soumis, 2 annulé)."""
        word = next(st.docstatus for st in self.states if st.name == state)
        return {"draft": 0, "submitted": 1, "cancelled": 2}[word]

    def transition(self, action: str) -> WorkflowTransition | None:
        return next((t for t in self.transitions if t.action == action), None)


def check_workflow(defn: "DocTypeDef") -> None:
    """Ce qu'un workflow exige du DocType qui le porte (l'automate lui-même est jugé par `WorkflowDef._check`)."""
    wf = defn.workflow
    if wf is None:
        return
    if defn.istable or defn.single or defn.source is not None:
        raise ValueError("workflow: pas de sens pour un DocType enfant, unique ou virtuel")
    if not defn.track_changes:
        raise ValueError("workflow: exige `track_changes` (qui a fait passer le document d'un état à l'autre est le sujet même)")
    if any(st.docstatus != "draft" for st in wf.states) and not defn.submittable:
        raise ValueError("workflow: un état `submitted` ou `cancelled` exige `submittable: true` (c'est le workflow qui soumet)")
    for t in wf.transitions:
        if t.grant is None:
            continue
        if t.grant == AUTHENTICATED:
            raise ValueError(f"workflow.transitions[{t.action}].grant: `@authenticated` n'ouvre pas une transition (il faut un grant)")
        # Même règle que partout ailleurs (`PermissionEntry._not_a_role`) : un nom de rôle est du texte libre, propre à
        # chaque organisation chez auth. Une transition s'ouvre par un grant, qu'auth compose depuis les rôles.
        if t.grant.split(":", 1)[0] == "role":
            raise ValueError(f"workflow.transitions[{t.action}].grant: les rôles ne sont pas pris en charge, citez un grant")


def check_workflow_conditions(defn: "DocTypeDef") -> None:
    """La `condition` d'une transition : les mêmes refus que celle d'un champ (`field_rules.check_field_conditions`)."""
    if defn.workflow is None:
        return
    names = [f.fieldname for f in defn.fields]
    incomparable = {f.fieldname for f in defn.fields if f.fieldtype in ("Table", "Password", "JSON", *DECIMAL_TYPES)}
    for t in defn.workflow.transitions:
        if t.condition is None:
            continue
        try:
            used = referenced_fields(compile_expr(t.condition, names))
        except ExprError as e:
            raise ValueError(f"workflow.transitions[{t.action}].condition: {e}") from None
        if bad := used & incomparable:
            raise ValueError(
                f"workflow.transitions[{t.action}].condition: {', '.join(sorted(bad))} n'a pas de valeur comparable "
                "(table, secret, JSON ou décimal)"
            )
