"""Habillages `form` — extrait de `features/overrides.py` (découpe architecture.md §4)."""

from __future__ import annotations

from typing import Any, Mapping
from pydantic import ValidationError
from xcore_doctype.core import fieldtypes
from xcore_doctype.core.builder import NO_RULES, FormRules
from xcore_doctype.core.decimals import canonical
from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, NO_DEFAULT_TYPES, TODAY, FieldDef, complete_layout, layout_tab_problems

from xcore_doctype.features.overrides._common import MAX_FORM_TWEAKS, check_size


# Ce qu'un habillage retouche sur un champ : l'AFFICHAGE (`/meta` seulement)...
_DISPLAY_KEYS = ("label", "hidden", "description")
# ... et l'ÉCRITURE (le serveur l'applique pour l'organisation, voir `form_rules`) : il ne fait que RESSERRER le YAML.
_WRITE_KEYS = ("read_only", "mandatory", "default")
_FIELD_KEYS = _DISPLAY_KEYS + _WRITE_KEYS

_ABSENT = object()


def validate_form_override(compiled: Any, config: object) -> dict[str, Any]:
    """Valide un habillage de formulaire et rend sa forme canonique (`{"layout": [...], "fields": {...}}`).

    `layout` : mêmes règles que la clé `layout` d'une définition (champ connu, non caché, placé une seule fois, ≤ 4 colonnes).
    `fields` : des retouches sur des champs connus, d'affichage (`label`, `hidden`, `description`) ou d'écriture (`read_only`, `mandatory`,
    `default` : voir `_tightening`, qui dit ce qu'un habillage ne peut pas faire).
    """
    if not isinstance(config, dict):
        raise ValidationFailed("habillage de formulaire : le corps doit être un objet")
    check_size(config, "habillage de formulaire")
    unknown = set(config) - {"layout", "fields", "added", "options"}  # `options` : valeurs ajoutées aux Select du type
    if unknown:
        raise ValidationFailed(f"habillage de formulaire : clés inconnues {sorted(unknown)}")
    definition = compiled.definition
    fields = {f.fieldname: f for f in definition.fields}
    hidden = {f.fieldname for f in definition.fields if f.hidden}
    out: dict[str, Any] = {}
    # Les champs que l'organisation AJOUTE se placent dans SA disposition comme les autres (le Form Builder du Desk les range où on les
    # dépose) ; sans ça, ils finiraient toujours dans le dernier bloc. Leurs propriétés vivent dans leur propre définition (`added`), pas
    # dans `fields` : seuls les champs du type se retouchent.
    added = config.get("added")
    cleaned_added = _clean_added(added, fields) if added is not None else None
    placeable = set(fields) | {a["fieldname"] for a in cleaned_added or []}
    placeable_hidden = hidden | {a["fieldname"] for a in cleaned_added or [] if a.get("hidden") is True}

    layout = config.get("layout")
    if layout is not None:
        if not isinstance(layout, list):
            raise ValidationFailed("habillage de formulaire : `layout` doit être une liste")
        sections: list[dict[str, Any]] = []
        for i, s in enumerate(layout):
            if not isinstance(s, dict):
                raise ValidationFailed(f"habillage de formulaire : layout.{i} doit être un objet")
            bad = set(s) - {"tab", "section", "collapsible", "collapsed", "columns"}
            if bad:
                raise ValidationFailed(f"habillage de formulaire : layout.{i} clés inconnues {sorted(bad)}")
            columns = s.get("columns")
            if not isinstance(columns, list):
                raise ValidationFailed(f"habillage de formulaire : layout.{i}.columns doit être une liste")
            tab = s.get("tab")
            if tab is not None:
                tab = tab.strip() if isinstance(tab, str) else tab
                if not isinstance(tab, str) or not 1 <= len(tab) <= 60:  # comme le YAML : sans les blancs autour, de 1 à 60 caractères
                    raise ValidationFailed(f"habillage de formulaire : layout.{i}.tab : un nom d'onglet de 1 à 60 caractères")
            sections.append({**({"tab": tab} if tab is not None else {}), "section": s.get("section"),
                             "collapsible": bool(s.get("collapsible", False)), "collapsed": bool(s.get("collapsed", False)), "columns": columns})
        placed: set[str] = set()
        problems = [f"layout: {p}" for p in layout_tab_problems([sec.get("tab") for sec in sections])]  # les règles d'onglets du YAML
        for i, section in enumerate(sections):
            if not 1 <= len(section["columns"]) <= 4:
                problems.append(f"layout.{i}: entre 1 et 4 colonnes")
            if section["collapsed"] and not section["collapsible"]:
                problems.append(f"layout.{i}: `collapsed` exige `collapsible: true`")
            for ci, col in enumerate(section["columns"]):
                if not isinstance(col, list) or not col:
                    problems.append(f"layout.{i}.columns.{ci}: une liste de champs non vide")
                    continue
                for name in col:
                    if not isinstance(name, str) or name not in placeable:
                        problems.append(f"layout.{i}: champ inconnu {name!r}")
                    elif name in placeable_hidden:
                        problems.append(f"layout.{i}: le champ caché {name!r} ne peut pas être placé")
                    elif name in placed:
                        problems.append(f"layout.{i}: champ placé deux fois {name!r}")
                    else:
                        placed.add(name)
        if problems:
            raise ValidationFailed("habillage de formulaire invalide : " + "; ".join(problems))
        # Une disposition IDENTIQUE à celle du YAML n'est pas un habillage : la garder la figerait (des onglets que le plugin ajoute ensuite
        # ne paraîtraient jamais pour cette organisation). Le Desk propose la disposition courante quand on n'en a pas encore enregistré.
        if sections != definition.effective_layout():
            out["layout"] = sections

    tweaks = config.get("fields")
    if tweaks is not None:
        if not isinstance(tweaks, dict):
            raise ValidationFailed("habillage de formulaire : `fields` doit être un objet")
        if len(tweaks) > MAX_FORM_TWEAKS:
            raise ValidationFailed(f"habillage de formulaire trop volumineux : au plus {MAX_FORM_TWEAKS} champs retouchés", code="override_too_large")
        clean: dict[str, Any] = {}
        problems = []
        for name, spec in tweaks.items():
            if name not in fields:
                problems.append(f"fields.{name}: champ inconnu")
                continue
            if not isinstance(spec, dict):
                problems.append(f"fields.{name}: doit être un objet")
                continue
            bad = set(spec) - set(_FIELD_KEYS)
            if bad:
                problems.append(f"fields.{name}: clés inconnues {sorted(bad)}")
                continue
            entry: dict[str, Any] = {}
            for key in _DISPLAY_KEYS:
                if key not in spec:
                    continue
                value = spec[key]
                if key == "hidden":
                    if not isinstance(value, bool):
                        problems.append(f"fields.{name}.hidden: doit être un booléen")
                        continue
                elif not isinstance(value, str) or not value.strip():
                    problems.append(f"fields.{name}.{key}: du texte non vide")
                    continue
                entry[key] = value
            tightened, refused = _tightening(compiled, fields[name], spec)
            entry.update(tightened)
            problems += refused
            if entry.get("hidden") is True and (why := _unhideable(fields[name], "default" in tightened)) is not None:
                problems.append(f"fields.{name}.hidden: {why}")
            if entry:
                clean[name] = entry
        if problems:
            raise ValidationFailed("habillage de formulaire invalide : " + "; ".join(problems))
        out["fields"] = clean

    if cleaned_added is not None:
        out["added"] = cleaned_added
    options = config.get("options")
    if options is not None:
        if not isinstance(options, dict):
            raise ValidationFailed("habillage de formulaire : `options` doit être un objet")
        if len(options) > MAX_FORM_TWEAKS:
            raise ValidationFailed("trop de Select retouchés", code="override_too_large")
        clean_options: dict[str, list[str]] = {}
        problems = []
        for name, values in options.items():
            field = fields.get(name)
            if field is None or field.fieldtype != "Select":
                problems.append(f"options.{name}: champ Select inconnu")
                continue
            if not isinstance(values, list) or len(values) > 100:
                problems.append(f"options.{name}: au plus 100 valeurs texte")
                continue
            base = set(field.options or [])
            seen: set[str] = set()
            cleaned_values: list[str] = []
            for i, value in enumerate(values):
                if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
                    problems.append(f"options.{name}.{i}: texte de 1 à 80 caractères")
                elif value.strip() in base or value.strip() in seen:
                    problems.append(f"options.{name}.{i}: valeur déjà présente")
                else:
                    seen.add(value.strip())
                    cleaned_values.append(value.strip())
            if cleaned_values:
                clean_options[name] = cleaned_values
        if problems:
            raise ValidationFailed("habillage de formulaire invalide : " + "; ".join(problems))
        if clean_options:
            out["options"] = clean_options
    return out


# ── Champs ajoutés par l'organisation (process/programme.md §3.5) ────────────────────────────────────────────────
# Le préfixe réservé : un champ ajouté par une organisation ne peut jamais entrer en collision avec un champ que le plugin
# ajoutera plus tard à son YAML, et on voit d'où il vient en le lisant. Même raison que le `<plugin>_` des extensions (D26).
CUSTOM_PREFIX = "custom_"

# Ce qu'une organisation peut ajouter. Les types ABSENTS le sont pour une raison, pas par prudence :
#  - `Link` / `DynamicLink` : le registre ne connaît pas ces champs (ils sont par organisation), donc `references_to` ne les
#    verrait pas — on pourrait supprimer un document encore cité. L'intégrité des liens passe avant la souplesse.
#  - `Table` : il faudrait un DocType de lignes, qui n'existe pas par organisation.
#  - `Password` : le scellement se règle sur la définition compilée du type, pas sur celle d'une organisation.
#  - `Image` / `Attach` : un fichier se rattache à une place (type, champ) que l'écran « Fichiers » construit depuis le type.
ADDED_TYPES = (
    "Text", "LongText", "Select", "Number", "Int", "Percent", "Decimal", "Currency", "Rating",
    "Date", "Datetime", "Time", "Duration", "Boolean", "Color", "Code", "JSON", "TextEditor",
)
_ADDED_KEYS = ("fieldname", "fieldtype", "label", "description", "required", "default", "options", "decimals", "stars", "in_list_view", "hidden")


def _clean_added(added: Any, existing: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Les champs qu'une organisation ajoute à ce type : leur forme canonique, ou un refus qui dit pourquoi.

    On ne valide ici que ce qui est PROPRE à l'habillage (préfixe réservé, type permis, pas de collision) : le reste — un défaut
    compatible, des `options` pour un Select, des `decimals` pour un Decimal — est vérifié par `parse_definition` quand la
    définition fusionnée repasse par le schéma, exactement comme pour une extension de plugin (D26).
    """
    if not isinstance(added, list):
        raise ValidationFailed("habillage de formulaire : `added` doit être une liste")
    if len(added) > MAX_FORM_TWEAKS:
        raise ValidationFailed(f"habillage de formulaire trop volumineux : au plus {MAX_FORM_TWEAKS} champs ajoutés", code="override_too_large")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    problems: list[str] = []
    for i, spec in enumerate(added):
        if not isinstance(spec, dict):
            problems.append(f"added.{i}: doit être un objet")
            continue
        if bad := sorted(set(spec) - set(_ADDED_KEYS)):
            problems.append(f"added.{i}: clés inconnues {bad}")
            continue
        name, ftype = spec.get("fieldname"), spec.get("fieldtype")
        if not isinstance(name, str) or not name.startswith(CUSTOM_PREFIX) or len(name) <= len(CUSTOM_PREFIX):
            problems.append(f"added.{i}.fieldname: doit commencer par `{CUSTOM_PREFIX}` (un champ ajouté par une organisation ne masque jamais un champ du type)")
            continue
        if name in existing:
            problems.append(f"added.{i}: {name!r} existe déjà dans ce type")
            continue
        if name in seen:
            problems.append(f"added.{i}: {name!r} ajouté deux fois")
            continue
        if ftype not in ADDED_TYPES:
            problems.append(f"added.{i}.fieldtype: {ftype!r} ne peut pas être ajouté par une organisation (permis : {', '.join(ADDED_TYPES)})")
            continue
        seen.add(name)
        out.append({k: v for k, v in spec.items() if v is not None})
    if problems:
        raise ValidationFailed("habillage de formulaire invalide : " + "; ".join(problems))
    return out


def _opaque(f: FieldDef) -> str | None:
    """Pourquoi ce champ échappe aux retouches d'écriture d'un habillage, ou `None`. Le serveur l'écrit ou le garde à sa façon : une table se
    valide ligne à ligne, un secret se relit masqué (scellé), un fichier se dépose puis se cite, un `fetch_from` se recopie du document lié.
    Ni obligatoire, ni lecture seule, ni valeur par défaut : ce que le YAML en dit reste la seule règle (les mêmes que `/bulk` écarte)."""
    if f.fieldtype == "Table":
        return "une table se valide ligne à ligne"
    if f.fieldtype == "Password":
        return "un secret se relit masqué"
    if f.fieldtype in FILE_TYPES:
        return "un fichier se dépose, il ne se saisit pas"
    if f.fetch_from is not None:
        return "un champ `fetch_from` est recopié du document lié par le serveur"
    return None


def _no_default(compiled: Any, f: FieldDef) -> str | None:
    """Pourquoi ce champ ne peut pas recevoir de valeur par défaut d'un habillage (les règles du YAML : `schema.FieldDef._check`, et plus), ou `None`."""
    if (why := _opaque(f)) is not None:
        return why
    if f.fieldtype in NO_DEFAULT_TYPES:
        return f"un champ {f.fieldtype} n'a pas de valeur par défaut"
    if f.unique or f.fieldname in compiled.definition.naming_fields:
        # Chaque création sans valeur recevrait la même : la seconde serait refusée (doublon, ou nom déjà pris).
        return "une valeur unique (ou qui nomme le document) ne se devine pas"
    return None


def _default_value(compiled: Any, f: FieldDef, value: Any) -> Any:
    """La valeur par défaut sous sa forme ÉCRITE : validée par le type du champ comme une écriture (stricte : `"12"` n'est pas 12, un flottant
    n'est pas un Decimal), canonique (`"12.5"` -> `"12.500"`). `today` (Date) et `now` (Datetime) se résolvent à chaque création, comme dans le YAML."""
    if (f.fieldtype == "Date" and value == TODAY) or (f.fieldtype == "Datetime" and value == fieldtypes.NOW):
        return value
    return compiled.adapters[f.fieldname].validate_python(value)


def _tightening(compiled: Any, f: FieldDef, spec: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Les retouches d'ÉCRITURE d'un champ (`read_only`, `mandatory`, `default`) : leur forme canonique, et ce qui est refusé.

    Un habillage ne fait que RESSERRER : il ne rend ni facultatif un champ obligatoire du YAML, ni modifiable un champ en lecture seule.
    Aucune retouche d'écriture sur une table, un secret, un fichier ni un `fetch_from` (`_opaque`). Un champ rendu obligatoire doit pouvoir
    être rempli : ni caché (YAML ou habillage), ni en lecture seule, ni verrouillé par sa condition (`read_only_depends_on`) ; un champ
    obligatoire du YAML ne se verrouille que s'il a une valeur par défaut (le Desk ne saisit pas un champ en lecture seule, même à la création),
    et jamais quand une condition le rend obligatoire (`mandatory_depends_on`). Une valeur par défaut est validée par le type du champ,
    comme une écriture, jamais sur une valeur unique ni sur le champ qui nomme le document. Ce qui est refusé manque à la forme canonique :
    `form_rules` s'en sert aussi pour relire, tolérante, un habillage devenu invalide.
    """
    name = f.fieldname
    opaque = _opaque(f)
    out: dict[str, Any] = {}
    problems: list[str] = []
    if spec.get("default") is not None:  # `default: null` : pas de défaut d'habillage (celui du YAML s'applique)
        reason = _no_default(compiled, f)
        if reason is not None:
            problems.append(f"fields.{name}.default: pas de valeur par défaut ici ({reason})")
        else:
            try:
                out["default"] = _default_value(compiled, f, spec["default"])
            except (ValidationError, ValueError, TypeError):
                problems.append(f"fields.{name}.default: ce n'est pas une valeur de {f.fieldtype} (écriture stricte)")
    if "read_only" in spec:
        value = spec["read_only"]
        if not isinstance(value, bool):
            problems.append(f"fields.{name}.read_only: doit être un booléen")
        elif not value and f.read_only:
            problems.append(f"fields.{name}.read_only: le champ est en lecture seule dans la définition (un habillage ne fait que resserrer)")
        elif value and not f.read_only and opaque is not None:
            problems.append(f"fields.{name}.read_only: un habillage ne le verrouille pas ({opaque})")
        elif value and not f.read_only and f.required and f.default is None and "default" not in out:
            problems.append(f"fields.{name}.read_only: un champ obligatoire sans valeur par défaut ne se verrouille pas (personne ne pourrait le remplir)")
        elif value and not f.read_only and f.mandatory_depends_on is not None:
            # Verrouillé, il ne se remplirait plus le jour où sa condition le rend obligatoire : aucun document n'atteindrait cet état.
            problems.append(f"fields.{name}.read_only: un champ rendu obligatoire par sa condition (`mandatory_depends_on`) ne se verrouille pas")
        else:
            out["read_only"] = value
    if "mandatory" in spec:
        value = spec["mandatory"]
        locked = f.read_only or out.get("read_only") is True
        if not isinstance(value, bool):
            problems.append(f"fields.{name}.mandatory: doit être un booléen")
        elif not value and f.required:
            problems.append(f"fields.{name}.mandatory: le champ est obligatoire dans la définition (un habillage ne fait que resserrer)")
        elif value and not f.required and opaque is not None:
            problems.append(f"fields.{name}.mandatory: un habillage ne le rend pas obligatoire ({opaque})")
        elif value and not f.required and (f.hidden or spec.get("hidden") is True):
            problems.append(f"fields.{name}.mandatory: un champ caché ne peut pas être obligatoire (personne ne pourrait le remplir)")
        elif value and not f.required and locked:
            problems.append(f"fields.{name}.mandatory: un champ en lecture seule ne peut pas être obligatoire (personne ne pourrait le remplir)")
        elif value and not f.required and f.read_only_depends_on is not None:
            # Exigé ET figé par sa condition : un document dans cet état sans valeur ne se modifierait plus du tout (ni pour le remplir, ni pour en sortir).
            problems.append(f"fields.{name}.mandatory: un champ que sa condition verrouille (`read_only_depends_on`) ne peut pas être obligatoire")
        else:
            out["mandatory"] = value
    return out, problems


def _unhideable(f: FieldDef, org_default: bool) -> str | None:
    """Pourquoi un habillage ne MASQUE pas ce champ, ou `None` : obligatoire dans le YAML (`required` ou `mandatory_depends_on`) et sans valeur
    par défaut (du YAML ou de cet habillage), personne ne le remplirait ; le Desk ne montre ni ne vérifie un champ masqué, le serveur l'exigerait.
    Avec un défaut, le Desk le pré-remplit et l'envoie. (Obligatoire par l'habillage lui-même : `_tightening` refuse déjà masqué.)"""
    if f.hidden or not (f.required or f.mandatory_depends_on is not None) or f.default is not None or org_default:
        return None
    return "un champ obligatoire sans valeur par défaut ne se masque pas (personne ne pourrait le remplir)"


def form_base(compiled: Any) -> dict[str, dict[str, Any]]:
    """Ce que la DÉFINITION impose à chaque champ, habillage à part (`required`, `read_only`, `hidden`, `default`), pour les seuls champs qui en
    ont. `/meta` ne le dit plus une fois l'habillage appliqué ; l'éditeur du Desk en a besoin pour griser ce qu'un habillage ne desserre pas."""
    out: dict[str, dict[str, Any]] = {}
    for f in compiled.definition.fields:
        entry: dict[str, Any] = {key: True for key in ("required", "read_only", "hidden") if getattr(f, key)}
        if f.default is not None:
            entry["default"] = canonical(f.default, f.decimals) if f.fieldtype in DECIMAL_TYPES else f.default
        if entry:
            out[f.fieldname] = entry
    return out


def form_rules(compiled: Any, config: Any) -> FormRules:
    """Ce que l'habillage de formulaire stocké (`config`) resserre à l'ÉCRITURE, contre la définition ACTUELLE (`builder.FormRules`).

    Tolérante comme toute lecture d'habillage : une retouche devenue invalide (champ disparu, devenu caché ou `fetch_from` dans le YAML) est
    ignorée, les autres s'appliquent. `/meta` montre exactement ces règles (`apply_form_override`) : le Desk et le serveur voient les mêmes.
    """
    tweaks = config.get("fields") if isinstance(config, dict) else None
    if not isinstance(tweaks, dict) or not tweaks:
        return NO_RULES
    fields = compiled.definition.field_map
    mandatory: set[str] = set()
    read_only: set[str] = set()
    defaults: dict[str, Any] = {}
    for name, spec in tweaks.items():
        f = fields.get(name)
        if f is None or not isinstance(spec, dict):
            continue
        kept, _ = _tightening(compiled, f, spec)
        if kept.get("mandatory") is True:
            mandatory.add(name)
        if kept.get("read_only") is True:
            read_only.add(name)
        if "default" in kept:
            defaults[name] = kept["default"]
    if not (mandatory or read_only or defaults):
        return NO_RULES
    return FormRules(frozenset(mandatory), frozenset(read_only), defaults)


def apply_form_override(meta: dict[str, Any], config: Any, rules: FormRules | None = None) -> None:
    """Applique un habillage de formulaire au méta rendu, en place. Silencieux si l'habillage ne concerne plus de champ connu.

    `rules` (`form_rules`) : ce que le serveur applique à l'écriture, montré tel quel (`required`, `read_only`, `default`) pour que le Desk
    demande ce que le serveur exigera.
    """
    if not isinstance(config, dict):
        return
    option_additions = config.get("options")
    if isinstance(option_additions, dict):
        for field in meta.get("fields", []):
            additions = option_additions.get(field.get("fieldname"))
            if field.get("fieldtype") == "Select" and isinstance(additions, list):
                existing = field.get("options") if isinstance(field.get("options"), list) else []
                field["options"] = list(dict.fromkeys([*existing, *(v for v in additions if isinstance(v, str) and v.strip())]))
    layout = config.get("layout")
    tweaks = config.get("fields")
    if isinstance(tweaks, dict):
        for field in meta.get("fields", []):
            spec = tweaks.get(field.get("fieldname"))
            if not isinstance(spec, dict):
                continue
            if isinstance(spec.get("label"), str):
                field["label"] = spec["label"]
            if isinstance(spec.get("description"), str):
                field["description"] = spec["description"]
            if spec.get("hidden") is True and not _hides_a_duty(field, rules):
                field["hidden"] = True
    if isinstance(layout, list) and layout:
        # La disposition de l'organisation, complétée de ce qu'elle ne place pas (les tables, les champs ajoutés au YAML depuis) : sinon ils
        # disparaîtraient de la fiche. Après les retouches : un champ que l'habillage masque n'est pas ajouté.
        meta["layout"] = complete_layout(layout, [f["fieldname"] for f in meta.get("fields", []) if not f.get("hidden")])
    for field in meta.get("fields", []) if rules is not None else ():
        name = field.get("fieldname")
        if name in rules.mandatory:
            field["required"] = True
        if name in rules.read_only:
            field["read_only"] = True
        if name in rules.defaults:
            field["default"] = rules.defaults[name]


def _hides_a_duty(field: Mapping[str, Any], rules: FormRules | None) -> bool:
    """Lecture tolérante de `_unhideable` sur le méta rendu (le YAML seul, avant les règles) : un masquage enregistré devenu invalide (le champ
    est devenu obligatoire, ou a perdu son défaut) ne cache plus le champ, sinon plus aucune création ne passerait dans le Desk."""
    duty = field.get("required") is True or "mandatory_depends_on" in field
    return duty and field.get("default") is None and field.get("fieldname") not in (rules.defaults if rules else {})


def changed_rules(compiled: Any, before: Any, after: Any) -> list[str]:
    """Les champs dont les règles d'ÉCRITURE effectives (`form_rules` : obligatoire, lecture seule, défaut) diffèrent entre l'habillage stocké
    (`before`) et celui qu'on enregistre (`after`, `{}` pour un retrait) : ce que l'enregistrement pose, change ou retire. Comparées telles que
    le serveur les applique : une retouche devenue sans effet (champ disparu) se retire sans rien changer."""
    a, b = form_rules(compiled, before), form_rules(compiled, after)
    names = set((a.mandatory ^ b.mandatory) | (a.read_only ^ b.read_only))
    for name in set(a.defaults) | set(b.defaults):
        x, y = a.defaults.get(name, _ABSENT), b.defaults.get(name, _ABSENT)
        if type(x) is not type(y) or x != y:  # `1` et `1.0`, `0` et `false` : des valeurs différentes pour le JSON stocké
            names.add(name)
    return sorted(names)

