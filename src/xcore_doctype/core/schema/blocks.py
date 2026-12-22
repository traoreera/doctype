"""Les sous-modèles de la définition : layout, hooks, naming, mapping, created_from (process/architecture.md)."""


from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.core.naming import SeriesPattern

from xcore_doctype.core.schema.fields import ACTION_HOOK_EVENTS, ACTION_HOOK_RE, HOOK_EVENTS, MAX_TABS, NAMING_FIELD_TYPES, TRUSTED_HOOK_RE
from .fields import _ACTIONS, _CONVENTION_LABEL, _DocTypeName, _FieldGrant, _Fieldname, _FIELDNAME_RE, _Grant, _Module, _PrincipalAttr  # noqa: F401

if TYPE_CHECKING:  # pragma: no cover - doctype_def importe ce module
    from xcore_doctype.core.schema.doctype_def import DocTypeDef


class LayoutSection(BaseModel):
    """Une section du formulaire : des colonnes de champs (process/doctype.md §12), rangée dans un onglet quand la fiche en a (`tab`, voir
    `layout_tab_problems`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tab: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None  # « » seul n'est pas un nom
    section: Annotated[str, StringConstraints(min_length=1, max_length=140)] | None = None
    collapsible: StrictBool = False
    collapsed: StrictBool = False
    columns: list[list[_Fieldname]] = PydanticField(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _check(self) -> "LayoutSection":
        if self.collapsed and not self.collapsible:
            raise ValueError("`collapsed` exige `collapsible: true`")
        if any(not col for col in self.columns):
            raise ValueError("une colonne ne peut pas être vide")
        return self


def layout_tab_problems(tabs: list[str | None]) -> list[str]:
    """Les onglets d'une disposition, donnés par le `tab` de chaque section dans l'ordre : soit aucune section n'en nomme, soit toutes ; les
    sections d'un même onglet se suivent (un onglet n'apparaît pas deux fois) ; au plus `MAX_TABS`. La MÊME règle pour le YAML et pour
    l'habillage de formulaire d'une organisation (`overrides.validate_form_override`)."""
    named = [t for t in tabs if t is not None]
    if not named:
        return []
    problems: list[str] = []
    if len(named) != len(tabs):
        missing = ", ".join(str(i) for i, t in enumerate(tabs) if t is None)
        problems.append(f"une fiche à onglets range CHAQUE section dans un onglet (`tab`) : section(s) {missing} sans onglet")
    seen: list[str] = []
    for t in named:
        if seen and seen[-1] == t:
            continue
        if t in seen:
            problems.append(f"les sections de l'onglet {t!r} doivent se suivre")
            continue
        seen.append(t)
    if len(seen) > MAX_TABS:
        problems.append(f"au plus {MAX_TABS} onglets ({len(seen)})")
    return problems


def complete_layout(sections: list[dict[str, Any]], visible: list[str]) -> list[dict[str, Any]]:
    """Ajoute à une disposition les champs `visible` qu'elle ne place pas, dans un dernier bloc sans titre : ajouter un champ ne le cache
    jamais en silence. Sur une fiche à onglets, ce bloc ferme le PREMIER onglet, celui qui s'ouvre. Sert au YAML (`effective_layout`) ET à
    l'habillage d'une organisation (`overrides.apply_form_override`), qui ne place pas les tables et ignore les champs ajoutés après lui."""
    # `tab` n'apparaît que sur une fiche à onglets : une disposition sans onglet garde exactement sa forme d'avant.
    out = [dict(sec) for sec in sections]
    placed = {n for sec in out for col in sec.get("columns") or [] for n in col}
    rest = [n for n in visible if n not in placed]
    if rest:
        first = out[0].get("tab") if out else None
        at = next((i for i, sec in enumerate(out) if sec.get("tab") != first), len(out))  # après la dernière section du premier onglet
        out.insert(at, {**({"tab": first} if first is not None else {}), "section": None, "collapsible": False, "collapsed": False, "columns": [rest]})
    return out


def check_layout(defn: "DocTypeDef") -> None:
    """La disposition du YAML : des onglets cohérents, et chaque champ visible placé au plus une fois."""
    names = {f.fieldname for f in defn.fields}
    hidden = {f.fieldname for f in defn.fields if f.hidden}
    for problem in layout_tab_problems([s.tab for s in defn.layout or []]):
        raise ValueError(f"layout: {problem}")
    placed: set[str] = set()
    for section in defn.layout or []:
        for column in section.columns:
            for name in column:
                if name not in names:
                    raise ValueError(f"layout: champ inconnu {name!r}")
                if name in hidden:
                    raise ValueError(f"layout: le champ caché {name!r} ne peut pas être placé")
                if name in placed:
                    raise ValueError(f"layout: champ placé deux fois {name!r}")
                placed.add(name)


class HooksDef(BaseModel):
    """Hooks d'un DocType (D2, D4, D16).

    - `"sales.check_credit"` : nom d'un hook de confiance enregistré dans le registre (voir `hooks.HookRegistry`) ;
    - `"action:sales_rules.check_credit"` : action d'un plugin (typiquement sandboxé), appelée AVANT la transaction (D21).
    `after_save` n'accepte que des hooks de confiance : une notification ne peut rien annuler. `on_submit` et `on_cancel`
    aussi : ils tournent DANS la transaction (ce qu'un plugin sandboxé, appelé hors transaction, ne peut pas faire).
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    on_validate: list[str] = PydanticField(default_factory=list, alias="validate")
    before_save: list[str] = PydanticField(default_factory=list)
    after_save: list[str] = PydanticField(default_factory=list)
    on_submit: list[str] = PydanticField(default_factory=list)
    on_cancel: list[str] = PydanticField(default_factory=list)
    before_insert: list[str] = PydanticField(default_factory=list)  # création seulement, dans la transaction, après before_save : peut modifier et refuser
    after_insert: list[str] = PydanticField(default_factory=list)  # création seulement, après le commit
    on_trash: list[str] = PydanticField(default_factory=list)  # dans la transaction, juste avant la suppression : peut la refuser
    after_delete: list[str] = PydanticField(default_factory=list)  # après le commit de la suppression
    before_cancel: list[str] = PydanticField(default_factory=list)  # `submittable` : dans la transaction de l'annulation, avant `on_cancel`
    on_update_after_submit: list[str] = PydanticField(default_factory=list)  # `submittable` : un document soumis dont un champ `allow_on_submit` a changé
    # `submittable` : APRÈS le commit de la transition. Le seul endroit d'un effet EXTÉRIEUR (courriel, API, webhook) :
    # dans `on_submit` il ne pourrait plus être défait si une écriture suivante échouait (traoreera/doctype#59).
    after_submit: list[str] = PydanticField(default_factory=list)
    after_cancel: list[str] = PydanticField(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "HooksDef":
        for event in HOOK_EVENTS:
            seen: set[str] = set()
            for ref in self.for_event(event):
                if ref in seen:
                    raise ValueError(f"hooks.{event}: hook dupliqué {ref!r}")
                seen.add(ref)
                if ref.startswith("action:"):
                    if event not in ACTION_HOOK_EVENTS:
                        raise ValueError(
                            f"hooks.{event}: `action:` interdit (les hooks sandboxés précèdent la transaction, D21 : "
                            "ils ne peuvent ni la rejoindre ni suivre le commit)"
                        )
                    if not ACTION_HOOK_RE.match(ref):
                        raise ValueError(f"hooks.{event}: référence d'action invalide {ref!r} (attendu action:plugin.action)")
                elif not TRUSTED_HOOK_RE.match(ref):
                    raise ValueError(f"hooks.{event}: nom de hook invalide {ref!r}")
        return self

    def for_event(self, event: str) -> list[str]:
        return list(self.on_validate if event == "validate" else getattr(self, event))

    def all_refs(self) -> list[str]:
        return [r for e in HOOK_EVENTS for r in self.for_event(e)]


class NamingField(BaseModel):
    """`naming: {field: code}` : le nom du document est la valeur de ce champ (obligatoire, unique par nature : une seconde création est refusée, 409)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: _Fieldname


_NAMING_TOKEN = re.compile(r"\{([a-z][a-z0-9_]{0,62})(?:\.([a-z][a-z0-9_]{0,62}))?\}")


class NamingTemplate(BaseModel):
    """`naming: {template: "{account_number} - {company.abbr}"}` : le nom est COMPOSÉ par le serveur (traoreera/doctype#69).

    Du texte fixe et des jetons : `{champ}` (une valeur du document) ou `{lien.champ}` (un champ du document qu'un Link désigne, un
    seul saut). Calculé à la création, une fois les hooks passés (ils voient `name is None`, comme pour une série) ; un jeton vide
    refuse la création en nommant le champ, et un nom déjà pris la refuse aussi (409) : le nom est unique par construction. Les champs
    cités ne changent plus ensuite, comme le champ de `naming: {field: …}` — le nom doit continuer de dire ce que le document contient.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    template: Annotated[str, StringConstraints(min_length=3, max_length=200)]

    @model_validator(mode="after")
    def _parse(self) -> "NamingTemplate":
        if not self.tokens:
            raise ValueError("naming.template: au moins un jeton `{champ}` ou `{lien.champ}` (un nom fixe nommerait UN seul document)")
        if "{" in _NAMING_TOKEN.sub("", self.template) or "}" in _NAMING_TOKEN.sub("", self.template):
            raise ValueError("naming.template: accolade hors d'un jeton `{champ}` ou `{lien.champ}` (minuscules, chiffres, `_`)")
        return self

    @property
    def tokens(self) -> list[tuple[str, str | None]]:
        """Les jetons, dans l'ordre : (champ du document, champ de la cible ou None)."""
        return [(m.group(1), m.group(2)) for m in _NAMING_TOKEN.finditer(self.template)]

    def render(self, value: Callable[[str, str | None], str]) -> str:
        return _NAMING_TOKEN.sub(lambda m: value(m.group(1), m.group(2)), self.template)


class NamingSeries(BaseModel):
    """`naming: {series: "FA-{YYYY}-{#####}"}` : les noms viennent d'un compteur par tenant (voir naming.py, D7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    series: str

    @model_validator(mode="after")
    def _parse(self) -> "NamingSeries":
        try:
            SeriesPattern.parse(self.series)
        except ValueError as e:
            raise ValueError(f"naming.series: {e}") from None
        return self


def check_naming(defn: "DocTypeDef") -> None:
    """Les champs dont le NOM est tiré : ils existent, et leur valeur est là avant l'écriture."""
    naming, by_name = defn.naming, defn.field_map
    if isinstance(naming, NamingField):
        target = by_name.get(naming.field)
        if target is None:
            raise ValueError(f"naming.field: champ inconnu {naming.field!r}")
        if target.fieldtype not in NAMING_FIELD_TYPES or not target.required or target.depends_on is not None:
            raise ValueError(f"naming.field: {naming.field!r} doit être `required: true`, sans `depends_on`, de type {', '.join(NAMING_FIELD_TYPES)}")
        if target.fetch_from is not None:
            raise ValueError(f"naming.field: {naming.field!r} ne peut pas être rempli par `fetch_from` (le nom doit exister avant l'écriture)")
    if isinstance(naming, NamingTemplate):
        for first, rest in naming.tokens:
            target = by_name.get(first)
            if target is None:
                raise ValueError(f"naming.template: champ inconnu {first!r}")
            if rest is not None and target.fieldtype != "Link":
                raise ValueError(f"naming.template: {{{first}.{rest}}} exige que {first!r} soit un Link (c'est un {target.fieldtype})")
            if rest is None and target.fieldtype not in NAMING_FIELD_TYPES:
                raise ValueError(f"naming.template: {first!r} doit être de type {', '.join(NAMING_FIELD_TYPES)} (c'est un {target.fieldtype})")


def check_rename(defn: "DocTypeDef") -> None:
    """`allow_rename` : seulement quand le nom est libre, ni imposé par le moteur ni tiré du contenu."""
    if not defn.allow_rename:
        return
    naming = defn.naming
    bad = [k for k, v in {"istable": defn.istable, "single": defn.single, "source": defn.source is not None,
                          "naming owner": naming == "owner", "naming series": isinstance(naming, NamingSeries), "naming field": isinstance(naming, NamingField),
                          "naming template": isinstance(naming, NamingTemplate)}.items() if v]
    if bad:
        raise ValueError(f"allow_rename: n'a pas de sens avec {', '.join(bad)} (le nom n'est pas libre)")


class MappingQuantity(BaseModel):
    """Le couple de quantités qui fait le « reste à faire » : le champ de la ligne SOURCE, celui de la ligne CIBLE.

    Sans lui, le mapper recopie des quantités pleines et rien n'empêche de transférer deux fois. Avec lui,
    `restant = quantité source − somme des quantités déjà citées` (process/mapper.md §5).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: _Fieldname
    target: _Fieldname


class MappingLines(BaseModel):
    """Comment les lignes d'une table de la source remplissent une table de la cible.

    `reference` et `document` nomment les deux champs de la ligne CIBLE qui gardent la trace de son origine (l'indice
    de la ligne source, et le document source). Ils sont normalement `read_only` — l'utilisateur ne doit pas les
    retoucher — et le moteur les écrit lui-même, puis les VÉRIFIE à l'écriture (process/mapper.md §4).
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    from_: _Fieldname = PydanticField(alias="from")
    reference: _Fieldname | None = None
    document: _Fieldname | None = None
    quantity: MappingQuantity | None = None
    # Comme au niveau du document : seulement les EXCEPTIONS à la recopie par même nom (`champ cible: champ source`).
    fields: dict[_Fieldname, _Fieldname] = PydanticField(default_factory=dict)
    exclude: list[_Fieldname] = PydanticField(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "MappingLines":
        if self.quantity is not None and self.reference is None:
            raise ValueError("quantity: exige `reference` (sans elle, on ne sait pas quelle ligne source a déjà été servie)")
        if self.quantity is not None and self.document is None:
            raise ValueError(
                "quantity: exige `document` (c'est par ce champ que le moteur retrouve les documents déjà émis pour cette source ; "
                "sans lui il faudrait parcourir tout le type)"
            )
        if self.document is not None and self.document == self.reference:
            raise ValueError("`document` et `reference` ne peuvent pas être le même champ")
        for target_field in self.fields:
            if target_field in self.exclude:
                raise ValueError(f"fields: {target_field!r} est aussi dans `exclude`")
        return self


class CreatedFrom(BaseModel):
    """« Ce type se crée depuis celui-là » : de quoi préremplir un brouillon (process/mapper.md).

    Déclaré sur la CIBLE : son plugin possède ses champs et sait les remplir, un module nouveau se branche sans
    toucher au YAML de la source, et le droit en jeu est son propre `create`. Le bouton, lui, s'affiche sur la source.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: _DocTypeName
    label: Annotated[str, StringConstraints(min_length=1, max_length=140)] | None = None
    # L'état qu'il faut à la source. `submitted` par défaut : on ne transfère pas un brouillon, et un document soumis
    # est FIGÉ, ce qui rend l'indice de ses lignes stable — toute la référence de ligne en dépend.
    source_status: Literal["submitted", "draft", "any"] = "submitted"
    fields: dict[_Fieldname, _Fieldname] = PydanticField(default_factory=dict)
    exclude: list[_Fieldname] = PydanticField(default_factory=list)
    # `champ Table de la cible: comment le remplir`.
    lines: dict[_Fieldname, MappingLines] = PydanticField(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "CreatedFrom":
        for target_field in self.fields:
            if target_field in self.exclude:
                raise ValueError(f"fields: {target_field!r} est aussi dans `exclude`")
        return self


