"""Définition -> modèle Pydantic de validation d'écriture (process/doctype.md §7.1).

Écriture stricte : `extra="forbid"`, types non coercés. La lecture ne repasse jamais par ici
(un ancien document qui ne respecte plus la définition ne doit pas faire échouer une liste).
"""

from __future__ import annotations

import math
import re
import weakref
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from decimal import Decimal
from typing import Annotated, Any, Literal, Mapping

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainValidator,
    StrictBool,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    create_model,
)

from xcore_doctype.core import fieldtypes
from xcore_doctype.core.decimals import canonical
from xcore_doctype.core.errors import ValidationFailed, said
from xcore_doctype.core.expr import ExprError, Node, compile_expr, evaluate, referenced_fields
from xcore_doctype.core.schema import DECIMAL_TYPES, MAX_TABLE_ROWS, PARENT_PREFIX, TODAY, DocTypeDef, FieldDef
from xcore_doctype.core.schema.fields import _FIELDNAME_RE
from xcore_doctype.security.sealing import kept
from xcore_doctype.features.tags import TAG_FILTER, TAG_OPS, normalize_tag


def _number(value: object) -> int | float:
    # Pas de coercion (« 12 » n'est pas 12), pas de booléen, et surtout pas de NaN/Infinity : le JSON
    # brut les accepte côté Python, SQLite les stocke, PostgreSQL (JSONB) les refuse, et une fois
    # stockés ils font échouer la sérialisation de toute réponse qui contient le document.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("nombre attendu")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("nombre fini attendu (NaN et Infinity sont refusés)")
    return value


_IsoDate = Annotated[str, AfterValidator(fieldtypes.iso_date)]
_Number = Annotated[int | float, PlainValidator(_number)]
_LinkTarget = Annotated[str, StringConstraints(min_length=1, max_length=140)]


def _decimal_validator(decimals: int):
    def check(value: object) -> str:  # un seul paramètre : pydantic passerait sinon son `info` comme second argument
        return canonical(value, decimals)

    return check


def python_type(field: FieldDef) -> Any:
    """Type d'un champ SCALAIRE. Un champ Table n'en a pas : ses lignes sont validées par le modèle de leur DocType enfant."""
    match field.fieldtype:
        case "Text":
            if field.format:
                kind = field.format
                return Annotated[str, AfterValidator(lambda v: fieldtypes.text_format(kind, v))]
            return str
        case "LongText":
            return Annotated[str, AfterValidator(fieldtypes.long_text)]
        case "Datetime":
            return Annotated[str, AfterValidator(fieldtypes.iso_datetime)]
        case "Color":
            return Annotated[str, AfterValidator(fieldtypes.color)]
        case "Image" | "Attach":
            return Annotated[str, AfterValidator(fieldtypes.file_id)]  # l'identifiant d'un fichier téléversé ; son existence se vérifie dans le service
        case "Rating":
            stars = field.stars or fieldtypes.DEFAULT_STARS
            return Annotated[int, PlainValidator(lambda v: fieldtypes.rating(v, stars))]
        case "Int":
            return Annotated[int, PlainValidator(fieldtypes.integer)]
        case "Percent":
            return Annotated[int | float, PlainValidator(fieldtypes.percent)]
        case "Time":
            return Annotated[str, AfterValidator(fieldtypes.time_of_day)]
        case "Duration":
            return Annotated[int, PlainValidator(fieldtypes.duration)]
        case "Code":
            return Annotated[str, AfterValidator(fieldtypes.code)]
        case "JSON":
            return Annotated[dict | list, PlainValidator(fieldtypes.json_value)]
        case "TextEditor":
            return Annotated[str, AfterValidator(fieldtypes.rich_text)]
        case "Password":
            return Annotated[str, AfterValidator(fieldtypes.password)]
        case "Number":
            return _Number
        case "Decimal" | "Currency":
            # Chaîne canonique : voir decimals.py. Le nombre de décimales est celui du champ.
            return Annotated[str, PlainValidator(_decimal_validator(field.decimals or 0))]
        case "Boolean":
            return StrictBool
        case "Date":
            return _IsoDate
        case "Select":
            return Literal[tuple(field.options or [])]
        case "Link" | "DynamicLink":
            return _LinkTarget  # un DynamicLink est aussi un nom de document ; le DocType visé se lit dans son champ de type (document.py, `_check_links`)
    raise AssertionError(f"fieldtype non géré : {field.fieldtype}")  # pragma: no cover


def checked_value(field: FieldDef, value: Any) -> Any:
    """La valeur telle que l'écriture la stockerait dans ce champ, ou `ValueError` avec la raison que l'écriture donnerait. Pour juger une
    valeur AVANT qu'un document la porte (l'action `set` d'une automatisation) sans tenir une seconde liste des types."""
    try:
        return TypeAdapter(python_type(field)).validate_python(value)
    except ValidationError as e:
        raise ValueError(" ; ".join(error["msg"] for error in _errors(e))) from None


def resting_value(field: FieldDef) -> Any:
    """Ce que porte le champ d'un document où personne ne l'a renseigné : son défaut du YAML, sous sa forme stockée. `today` et `now`
    restent leur marqueur (ils dépendent du jour)."""
    return canonical(field.default, field.decimals or 0) if field.fieldtype in DECIMAL_TYPES and field.default is not None else field.default


def required_defaults(defn: DocTypeDef) -> dict[str, Any]:
    """Les défauts du YAML des champs OBLIGATOIRES, sous leur forme stockée : ce qu'une création reçoit pour ceux que le payload ne
    renseigne pas (un champ obligatoire qui a un défaut n'a pas besoin d'être envoyé). `today` / `now` n'y sont pas : ils dépendent du
    jour, le service les résout (`DocumentService._with_today`)."""
    out: dict[str, Any] = {}
    for f in defn.fields:
        if not f.required or f.depends_on is not None or f.default is None or f.default in (TODAY, fieldtypes.NOW):
            continue
        out[f.fieldname] = resting_value(f)
    return out


def build_model(defn: DocTypeDef, row_models: Mapping[str, type[BaseModel]] | None = None, raw: frozenset[str] = frozenset()) -> type[BaseModel]:
    """Le modèle d'écriture du type. `raw` : les clés qui passent TELLES QUELLES, sans être jugées (`Carried` : des valeurs recopiées, que
    l'appelant ne peut pas corriger ici). Une clé de `raw` peut ne plus être un champ : celle d'un champ retiré depuis de la définition."""
    spec: dict[str, Any] = {name: (Any, None) for name in raw}
    for f in defn.fields:
        if f.fieldname in raw:
            continue
        if f.fieldtype == "Table":
            # Chaque ligne est un petit document : mêmes types stricts, `extra="forbid"`, champs obligatoires du DocType enfant.
            tp = Annotated[list[(row_models or {})[str(f.options)]], Field(max_length=MAX_TABLE_ROWS)]
        else:
            tp = python_type(f)
        # Un champ que `depends_on` peut masquer n'est obligatoire QUE s'il est visible : voir CompiledDocType._conditions.
        default = resting_value(f)
        if default in (TODAY, fieldtypes.NOW):
            default = None  # « aujourd'hui » / « maintenant » ne se figent pas dans le modèle : le service les résout à chaque création (document.py)
        if f.required and f.depends_on is None:
            # Obligatoire : jamais `null`. À la CRÉATION, le service pose son défaut quand le payload ne dit rien (`required_defaults`,
            # traoreera/doctype#69) ; une mise à jour, qui REMPLACE les données, doit le renvoyer — sinon l'oublier le remettrait à son
            # défaut sans rien dire. Une LIGNE n'a pas d'identité (ni création ni mise à jour) : sa cellule absente prend le défaut.
            spec[f.fieldname] = (tp, default) if defn.istable and default is not None else (tp, ...)
        else:
            spec[f.fieldname] = (tp | None, default)
    safe_name = "DocType_" + re.sub(r"\W", "_", defn.name)
    return create_model(safe_name, __config__=ConfigDict(extra="forbid"), **spec)


# Opérateurs de filtre autorisés par type de champ. Pas d'ordre sur le texte : il suivrait la collation de chaque base
# (SQLite binaire, PostgreSQL localisée) ; les dates ISO canoniques, elles, se trient identiquement partout.
FILTER_OPS: dict[str, frozenset[str]] = {
    "Text": frozenset({"=", "!=", "like", "in"}),
    "Select": frozenset({"=", "!=", "in"}),
    "Link": frozenset({"=", "!=", "like", "in"}),
    "DynamicLink": frozenset({"=", "!=", "like", "in"}),
    "Number": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Decimal": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Currency": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Rating": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Datetime": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "LongText": frozenset({"like"}),
    "Int": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Percent": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Duration": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Time": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Code": frozenset({"like"}),
    "TextEditor": frozenset(),  # du HTML ne se filtre pas : on chercherait dans les balises
    "JSON": frozenset(),
    "Password": frozenset(),  # un secret ne se compare jamais
    "Color": frozenset({"=", "!=", "in"}),
    "Image": frozenset(),  # un identifiant de fichier ne se filtre pas
    "Attach": frozenset(),
    "Date": frozenset({"=", "!=", ">", ">=", "<", "<=", "between", "in"}),
    "Boolean": frozenset({"=", "!="}),
}
# Colonnes système filtrables, avec le type dont elles empruntent les opérateurs. `docstatus` : 0 brouillon, 1 soumis, 2 annulé.
# `workflow_state` : une colonne, comme `docstatus`. Filtrable en Text (égal, différent, contient, parmi : jamais d'ordre,
# un état n'en a pas), triable, et refusée sur un type qui n'a pas de workflow (voir `aggregation.validate_filters`).
SYSTEM_FILTERS: dict[str, str] = {"name": "Text", "docstatus": "Number", "workflow_state": "Text"}
MAX_IN = 100
MAX_LIKE = 100
_SYSTEM_ADAPTERS: dict[str, TypeAdapter] = {
    "name": TypeAdapter(str),
    "docstatus": TypeAdapter(Annotated[int, Field(ge=0, le=2, strict=True)]),
    "workflow_state": TypeAdapter(str),
}


@dataclass(frozen=True, slots=True)
class Filter:
    """Un filtre autre que l'égalité simple. `op` : `!=`, `like` (contient, sans casse), `>`, `>=`, `<`, `<=`, `in`."""

    op: str
    value: Any


# Séparateur d'un filtre de LIGNE : `items.article` désigne le champ `article` des lignes du champ Table `items`.
ROW_SEP = "."
# `!=` est refusé sur une ligne, et c'est la seule différence d'opérateurs avec un champ de premier niveau. « Au moins une
# ligne dont l'article n'est pas X » est vrai d'une facture qui contient AUSSI X — or qui l'écrit veut « aucune ligne ne
# cite X », un ∀ que l'existentiel ne sait pas dire. On refuse en expliquant plutôt que de choisir une lecture en silence.
ROW_REFUSED = frozenset({"!="})


@dataclass(frozen=True, slots=True)
class RowTarget:
    """Ce qu'une clé `table.champ` désigne, préparé une fois à la compilation (un `TypeAdapter` ne se construit pas par requête)."""

    table: str
    field: FieldDef
    adapter: TypeAdapter


@dataclass(frozen=True, slots=True)
class RowFilter:
    """Un filtre sur les LIGNES d'une table enfant (traoreera/doctype#58), au sens « AU MOINS UNE ligne vérifie ».

    `test` est une valeur (égalité) ou un `Filter`, validé avec le type du champ de ligne. Tout ce qu'il faut pour juger
    voyage ici — `table`, la DÉFINITION du champ de ligne (son type porte la conversion) et le test —, parce que ni
    `Query._filter_conds` ni `memory.select` ne reçoivent les définitions des enfants. C'est le choix déjà fait pour le
    filtre d'étiquette : la valeur validée se suffit, l'interpréteur n'a pas de contexte à retrouver.
    """

    table: str
    field: FieldDef
    test: Any


@dataclass(frozen=True, slots=True)
class FormRules:
    """Ce que l'habillage de formulaire d'une ORGANISATION resserre à l'écriture (`overrides.form_rules`), par-dessus le YAML.

    Appliqué à l'entrée d'un CLIENT seulement, par `validate_data(rules=...)` : un hook n'y est pas tenu (comme pour `read_only`), ni l'écriture
    d'un hook dans une transaction (`tx.create`). `mandatory` : obligatoire (s'il est visible, comme `required`) ; `read_only` : une mise à jour ne
    le change pas ; `defaults` : la valeur posée à la CRÉATION quand le payload ne dit rien (le service les pose, voir `DocumentService._with_defaults`),
    sauf sur un champ obligatoire du YAML, où elle ne fait que pré-remplir le Desk. Un habillage ne fait que resserrer : rien ici ne rend
    facultatif ni modifiable ce que le YAML verrouille.
    """

    mandatory: frozenset[str] = frozenset()
    read_only: frozenset[str] = frozenset()
    defaults: Mapping[str, Any] = dataclass_field(default_factory=dict)


NO_RULES = FormRules()


def same_value(f: FieldDef, new: Any, before: Any, *, secret: bool = False) -> bool:
    """Les deux valeurs d'un champ sont-elles LA MÊME ? La comparaison est canonisée par TYPE, parce qu'« absent » et la valeur par
    défaut du type ne sont pas deux valeurs différentes. C'est la seule comparaison qui décide qu'un client a CHANGÉ un champ : elle
    sert au contrôle `read_only` / `set_only_once` (`_condition_errors`) et au gel d'un document soumis (`_check_frozen`).

    - `Boolean` : une case ABSENTE n'est pas cochée — « absent », `null` et `false` sont le même état. Sans cela, un document créé
      sans la case (un champ ajouté après coup, un import, une pièce créée par un script) devenait IMPOSSIBLE à enregistrer dès que
      le champ était `read_only` ou figé par la soumission : le Desk renvoie `false` pour une case non cochée, le moteur y voyait un
      changement interdit, et le refusait même en contexte système.
    - un secret renvoyé masqué tel qu'on l'a lu est resté tel qu'il était (`sealing.kept`), jamais comparé au secret chiffré.

    Les autres types n'ont rien à canoniser : un `Decimal` est stocké sous sa forme canonique (`decimals.canonical` : « 1.0 » et
    « 1.00 » sont la même chaîne), une date sous sa forme ISO, et pour tout le reste « absent » n'est pas « vide » (un texte effacé
    est un changement).

    CE QUE CETTE FONCTION NE FAIT PAS : elle décide du REFUS, pas de ce qui est stocké. Un document d'avant la case qui se
    réenregistre garde donc le `false` que le client a envoyé, et son historique montre une fois « — → false » (`versions.diff`
    compare deux dictionnaires, sans connaître les types). C'est du bruit, pas une fausseté, et une seule fois par document ;
    normaliser le STOCKAGE (comme une table vide, ramenée à « absent » par `validate_data`) changerait ce que les filtres et les
    clients lisent sur des données déjà écrites, ce qui est une autre décision que celle-ci.
    """
    if secret and kept(new, before):
        return True
    if f.fieldtype == "Boolean":
        return bool(new) == bool(before)
    return new == before


@dataclass(frozen=True, slots=True)
class Carried:
    """Des valeurs RECOPIÉES telles quelles, que l'appelant ne peut pas corriger là où il écrit : elles ne sont pas rejugées.

    Une définition change après coup : un motif devient plus strict, une option quitte une liste, un champ devient obligatoire. L'écriture
    étant stricte, la valeur d'hier ne passe plus. Sur un brouillon ce n'est rien, on la corrige. Mais trois écritures RECOPIENT une valeur
    sans que personne puisse y toucher, et la refuser bloquait tout le document, pour toujours :

    - modifier un champ `allow_on_submit` d'un document SOUMIS : ses autres champs sont figés. Un paiement ne pouvait plus mettre à jour le
      reste dû d'une facture dont l'adresse portait un retour à la ligne, ou dont le type avait gagné un champ obligatoire ;
    - AMENDER un document annulé, et RESTAURER un document de la corbeille : le serveur copie, personne ne saisit. Le brouillon obtenu
      se corrige ensuite : son prochain enregistrement et sa soumission sont stricts, comme toujours.

    Et sur TOUTE modification, la clé d'un champ RETIRÉ de la définition (le plugin qui l'ajoutait est parti, `extensions.py`) renvoyée
    telle qu'elle était enregistrée reste où elle est : qui lit un document puis le réécrit (un hook, un client de l'API) n'a pas à
    savoir qu'un champ a disparu, et la valeur attend le retour du plugin. Une clé que personne n'avait enregistrée reste une faute.

    `values` : ce qui était enregistré. `editable` : les champs que l'appelant PEUT changer ici (les `allow_on_submit` d'un document
    soumis, tous ceux d'un brouillon), jugés comme toujours. Une valeur différente de celle enregistrée est jugée aussi : aucune valeur
    invalide NOUVELLE n'entre par là.
    """

    values: Mapping[str, Any]
    editable: frozenset[str] = frozenset()

    @classmethod
    def beside(cls, defn: DocTypeDef, values: Mapping[str, Any]) -> Carried:
        """Un brouillon qu'on modifie : tous ses champs se jugent, seules les clés de champs retirés depuis sont recopiées."""
        return cls(values, frozenset(f.fieldname for f in defn.fields))

    def untouched(self, f: FieldDef | None, name: str, payload: Mapping[str, Any]) -> bool:
        """Ce champ (ou cette clé d'un champ retiré depuis) porte-t-il exactement ce qui était enregistré, sans que l'appelant puisse le changer ?"""
        if name in self.editable or not _FIELDNAME_RE.fullmatch(name):
            return False
        new, before = payload.get(name), self.values.get(name)
        if f is None:
            # Une clé que personne n'avait enregistrée reste une faute, même vide : `{"custmer": null}` est une coquille, pas un champ retiré.
            return name in self.values and new == before
        return same_value(f, new, before, secret=f.fieldtype == "Password")


def _top(error: Mapping[str, str]) -> str:
    """Le champ du document où se trouve une erreur (`items.0.qty` → `items`)."""
    return error["field"].split(".", 1)[0]


# Les modèles où certaines clés passent telles quelles (`Carried`), par modèle strict : construits au besoin (le cas est rare), oubliés avec lui.
_RELAXED: "weakref.WeakKeyDictionary[type[BaseModel], dict[frozenset[str], type[BaseModel]]]" = weakref.WeakKeyDictionary()
_ROWS: "weakref.WeakKeyDictionary[type[BaseModel], dict[str, type[BaseModel]]]" = weakref.WeakKeyDictionary()
# Un modèle par ENSEMBLE de clés recopiées. L'ensemble vient de ce qu'un client renvoie : sans borne, chaque sous-ensemble des vieilles clés
# d'un document laisserait un modèle en mémoire pour toujours (12 ms et quelques dizaines de Kio chacun sur une facture de 168 champs).
MAX_RELAXED = 16


@dataclass(frozen=True, slots=True)
class WorkflowRules:
    """Ce que l'habillage de workflow d'une ORGANISATION resserre sur l'automate du YAML (`overrides.workflow_rules`, process/programme.md §3.6).

    Même doctrine que `FormRules` : on ne fait que RESSERRER. `closed` : des transitions qui n'existent pas dans cette organisation ;
    `conditions` : une condition EN PLUS de celle du YAML (ET, jamais OU) ; `not_owner` : des transitions que l'auteur du document ne
    fait pas, même si le YAML le lui permettait. Rien ici ne desserre ce que le YAML impose. Les états et transitions qu'une organisation
    AJOUTE vivent dans l'automate fusionné (`overrides.effective_workflow`), et leurs conditions / `not_owner` sont rangés ici.

    Jamais fusionné dans la définition : retirer une transition d'une `WorkflowDef` peut rendre un état injoignable, et le schéma
    refuserait alors la définition entière. Ces retouches se consultent aux deux portes (`/transitions` et l'écriture).
    """

    closed: frozenset[str] = frozenset()
    conditions: Mapping[str, Node] = dataclass_field(default_factory=dict)
    not_owner: frozenset[str] = frozenset()
    # L'automatisation (flux xflow) que l'organisation lance après une transition de l'APPLICATION qui n'en nomme pas (action -> flux).
    flows: Mapping[str, str] = dataclass_field(default_factory=dict)

    def allows(self, action: str, data: Mapping[str, Any]) -> bool:
        """La transition est-elle ouverte par CETTE organisation sur ce document ? (la condition du YAML se juge à part)."""
        if action in self.closed:
            return False
        tree = self.conditions.get(action)
        return True if tree is None else evaluate(tree, data)


NO_WORKFLOW_RULES = WorkflowRules()


@dataclass(frozen=True, slots=True)
class CompiledDocType:
    definition: DocTypeDef
    model: type[BaseModel]
    adapters: Mapping[str, TypeAdapter]
    # fieldname -> {"depends_on" | "mandatory_depends_on" | "read_only_depends_on" -> arbre}
    conditions: Mapping[str, Mapping[str, Node]]
    # DocTypes enfants des champs Table de celui-ci, par nom (vide sans champ Table).
    children: Mapping[str, DocTypeDef] = dataclass_field(default_factory=dict)
    # Conditions des champs de LIGNE : DocType enfant -> fieldname -> {"depends_on" | "mandatory_depends_on" -> arbre}. Elles lisent la
    # ligne et le parent (`parent_<champ>`), d'où leur compilation ICI, avec les champs de CE parent : le même enfant peut servir ailleurs.
    row_conditions: Mapping[str, Mapping[str, Mapping[str, Node]]] = dataclass_field(default_factory=dict)
    # Conditions des transitions du workflow : action -> arbre, jugé sur le document STOCKÉ (`DocumentService.transition_open`).
    transition_conditions: Mapping[str, Node] = dataclass_field(default_factory=dict)
    # Les filtres de LIGNE possibles : `"items.article"` -> ce qu'il désigne (traoreera/doctype#58). C'est l'équivalent
    # d'`adapters` pour les lignes, et ce qui dit à `aggregation.validate_filters` qu'une telle clé n'est pas inconnue.
    row_targets: Mapping[str, RowTarget] = dataclass_field(default_factory=dict)

    @classmethod
    def compile(cls, defn: DocTypeDef, children: Mapping[str, DocTypeDef] | None = None) -> "CompiledDocType":
        """`children` : les définitions des DocTypes de lignes que `defn` cite (voir `DocTypeRegistry.register`)."""
        children = dict(children or {})
        names = [f.fieldname for f in defn.fields]
        conditions = {}
        # Les conditions d'un champ de LIGNE se compilent avec leur parent (`row_conditions`, plus bas) : seule la table sait ce que `parent_x` désigne.
        for f in () if defn.istable else defn.fields:
            mine = {
                kind: compile_expr(getattr(f, kind), names)
                for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on")
                if getattr(f, kind) is not None
            }
            if mine:
                conditions[f.fieldname] = mine
        row_models = {name: build_model(child) for name, child in children.items()}
        parent_names = [PARENT_PREFIX + p.fieldname for p in defn.fields if p.fieldtype != "Table" and p.fieldtype not in DECIMAL_TYPES]
        row_conditions: dict[str, dict[str, dict[str, Node]]] = {}
        by_name = defn.field_map
        for cname, child in children.items():
            row_names = [f.fieldname for f in child.fields] + parent_names
            holders = [f for f in defn.fields if f.fieldtype == "Table" and str(f.options) == cname]
            per_field = {}
            for cf in child.fields:
                mine = {
                    kind: compile_expr(getattr(cf, kind), row_names)
                    for kind in ("depends_on", "mandatory_depends_on", "read_only_depends_on")
                    if getattr(cf, kind) is not None
                }
                # Droits par champ : la condition d'une cellule qui lit le PARENT (`parent_x`) se voit dans la table. Si `x` est réservé
                # en lecture, le champ Table doit l'être au moins autant (une ligne suit le droit de sa table), sinon elle le révèle.
                for kind, tree in mine.items():
                    for used in sorted(referenced_fields(tree)):
                        source = by_name.get(used[len(PARENT_PREFIX):]) if used.startswith(PARENT_PREFIX) else None
                        for holder in holders if source is not None else ():
                            if not holder.covers(source):
                                raise ExprError(
                                    f"{cname}.{cf.fieldname}.{kind} lit {used!r}, réservé en lecture : la table {holder.fieldname!r} doit l'être "
                                    f"au moins autant (`permissions.read` parmi : {', '.join(sorted(source.read_grants or []))})"
                                )
                if mine:
                    per_field[cf.fieldname] = mine
            if per_field:
                row_conditions[cname] = per_field
        wf = defn.workflow
        transition_conditions = (
            {t.action: compile_expr(t.condition, names) for t in wf.transitions if t.condition is not None} if wf is not None else {}
        )
        # Les champs de ligne filtrables, par `table.champ`. Un enfant n'a jamais de champ Table (refusé au chargement) :
        # il n'y a donc qu'UN niveau, et `items.lignes.qte` n'existe pas.
        row_targets = {
            f"{f.fieldname}{ROW_SEP}{cf.fieldname}": RowTarget(f.fieldname, cf, TypeAdapter(python_type(cf)))
            for f in defn.fields
            if f.fieldtype == "Table" and (child := children.get(str(f.options))) is not None
            for cf in child.fields
        }
        return cls(
            defn,
            build_model(defn, row_models),
            {f.fieldname: TypeAdapter(python_type(f)) for f in defn.fields if f.fieldtype != "Table"},
            conditions,
            children,
            row_conditions,
            transition_conditions,
            row_targets,
        )

    @property
    def children_by_field(self) -> dict[str, DocTypeDef]:
        """Les mêmes enfants, mais par CHAMP Table — ce que demandent l'impression et tout ce qui rend des lignes.

        `children` est indexé par nom de DocType parce que c'est ce que la compilation manipule ; un rendu, lui,
        part du champ. La traduction (`options` du champ) se faisait à la main sur chaque site d'appel.
        """
        return {
            f.fieldname: child
            for f in self.definition.fields
            if f.fieldtype == "Table" and (child := self.children.get(str(f.options))) is not None
        }

    def validate_data(
        self, payload: Any, *, old: Mapping[str, Any] | None = None, rules: FormRules | None = None, carried: Carried | None = None,
    ) -> dict[str, Any]:
        """Valide un payload d'écriture et retourne le JSON à stocker (les `None` sont omis).

        `old` : le document avant modification. Fourni pour l'entrée d'un CLIENT, il active `read_only_depends_on` ; il ne
        l'est pas pour le résultat d'un hook, qui a le droit de poser un champ que l'interface verrouille. `rules` : ce que l'habillage
        de l'organisation resserre (`FormRules`), lui aussi pour l'entrée d'un client seulement. `carried` : des valeurs recopiées
        telles quelles, qui ne se rejugent pas (`Carried`).
        """
        if not isinstance(payload, dict):
            raise ValidationFailed("`data` doit être un objet")
        fields = self.definition.field_map

        def excused(error: Mapping[str, str]) -> bool:
            return carried is not None and carried.untouched(fields.get(_top(error)), _top(error), payload)

        try:
            clean = self.model.model_validate(payload).model_dump(mode="json", exclude_none=True)
        except ValidationError as e:
            errors = _errors(e)
            left = [error for error in errors if not excused(error)]
            if left or carried is None:
                raise ValidationFailed(details=left) from e
            clean = self._relaxed(frozenset(map(_top, errors))).model_validate(payload).model_dump(mode="json", exclude_none=True)
        for f in self.definition.fields:
            if f.fieldtype == "Table" and clean.get(f.fieldname) == []:
                del clean[f.fieldname]  # « aucune ligne » et « champ absent » sont la même chose : un seul état stocké
        errors = [error for error in self.rule_errors(clean, old, rules or NO_RULES) if not excused(error)]
        if errors:
            raise ValidationFailed(details=errors)
        return clean

    def _relaxed(self, raw: frozenset[str]) -> type[BaseModel]:
        """Le modèle du type où les clés `raw` passent telles quelles ; tout le reste se juge comme dans `self.model`."""
        rows = _ROWS.get(self.model)
        if rows is None:  # les modèles des lignes ne dépendent pas de `raw` : construits une fois (ils font plus de la moitié du coût)
            rows = _ROWS[self.model] = {name: build_model(child) for name, child in self.children.items()}
        mine = _RELAXED.setdefault(self.model, {})
        found = mine.get(raw)
        if found is None:
            if len(mine) >= MAX_RELAXED:
                del mine[next(iter(mine))]  # le plus ancien ; au pire on le reconstruit
            found = mine[raw] = build_model(self.definition, rows, raw)
        return found

    def rule_errors(self, clean: Mapping[str, Any], old: Mapping[str, Any] | None, rules: FormRules = NO_RULES) -> list[dict[str, str]]:
        """Ce que `validate_data` refuse APRÈS le schéma : conditions, obligations (du YAML et de l'organisation), champs figés, conditions des lignes.
        Aussi ce que l'écran « Fichiers » demande avant de proposer de vider un champ (`FileLibrary._may_empty`) : une seule logique, pas une copie
        qui divergerait."""
        return self._condition_errors(clean, old, rules) + self._row_errors(clean, old)

    def _condition_errors(self, clean: Mapping[str, Any], old: Mapping[str, Any] | None, rules: FormRules = NO_RULES) -> list[dict[str, str]]:
        """Revérifie côté serveur ce que l'interface applique (D22). Un client ne peut pas contourner l'obligation."""
        errors = []
        secrets = self.definition.secret_fields
        for f in self.definition.fields:
            cond = self.conditions.get(f.fieldname, {})
            visible = evaluate(cond["depends_on"], clean) if "depends_on" in cond else True
            # Rendu obligatoire par l'habillage de l'organisation : comme `required`, seulement s'il est visible.
            mandatory = f.required or f.fieldname in rules.mandatory
            required = (mandatory and visible) or ("mandatory_depends_on" in cond and evaluate(cond["mandatory_depends_on"], clean))
            if required and f.fieldname not in clean:
                errors.append({"field": f.fieldname, "msg": "Champ obligatoire", "type": "missing"})
            if old is None:
                continue
            # Un champ que le SERVEUR écrit lui-même (`compute`, `fetch_from`) n'est pas comparé : sa valeur
            # n'appartient pas au client, et elle est de toute façon réécrite juste après ce contrôle. Exiger
            # qu'un client renvoie un total qu'il n'a pas le droit de poser serait une cérémonie — et un piège
            # pour qui écrit un script, qui verrait « champ en lecture seule » pour un champ OMIS. C'est la même
            # position que celle tenue pour les habillages, qui refusent de poser une règle sur ces champs.
            if f.compute is not None or f.fetch_from is not None:
                continue
            new, before = clean.get(f.fieldname), old.get(f.fieldname)
            changed = not same_value(f, new, before, secret=f.fieldname in secrets)
            # `read_only` (toujours, du YAML ou de l'habillage) ou `read_only_depends_on` (vrai sur l'état AVANT) : un client ne change pas le champ ;
            # un hook, qui n'a pas `old`, le peut.
            read_only = f.read_only or f.fieldname in rules.read_only
            locked = read_only or ("read_only_depends_on" in cond and evaluate(cond["read_only_depends_on"], old))
            if locked and changed:
                errors.append({"field": f.fieldname, "msg": "Champ en lecture seule", "type": "read_only"})
            # `set_only_once` : libre tant qu'il est vide, figé dès qu'il a une valeur. Le champ qui NOMME le document l'est d'office (le nom ne bouge pas).
            elif before is not None and changed and self._set_once(f):
                errors.append({"field": f.fieldname, "msg": "Champ non modifiable une fois renseigné", "type": "set_only_once"})
        return errors

    def _set_once(self, f: FieldDef) -> bool:
        return f.set_only_once or f.fieldname in self.definition.naming_fields

    def _row_errors(self, clean: Mapping[str, Any], old: Mapping[str, Any] | None) -> list[dict[str, str]]:
        """Les conditions des champs de ligne, réévaluées côté serveur : une cellule rendue obligatoire par la nature du document
        (`mandatory_depends_on: "parent_purpose == 'Sortie'"`) ne peut pas manquer, quoi que le client ait envoyé ; une cellule
        `read_only_depends_on` vraie sur l'état ENREGISTRÉ ne peut pas changer."""
        errors: list[dict[str, str]] = []
        parent = {PARENT_PREFIX + k: v for k, v in clean.items() if not isinstance(v, list)}
        old_parent = {PARENT_PREFIX + k: v for k, v in old.items() if not isinstance(v, list)} if old is not None else {}
        for f in self.definition.fields:
            child = self.children.get(str(f.options)) if f.fieldtype == "Table" else None
            conds = self.row_conditions.get(child.name) if child else None
            if not child or not conds:
                continue
            old_rows = old.get(f.fieldname) if old is not None else None
            old_rows = old_rows if isinstance(old_rows, list) else []
            secrets = child.secret_fields
            for i, row in enumerate(clean.get(f.fieldname) or []):
                ctx = {**row, **parent}
                before = old_rows[i] if i < len(old_rows) and isinstance(old_rows[i], dict) else None
                for cf in child.fields:
                    c = conds.get(cf.fieldname, {})
                    visible = evaluate(c["depends_on"], ctx) if "depends_on" in c else True
                    required = (cf.required and visible) or ("mandatory_depends_on" in c and evaluate(c["mandatory_depends_on"], ctx))
                    if required and cf.fieldname not in row:
                        errors.append({"field": f"{f.fieldname}.{i}.{cf.fieldname}", "msg": "Champ obligatoire", "type": "missing"})
                    # `read_only_depends_on` se juge sur l'état ENREGISTRÉ (la ligne et le parent d'avant), comme pour un champ du
                    # document. Une ligne n'a pas d'identité : on la retrouve par sa POSITION — une insertion ou un réordonnancement
                    # peut donc la comparer à la voisine, limite assumée et commune aux deux interpréteurs (le Desk fait pareil).
                    # Une ligne NOUVELLE n'a rien d'enregistré à protéger : elle est libre, comme un document à la création.
                    if old is None or before is None or "read_only_depends_on" not in c:
                        continue
                    if evaluate(c["read_only_depends_on"], {**before, **old_parent}) and not same_value(
                        cf, row.get(cf.fieldname), before.get(cf.fieldname), secret=cf.fieldname in secrets
                    ):
                        errors.append({"field": f"{f.fieldname}.{i}.{cf.fieldname}", "msg": "Champ en lecture seule", "type": "read_only"})
        return errors

    def coerce_filter(self, fieldname: str, value: Any) -> Any:
        """Valide la valeur d'un filtre avec le type du champ (jamais de SQL construit sur une chaîne brute).

        `value` est une valeur (égalité) ou `[opérateur, valeur]`. Retourne la valeur validée, ou un `Filter`.
        """
        if fieldname == TAG_FILTER:
            return _tag_filter(value)
        # Une LIGNE de table enfant (`items.article`) : mêmes opérateurs que son type, sauf `!=` (voir ROW_REFUSED).
        if (target := self.row_targets.get(fieldname)) is not None:
            ftype = target.field.fieldtype
            test = _typed_filter(fieldname, target.adapter, ftype, value, FILTER_OPS[ftype] - ROW_REFUSED)
            return RowFilter(target.table, target.field, test)
        # `name` (l'identifiant du document) se filtre comme un texte : le Desk s'en sert pour retrouver le titre d'un lien.
        adapter = _SYSTEM_ADAPTERS[fieldname] if fieldname in SYSTEM_FILTERS else self.adapters[fieldname]
        ftype = SYSTEM_FILTERS[fieldname] if fieldname in SYSTEM_FILTERS else self.definition.field_map[fieldname].fieldtype
        return _typed_filter(fieldname, adapter, ftype, value, FILTER_OPS[ftype])


def _typed_filter(fieldname: str, adapter: TypeAdapter, ftype: str, value: Any, allowed: frozenset[str]) -> Any:
    """La valeur d'un filtre, validée avec le type du champ. `allowed` : les opérateurs permis — ceux du type, moins ce
    qu'un filtre de LIGNE ne peut pas dire. Un seul endroit valide les opérateurs, pour les deux sortes de filtres."""
    try:
        if isinstance(value, list):
            if len(value) != 2 or not isinstance(value[0], str):
                raise ValueError("un filtre à opérateur s'écrit [opérateur, valeur]")
            op, operand = value
            if op not in allowed:
                permis = ", ".join(sorted(allowed)) or "aucun"
                refusé = " (`!=` ne se dit pas sur une ligne : il faudrait « aucune ligne », pas « au moins une »)" if op in ROW_REFUSED else ""
                raise ValueError(f"opérateur {op!r} impossible sur {ftype} (permis : {permis}){refusé}")
            if op == "=":
                return adapter.validate_python(operand)
            if op == "like":
                if not isinstance(operand, str) or not operand or len(operand) > MAX_LIKE:
                    raise ValueError(f"`like` exige un texte de 1 à {MAX_LIKE} caractères")
                return Filter("like", operand)
            if op == "in":
                if not isinstance(operand, list) or len(operand) > MAX_IN:
                    raise ValueError(f"`in` exige une liste d'au plus {MAX_IN} valeurs")
                return Filter("in", [adapter.validate_python(v) for v in operand])
            if op == "between":
                if not isinstance(operand, list) or len(operand) != 2 or None in operand:
                    raise ValueError("`between` exige deux bornes, [de, à], comprises toutes les deux")
                low, high = (adapter.validate_python(v) for v in operand)
                # Un Decimal est validé en chaîne canonique : « 9.00 » se compare en nombre, pas en texte.
                if (Decimal(low) > Decimal(high)) if ftype in DECIMAL_TYPES else low > high:
                    raise ValueError("`between` : la première borne dépasse la seconde")
                return Filter("between", [low, high])
            return Filter(op, adapter.validate_python(operand))  # != > >= < <=
        if "=" not in allowed:
            raise ValueError(f"l'égalité est impossible sur {ftype} (permis : {', '.join(sorted(allowed)) or 'aucun'})")
        return adapter.validate_python(value)
    except ValidationError as e:
        raise ValidationFailed(f"filtre invalide sur {fieldname!r}", details=_errors(e)) from e
    except ValueError as e:
        raise ValidationFailed(f"filtre invalide sur {fieldname!r} : {e}") from None


def _tag_filter(value: Any) -> Any:
    """Le filtre `_tag` : un nom d'étiquette (a l'étiquette), `["!=", nom]` (ne l'a pas) ou `["in", [noms]]` (en a au moins une), chaque nom
    validé comme à la pose (`tags.normalize_tag`)."""
    try:
        if not isinstance(value, list):
            return normalize_tag(value)
        if len(value) != 2 or not isinstance(value[0], str):
            raise ValueError("un filtre à opérateur s'écrit [opérateur, valeur]")
        op, operand = value
        if op not in TAG_OPS:
            raise ValueError(f"opérateur {op!r} impossible sur une étiquette (permis : {', '.join(sorted(TAG_OPS))})")
        if op == "in":
            if not isinstance(operand, list) or not operand or len(operand) > MAX_IN:
                raise ValueError(f"`in` exige une liste de 1 à {MAX_IN} étiquettes")
            return Filter("in", [normalize_tag(v) for v in operand])
        return normalize_tag(operand) if op == "=" else Filter("!=", normalize_tag(operand))
    except ValueError as e:
        raise ValidationFailed(f"filtre invalide sur {TAG_FILTER!r} : {e}") from None


def _errors(e: ValidationError) -> list[dict[str, str]]:
    # Ni `input` ni `ctx` : une valeur refusée peut être sensible.
    return [
        {"field": ".".join(str(p) for p in err["loc"]), "msg": said(err), "type": err["type"]}
        for err in e.errors(include_url=False, include_input=False, include_context=False)
    ]
