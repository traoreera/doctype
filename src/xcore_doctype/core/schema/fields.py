"""Les constantes et les modèles de CHAMPS d'une définition (process/architecture.md)."""


from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.core.decimals import MAX_DECIMALS, MAX_DIGITS, canonical
from xcore_doctype.core import fieldtypes


FieldType = Literal[
    "Text", "LongText", "Number", "Decimal", "Currency", "Rating", "Date", "Datetime", "Boolean", "Select", "Link", "Color", "Image", "Attach", "Table",
    "Int", "Percent", "Time", "Duration", "Code", "JSON", "TextEditor", "Password", "DynamicLink",
]
# Image et Attach portent l'identifiant d'un fichier (files.py), pas le fichier.
FILE_TYPES = ("Image", "Attach")
# Des types dont la valeur ne se devine pas : ni défaut, ni pré-remplissage par l'adresse.
NO_DEFAULT_TYPES = ("JSON", "Password", "TextEditor", "DynamicLink")
# Deux types portent un nombre EXACT sous forme de chaîne canonique (decimals.py) : tout ce qui vaut pour l'un vaut pour l'autre.
DECIMAL_TYPES = ("Decimal", "Currency")

# Colonnes système : réservées, jamais acceptées comme nom de champ ni dans un payload client.
# Dans une condition d'un champ de LIGNE, `parent_<champ>` désigne le champ du document qui porte la table (`parent_purpose`).
PARENT_PREFIX = "parent_"

RESERVED_FIELDNAMES = frozenset(
    {"name", "doctype", "owner", "creation", "modified", "version", "tenant_id"}
    # Mots-clés du langage de conditions (expr.py) : un champ ainsi nommé serait introuvable dans `depends_on`.
    | {"and", "or", "not", "in", "true", "false", "null", "none"}
)

# Défaut d'un champ Date : la date du jour (fuseau de l'organisation), posée à la création si le champ est absent du payload.
TODAY = "today"

# Lignes d'un champ Table : bornées, car elles voyagent avec le document (stockage, réponse, hooks sandboxés à 64 Kio).
MAX_TABLE_ROWS = 500

_FIELDNAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_Fieldname = Annotated[str, StringConstraints(pattern=_FIELDNAME_RE.pattern)]

# `link_filters` (D29) : au plus ce nombre de champs filtrés, et le préfixe qui désigne un champ du document au lieu d'une valeur.
MAX_LINK_FILTERS = 10
# Un workflow (process/programme.md §3.2) reste lisible d'un coup d'œil : au-delà, c'est un moteur de processus, pas un document.
MAX_WORKFLOW_STATES = 20
MAX_WORKFLOW_TRANSITIONS = 50
# Onglets d'une fiche : un `tab` par section (le même pour les sections qui se suivent). Au-delà, une fiche n'est plus lisible.
MAX_TABS = 12
# « Créer depuis » (process/mapper.md) : le nombre de sources depuis lesquelles un type se préremplit. Au-delà, le menu « Créer > »
# de la source n'est plus un geste mais un annuaire.
MAX_MAPPINGS = 10
# Combien de documents déjà émis pour UNE source le moteur accepte de lire pour calculer le reste à faire. Au-delà, il refuse
# de prétendre le connaître plutôt que d'annoncer un reste faux (process/mapper.md §5).
MAX_MAPPING_SOURCES = 200
LINK_FILTER_REF = "$"
# Même forme que les grants d'auth (`plugin:ressource:action`, voir xauth `_GRANT_NAME_RE`). Les NOMS DE RÔLE sont des
# données d'auth, libres et propres à chaque tenant : un fichier de DocType ne peut pas les connaître. Un grant, si.
# Le grant spécial `@authenticated` : tout utilisateur IDENTIFIÉ, sans rien lui déclarer. Pour ce que chacun fait de soi-même (son profil) : aucun rôle n'est
# nécessaire, un membre sans le moindre grant peut donc modifier le sien. Il n'est jamais déclaré à auth (voir `grant_specs`). Jamais pour le contexte anonyme.
AUTHENTICATED = "@authenticated"
# Le rôle d'auth que porte le PROPRIÉTAIRE d'une organisation (xauth : `tenant_admin`, posé à la création du tenant). Les grants
# délégables lui sont demandés d'office (`GrantSpec.as_declaration`), sans quoi un propriétaire n'aurait aucun droit chez lui.
TENANT_OWNER_ROLE = "tenant_admin"
_Grant = Annotated[str, StringConstraints(pattern=r"^(@authenticated|[a-z0-9_]+:[a-z0-9_]+(:[a-z0-9_]+)*)$", max_length=140)]
# `module` est le NAMESPACE des grants déduits : nom du plugin propriétaire, forme imposée par auth (`[a-z0-9_]+`).
_Module = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$", max_length=63)]
# Recopié d'xauth (app/auth/src/services/rbac/grants.py, RESERVED_NAMESPACES) : auth REFUSE en silence la déclaration d'un
# grant dans ces namespaces, et le `rbac.declare` partirait vide. On échoue au chargement plutôt que de le découvrir en production.
RESERVED_GRANT_NAMESPACES = frozenset({"admin", "rbac", "auth", "tenants", "user", "license", "plugins"})
_PrincipalAttr = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")]

HOOK_EVENTS = (
    "validate", "before_save", "after_save", "on_submit", "on_cancel",
    "before_insert", "after_insert", "on_trash", "after_delete", "before_cancel", "on_update_after_submit",
    "after_submit", "after_cancel",
)
# Hooks d'un changement d'ÉTAT (soumission, annulation, modification d'un document soumis) : dans la transaction du document, avec le droit d'écrire
# d'autres documents (hooks.HookTransaction). Ils exigent un DocType `submittable` et ne peuvent pas être des `action:` sandboxées.
TRANSITION_HOOKS = ("on_submit", "on_cancel", "before_cancel", "on_update_after_submit")
# Hooks d'un changement d'état qui ont lieu APRÈS le commit (`after_save` du changement d'état) : le document est déjà durable, donc
# ils n'ont ni `tx` ni droit de refuser — leur erreur est journalisée. C'est là, et NULLE PART ailleurs, qu'un effet EXTÉRIEUR
# (envoyer un courriel, appeler une API, publier un webhook) se fait : dans la transaction, il ne pourrait plus être défait si une
# écriture suivante échouait. Ils exigent eux aussi un DocType `submittable`.
AFTER_TRANSITION_HOOKS = ("after_submit", "after_cancel")
# Seuls `validate` et `before_save` acceptent un hook `action:` (sandboxé, appelé AVANT la transaction) : tout autre événement a lieu DANS la transaction ou APRÈS le commit.
ACTION_HOOK_EVENTS = ("validate", "before_save")
# Les types dont une valeur peut être UNIQUE (`unique: true`) : des valeurs qui se comparent exactement, jamais un flottant ni un texte libre long.
UNIQUE_TYPES = ("Text", "Int", "Select", "Link", "Date", "Datetime", "Time", "Duration", "Decimal", "Currency")
# Les types d'un champ de NOMMAGE (`naming: {field: …}`) : le nom du document est sa valeur.
NAMING_FIELD_TYPES = ("Text", "Int", "Select", "Link")
# L'aide à la saisie d'un champ texte (`picker`) : ce que le Desk propose au lieu de faire taper un nom technique. Rien de plus : la
# valeur stockée reste le même texte, un picker n'autorise rien, et le serveur juge toujours par ses hooks.
Picker = Literal["doctype", "field", "member", "condition", "template", "channel", "report"]
# Ceux qui parlent d'un AUTRE type (ses champs, une condition sur eux, un message qui les cite) : ils disent où lire son nom.
PICKERS_OF_A_TYPE = ("field", "condition", "template")
# Une ligne n'a pas de voisin qui nomme un type : elle ne choisit qu'un type ou un membre.
ROW_PICKERS = ("doctype", "member")
# Les états d'un document soumettable (`docstatus`) : leur nom dans les définitions, leur libellé en français, leur valeur.
DOCSTATUS_NAMES = {"draft": 0, "submitted": 1, "cancelled": 2}
DOCSTATUS_LABELS = {0: "brouillon", 1: "soumis", 2: "annulé"}
# Rétention d'historique : le défaut de `max_versions` (25 entrées conservées par document) et le maximum accepté.
DEFAULT_MAX_VERSIONS = 25
# D16 : un nom de hook est une CLÉ du registre, jamais un chemin importé. Aucune importation dynamique.
TRUSTED_HOOK_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
ACTION_HOOK_RE = re.compile(r"^action:([A-Za-z0-9_-]+)\.([A-Za-z0-9_.-]+)$")

# `match` compare une valeur de document à un attribut du principal : des chaînes seulement
# (pas de coercion entre types, pas d'égalité `None == None`).
MATCHABLE_TYPES = ("Text", "Select", "Link")
_DocTypeName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9 _-]{0,62}$")]


class FieldGrant(BaseModel):
    """Ce qui ouvre un champ réservé : un grant, et de quoi le DÉCLARER à auth (comme `PermissionEntry`, sans `if_owner` ni `match` :
    le droit sur un champ ne dépend que de l'appelant, jamais du document — c'est ce qui lui évite un second interprète SQL)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grant: _Grant
    description: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None
    tenant_grantable: StrictBool | None = None

    @model_validator(mode="after")
    def _a_real_grant(self) -> "FieldGrant":
        if self.grant.split(":", 1)[0] == "role":
            raise ValueError(f"{self.grant!r}: les rôles ne sont pas pris en charge, citez un grant (auth compose les rôles en grants)")
        if self.grant == AUTHENTICATED:
            raise ValueError(f"`{AUTHENTICATED}` ne réserve rien : tout utilisateur identifié l'a (retirez `permissions` du champ)")
        return self


def _field_grant_from_str(value: Any) -> Any:
    return {"grant": value} if isinstance(value, str) else value


_FieldGrant = Annotated[FieldGrant, BeforeValidator(_field_grant_from_str)]


class FieldPermissions(BaseModel):
    """`permissions: {read: [...], write: [...]}` sur un CHAMP (traoreera/doctype#74, process/champs-reserves.md).

    `read` absent : qui lit le document lit le champ. `read: [g1, g2]` : il faut EN PLUS détenir l'un de ces grants ; sinon la valeur
    ne sort par aucune porte (fiche, liste, historique, corbeille, impression…) et ne sert ni à filtrer, ni à trier, ni à agréger.
    `write` absent : qui écrit le document et LIT le champ l'écrit. `write: [g]` : il faut en plus l'un de ces grants. Écrire exige
    toujours de lire. `[]` ne l'ouvre à personne : seuls le serveur (hooks de confiance, `tx`, contexte système) y touchent.
    Au moins une des deux clés : un bloc vide ne dirait rien.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    read: list[_FieldGrant] | None = None
    write: list[_FieldGrant] | None = None

    @model_validator(mode="after")
    def _check(self) -> "FieldPermissions":
        if self.read is None and self.write is None:
            raise ValueError("`permissions` d'un champ : donnez `read` et/ou `write` (une liste de grants ; `[]` = personne)")
        for action in ("read", "write"):
            names = [e.grant for e in getattr(self, action) or []]
            if len(set(names)) != len(names):
                raise ValueError(f"permissions.{action}: un grant est cité deux fois")
        return self

    def grants(self, action: str) -> frozenset[str] | None:
        """Les grants qui ouvrent `action` (`read` | `write`) sur ce champ, ou `None` : l'action n'est pas réservée."""
        entries = getattr(self, action)
        return None if entries is None else frozenset(e.grant for e in entries)


class FieldDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fieldname: _Fieldname
    label: str | None = None
    fieldtype: FieldType
    required: StrictBool = False
    default: Any = None
    options: list[str] | str | None = None
    # Decimal seulement, et obligatoire pour lui : le nombre de décimales est une décision métier (3 pour des kilos, 2 pour des euros),
    # pas une valeur par défaut qu'on découvrirait en production.
    decimals: Annotated[int, PydanticField(ge=0, le=MAX_DECIMALS, strict=True)] | None = None
    # Rating seulement : le nombre d'étoiles (5 par défaut). Text seulement : `format` (courriel, téléphone, URL, code-barres),
    # contrôlé à l'écriture. La liste est celle de `fieldtypes.TEXT_FORMATS` : un format accepté ici mais inconnu là ne serait
    # jamais vérifié, et l'inverse serait inutilisable depuis un YAML.
    stars: Annotated[int, PydanticField(ge=1, le=fieldtypes.MAX_STARS, strict=True)] | None = None
    format: Literal["email", "phone", "url", "ean13", "upc", "code39", "code128"] | None = None
    # Image et Attach seulement : la taille maximale d'un fichier, en Mo (10 par défaut, 50 au plus).
    max_mb: Annotated[int, PydanticField(ge=1, le=fieldtypes.MAX_FILE_MB, strict=True)] | None = None
    description: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None
    hidden: StrictBool = False  # jamais affiché (formulaire ni liste), mais stocké et validé
    # Table seulement : une « sélection multiple » (des étiquettes à saisir et à retirer) au lieu d'une grille. Le DocType des lignes n'a qu'UN champ, un Link.
    multiselect: StrictBool = False
    # Unicité (par organisation) : deux documents du même DocType ne portent jamais la même valeur ; garantie par la base (table `xdt_unique`, voir query.py), donc sans course.
    unique: StrictBool = False
    # Fixé une fois : une valeur posée ne change plus après l'enregistrement (le champ reste libre tant qu'il est vide).
    set_only_once: StrictBool = False
    # Jamais recopié par « Dupliquer » ni par un amendement (un numéro de série, une date de signature).
    no_copy: StrictBool = False
    # Modifiable même quand le document est soumis (un commentaire de suivi) ; exige un DocType `submittable`. Tout autre champ reste figé.
    allow_on_submit: StrictBool = False
    # `lien.champ` : la valeur est LUE du document que le Link `lien` désigne, à chaque enregistrement (jamais saisie : la valeur envoyée est écrasée). Le Desk la montre en lecture seule.
    fetch_from: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}$")] | None = None
    # Calcul déclaratif à vocabulaire FERMÉ (compute.py, programme.md §3.7) : `a * b`, `a + b - c`,
    # `sum(table.champ)`. Écrit par le SERVEUR à chaque écriture, comme `fetch_from` : la valeur envoyée est
    # écrasée. Les noms de champs sont vérifiés par DocTypeDef, les types et la précision au chargement.
    compute: str | None = None
    # Lecture seule : le document le MONTRE mais un client ne peut pas le changer (une mise à jour qui le modifie est refusée, `read_only`). Un hook de
    # confiance et la source d'un DocType virtuel l'écrivent, eux. Sans condition, contrairement à `read_only_depends_on`.
    read_only: StrictBool = False
    in_list_view: StrictBool = False
    # Conditions (process/doctype.md D22), voir expr.py. Compilées et vérifiées par DocTypeDef (noms de champs connus).
    # Une quantité s'affiche avec son unité : `unit_from: uom` (un champ texte du même document ou de la même ligne) ou
    # `unit_from: item.uom` (le champ `uom` du document que le champ Link `item` désigne). Affichage seulement : rien n'est stocké.
    unit_from: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}(\.[a-z][a-z0-9_]{0,62})?$")] | None = None
    # La devise d'un montant (Currency) vient d'un champ, comme l'unité d'une quantité (M3 de process/plan-erp.md) : `currency`
    # (un champ du même document ou de la même ligne, qui porte le CODE : Text, Select, ou Link vers des devises nommées par
    # leur code), `company.default_currency` (un saut par un Link), et dans une LIGNE `parent_currency` /
    # `parent_company.default_currency` (le document parent, comme les conditions de ligne). Affichage seulement ; `options`
    # (une devise fixe) et `currency_from` ensemble sont refusés.
    currency_from: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}(\.[a-z][a-z0-9_]{0,62})?$")] | None = None
    depends_on: str | None = None  # faux : le champ est masqué, et n'est plus obligatoire
    mandatory_depends_on: str | None = None  # vrai : le champ est obligatoire
    read_only_depends_on: str | None = None  # vrai (sur l'état AVANT modification) : le champ ne peut plus changer
    # Link et DynamicLink seulement : l'état exigé du document visé. `not_cancelled` = « pas annulé » (brouillon ou soumis).
    # Sans cela, un lien ne regarde que l'existence : la cible soumise par erreur reste citée (D23).
    target_status: Literal["draft", "submitted", "cancelled", "not_cancelled"] | list[Literal["draft", "submitted", "cancelled"]] | None = None
    # Link et DynamicLink seulement : `false` fait du lien une simple RÉFÉRENCE (« remplacé par », « voir aussi »), pas une dépendance.
    # Il reste vérifié à l'écriture, cliquable, cherchable, réécrit par un renommage, et il protège toujours sa cible d'une SUPPRESSION
    # (un lien ne pointe jamais dans le vide) ; mais un document soumis qui cite sa cible par lui n'en empêche plus l'ANNULATION
    # (traoreera/doctype#70 : un barème qui cite son successeur ne doit pas rendre ce successeur inannulable).
    blocks_cancel: bool = True
    # Link seulement (D29) : restreint les documents qu'on peut choisir, par des filtres sur la CIBLE — `{actif: true}` (une valeur
    # littérale) ou `{pays: "$pays"}` (la valeur d'un autre champ du même document, ou de la même ligne). Le Desk s'en sert pour
    # l'autocomplétion ET le serveur le vérifie à l'écriture (`link_filtered`) : c'est une contrainte, pas une aide d'interface.
    # Un DynamicLink en est exclu : sa cible change d'un document à l'autre, les champs filtrés ne seraient pas contrôlables au chargement.
    link_filters: dict[_Fieldname, Any] | None = None
    # Text (et LongText pour `template`) seulement : ce que le Desk aide à choisir. `doctype` un type de document, `field` un champ du type
    # que nomme `picker_from`, `member` un membre de l'organisation, `condition` une condition sur ses champs, `template` un message qui les
    # cite, `channel` un canal de notification d'un plugin, `report` un rapport d'un plugin. Une aide : la valeur reste un texte, jugé comme avant.
    picker: Picker | None = None
    # Le champ voisin (Text, `picker: doctype`) qui contient le nom du type : obligatoire pour `field`, `condition` et `template`.
    picker_from: _Fieldname | None = None
    # `picker: field` seulement : les types de champ proposés (tous sinon).
    picker_types: Annotated[list[FieldType], PydanticField(min_length=1)] | None = None
    # Droits PAR CHAMP (traoreera/doctype#74) : des grants en plus de ceux du document, pour lire (`read`) ou écrire (`write`) CE champ.
    # Appliqués par le serveur à chaque porte (`permissions.field_access`) ; sans ce bloc, le champ suit le document, comme avant.
    permissions: FieldPermissions | None = None

    @property
    def read_grants(self) -> frozenset[str] | None:
        """Les grants qu'il faut (l'un d'eux) pour LIRE ce champ, ou `None` : il se lit avec le document."""
        return None if self.permissions is None else self.permissions.grants("read")

    @property
    def write_grants(self) -> frozenset[str] | None:
        """Les grants qu'il faut (l'un d'eux) pour ÉCRIRE ce champ — en plus de pouvoir le lire —, ou `None`."""
        return None if self.permissions is None else self.permissions.grants("write")

    def covers(self, source: "FieldDef") -> bool:
        """Ce champ est-il AU MOINS aussi réservé en lecture que `source` ? Vrai quand tout lecteur de ce champ lit aussi `source` :
        c'est la condition pour qu'une valeur dérivée de `source` (un calcul, une copie, une condition) ne le révèle à personne de plus."""
        needed = source.read_grants
        return needed is None or (self.read_grants is not None and self.read_grants <= needed)

    @property
    def allowed_docstatus(self) -> frozenset[int] | None:
        """Les `docstatus` admis chez la cible d'un Link, ou `None` (tous, sans contrainte)."""
        if self.target_status is None:
            return None
        if self.target_status == "not_cancelled":
            return frozenset({0, 1})
        names = [self.target_status] if isinstance(self.target_status, str) else self.target_status
        return frozenset(DOCSTATUS_NAMES[n] for n in names)

    @model_validator(mode="before")
    @classmethod
    def _type_defaults(cls, data: Any) -> Any:
        """Ce que le type décide quand on ne dit rien : 2 décimales pour une devise, 5 étoiles pour une note."""
        if isinstance(data, dict):
            kind = data.get("fieldtype")
            if kind == "Currency" and data.get("decimals") is None:
                data = {**data, "decimals": fieldtypes.DEFAULT_CURRENCY_DECIMALS}
            if kind == "Rating" and data.get("stars") is None:
                data = {**data, "stars": fieldtypes.DEFAULT_STARS}
        return data

    @model_validator(mode="after")
    def _check(self) -> "FieldDef":
        """Ce qu'un champ exige de lui-même, sans regarder ses voisins (`field_rules.py` s'en charge).

        L'ORDRE compte : la première règle violée est le seul message que lit l'auteur du YAML. Une propriété que son type ne porte
        pas se dit ici, en une ligne ; une famille de règles (options, valeur écrite par le serveur, lien, montant) a sa fonction."""
        name, ftype = self.fieldname, self.fieldtype
        if name in RESERVED_FIELDNAMES:
            raise ValueError(f"fieldname réservé : {name!r}")
        _check_options(self)
        if self.format is not None and ftype != "Text":
            raise ValueError(f"{name}: `format` n'a de sens que pour un Text")
        _check_picker(self)
        if self.max_mb is not None and ftype not in FILE_TYPES:
            raise ValueError(f"{name}: `max_mb` n'a de sens que pour une Image ou un Attach")
        if ftype in FILE_TYPES and self.default is not None:
            raise ValueError(f"{name}: un fichier n'a pas de valeur par défaut")
        if self.unique and ftype not in UNIQUE_TYPES:
            raise ValueError(f"{name}: `unique` n'a pas de sens pour {ftype} (permis : {', '.join(UNIQUE_TYPES)})")
        if self.fetch_from is not None:
            _check_fetched(self)
        if self.compute is not None:
            _check_computed(self)
        if self.multiselect and ftype != "Table":
            raise ValueError(f"{name}: `multiselect` n'a de sens que pour un champ Table")
        if ftype in NO_DEFAULT_TYPES and self.default is not None:
            raise ValueError(f"{name}: un champ {ftype} n'a pas de valeur par défaut")
        if self.stars is not None and ftype != "Rating":
            raise ValueError(f"{name}: `stars` n'a de sens que pour un Rating")
        if not self.blocks_cancel and ftype not in ("Link", "DynamicLink"):
            raise ValueError(f"{name}: `blocks_cancel` n'a de sens que pour un Link ou un DynamicLink")
        if self.target_status is not None:
            _check_target_status(self)
        if self.link_filters is not None:
            _check_link_filters(self)
        _check_amount(self)
        if self.default is not None and not _default_matches(self):
            raise ValueError(f"{name}: `default` {self.default!r} incompatible avec {ftype}")
        return self


def _check_options(f: FieldDef) -> None:
    """`options` dit une chose différente selon le type (une liste, un DocType, un champ, une devise, un langage), ou rien du tout."""
    name, ftype, options = f.fieldname, f.fieldtype, f.options
    if ftype == "Select":
        if not isinstance(options, list) or not options:
            raise ValueError(f"{name}: Select exige une liste `options` non vide")
        if len(set(options)) != len(options) or any(not o for o in options):
            raise ValueError(f"{name}: `options` doit contenir des valeurs uniques non vides")
    elif ftype == "DynamicLink":
        if not isinstance(options, str) or not re.match(r"^[a-z][a-z0-9_]{0,62}$", options):
            raise ValueError(f"{name}: DynamicLink exige `options` = nom du champ (Text ou Select, du même document ou de la même ligne) qui dit DANS quel DocType chercher")
    elif ftype in ("Link", "Table"):
        if not isinstance(options, str) or not options:
            what = "du DocType cible" if ftype == "Link" else "du DocType des lignes (`istable: true`)"
            raise ValueError(f"{name}: {ftype} exige `options` = nom {what}")
        if ftype == "Table" and f.in_list_view:
            raise ValueError(f"{name}: un champ Table ne peut pas figurer dans la liste (`in_list_view`)")
    elif ftype == "Currency":
        if options is not None and (not isinstance(options, str) or not fieldtypes.CURRENCY_CODE_RE.fullmatch(options)):
            raise ValueError(f"{name}: `options` d'une Currency est un code ISO 4217 (EUR, USD…)")
    elif ftype == "Code":
        if options is not None and options not in fieldtypes.CODE_LANGUAGES:
            raise ValueError(f"{name}: `options` d'un Code est son langage ({', '.join(fieldtypes.CODE_LANGUAGES)})")
    elif options is not None:
        raise ValueError(f"{name}: `options` n'a pas de sens pour {ftype}")


def _check_picker(f: FieldDef) -> None:
    """La FORME d'une aide à la saisie. Que `picker_from` nomme un vrai champ se juge avec les voisins (`field_rules.py`)."""
    name, picker = f.fieldname, f.picker
    if picker is None:
        for prop in ("picker_from", "picker_types"):
            if getattr(f, prop) is not None:
                raise ValueError(f"{name}: `{prop}` n'a de sens qu'avec `picker`")
        return
    if f.fieldtype != "Text" and not (picker == "template" and f.fieldtype == "LongText"):
        allowed = "un Text ou un LongText" if picker == "template" else "un Text"
        raise ValueError(f"{name}: `picker: {picker}` n'a de sens que pour {allowed}")
    if f.format is not None and not (picker == "member" and f.format == "email"):
        raise ValueError(f"{name}: `picker: {picker}` et `format: {f.format}` ne vont pas ensemble (seul `member` garde `format: email`)")
    if picker in PICKERS_OF_A_TYPE and f.picker_from is None:
        raise ValueError(f"{name}: `picker: {picker}` exige `picker_from` = le champ voisin qui contient le nom du type de document")
    if picker not in PICKERS_OF_A_TYPE and f.picker_from is not None:
        raise ValueError(f"{name}: `picker_from` n'a de sens que pour {', '.join(PICKERS_OF_A_TYPE)}")
    if f.picker_types is not None:
        if picker != "field":
            raise ValueError(f"{name}: `picker_types` n'a de sens que pour `picker: field`")
        if len(set(f.picker_types)) != len(f.picker_types):
            raise ValueError(f"{name}: `picker_types` répète un type")


def _check_fetched(f: FieldDef) -> None:
    name = f.fieldname
    if f.default is not None:
        raise ValueError(f"{name}: un champ `fetch_from` prend la valeur du document lié, il n'a pas de `default`")
    if f.fetch_from.split(".")[0] == name:
        raise ValueError(f"{name}: `fetch_from` ne peut pas viser le champ lui-même")
    if f.required or f.mandatory_depends_on is not None:
        raise ValueError(f"{name}: un champ `fetch_from` est rempli par le serveur, il ne peut pas être obligatoire (le lien qui le fournit, lui, peut l'être)")


def _check_computed(f: FieldDef) -> None:
    """Les mêmes refus que `fetch_from`, et pour la même raison : le serveur écrit ce champ à chaque écriture, donc un défaut ne
    servirait jamais et une obligation porterait sur ce que l'utilisateur ne saisit pas. S'y ajoute le cumul avec `fetch_from` : deux
    sources pour une valeur, dont l'ordre déciderait du résultat."""
    from xcore_doctype.core.compute import parse_compute  # import tardif : `compute` lit DECIMAL_TYPES de ce module

    name = f.fieldname
    if f.fetch_from is not None:
        raise ValueError(f"{name}: `compute` et `fetch_from` remplissent tous deux le champ : choisissez-en un")
    if f.default is not None:
        raise ValueError(f"{name}: un champ `compute` est calculé par le serveur, il n'a pas de `default`")
    if f.required or f.mandatory_depends_on is not None:
        raise ValueError(f"{name}: un champ `compute` est calculé par le serveur, il ne peut pas être obligatoire")
    if f.unique:
        raise ValueError(f"{name}: `unique` sur un champ calculé n'aurait aucun sens (sa valeur suit celle des autres)")
    if f.set_only_once:
        raise ValueError(f"{name}: `set_only_once` sur un champ calculé l'empêcherait d'être recalculé")
    parse_compute(f.compute)  # la forme ; les noms et les types sont vérifiés plus haut dans la pile


def _check_target_status(f: FieldDef) -> None:
    name, status = f.fieldname, f.target_status
    if f.fieldtype not in ("Link", "DynamicLink"):
        raise ValueError(f"{name}: `target_status` n'a de sens que pour un Link ou un DynamicLink")
    if isinstance(status, list):
        if not status:
            raise ValueError(f"{name}: `target_status` exige au moins un état (draft, submitted, cancelled)")
        if len(set(status)) != len(status):
            raise ValueError(f"{name}: `target_status` répète un état")
        if "not_cancelled" in status:
            raise ValueError(f"{name}: `not_cancelled` se dit seul, à côté des états nommés (draft, submitted, cancelled)")


def _check_link_filters(f: FieldDef) -> None:
    """La FORME des filtres d'un Link. Que `$champ` existe se juge avec les voisins (`field_rules.py`), les champs de la cible au registre."""
    name = f.fieldname
    if f.fieldtype != "Link":
        raise ValueError(f"{name}: `link_filters` n'a de sens que pour un Link")
    if not f.link_filters:
        raise ValueError(f"{name}: `link_filters` vide ne restreint rien : retirez-le")
    if len(f.link_filters) > MAX_LINK_FILTERS:
        raise ValueError(f"{name}: `link_filters` est limité à {MAX_LINK_FILTERS} champs")
    for key, value in f.link_filters.items():
        if isinstance(value, str) and value.startswith(LINK_FILTER_REF):
            source = value[len(LINK_FILTER_REF):]
            if not _FIELDNAME_RE.match(source):
                raise ValueError(f"{name}: `link_filters.{key}` : {value!r} doit nommer un champ (`$nom_de_champ`)")
            if source == name:
                raise ValueError(f"{name}: `link_filters.{key}` ne peut pas lire le champ Link lui-même")
        elif value is None or not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"{name}: `link_filters.{key}` : une valeur simple, ou `$champ` pour lire un champ de ce document")


def _check_amount(f: FieldDef) -> None:
    """Un nombre et ce qui l'accompagne : ses décimales, l'unité d'une quantité, la devise d'un montant."""
    name, ftype = f.fieldname, f.fieldtype
    if ftype in DECIMAL_TYPES:
        if f.decimals is None:
            raise ValueError(f"{name}: Decimal exige `decimals` (0 à {MAX_DECIMALS}) : le nombre de chiffres après la virgule")
        if f.decimals > MAX_DIGITS:  # pragma: no cover - borné par MAX_DECIMALS
            raise ValueError(f"{name}: decimals trop grand")
    elif f.decimals is not None:
        raise ValueError(f"{name}: `decimals` n'a de sens que pour Decimal et Currency")
    if f.unit_from is not None and ftype not in ("Number", "Decimal", "Currency", "Int"):
        raise ValueError(f"{name}: `unit_from` n'a de sens que pour un Number ou un Decimal")
    if f.currency_from is not None:
        if ftype != "Currency":
            raise ValueError(f"{name}: `currency_from` n'a de sens que pour une Currency")
        if f.options is not None:
            raise ValueError(f"{name}: `options` (une devise fixe) et `currency_from` (la devise lue dans un champ) s'excluent")


def _default_matches(f: FieldDef) -> bool:
    v = f.default
    match f.fieldtype:
        case "Number":
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        case "Int" | "Percent" | "Time" | "Duration":
            check = {"Int": fieldtypes.integer, "Percent": fieldtypes.percent, "Time": fieldtypes.time_of_day, "Duration": fieldtypes.duration}[f.fieldtype]
            try:
                check(v)
            except (TypeError, ValueError):
                return False
            return True
        case "JSON" | "Password" | "TextEditor":
            return False  # (déjà refusé plus haut)
        case "Decimal" | "Currency":
            try:
                canonical(v, f.decimals or 0)
            except ValueError:
                return False
            return True
        case "Rating":
            try:
                fieldtypes.rating(v, f.stars or fieldtypes.DEFAULT_STARS)
            except ValueError:
                return False
            return True
        case "Color":
            return isinstance(v, str) and bool(fieldtypes.COLOR_RE.fullmatch(v))
        case "Datetime":
            if v == fieldtypes.NOW:
                return True  # l'instant de la création, posé par le service (document.py)
            try:
                fieldtypes.iso_datetime(v)
            except (TypeError, ValueError):
                return False
            return True
        case "Boolean":
            return isinstance(v, bool)
        case "Select":
            return v in (f.options or [])
        case "Table":
            return False  # les lignes se saisissent, elles n'ont pas de valeur par défaut
        case "Date":
            if v == TODAY:
                return True  # « aujourd'hui » : résolu à la création (document.py), dans le fuseau de l'organisation
            try:
                return date.fromisoformat(v).isoformat() == v  # forme canonique seulement, comme à l'écriture
            except (TypeError, ValueError):
                return False
        case "Image" | "Attach":
            return False  # (déjà refusé plus haut ; un fichier ne se pré-remplit pas)
        case "Text":
            if not isinstance(v, str):
                return False
            try:
                return bool(not f.format or fieldtypes.text_format(f.format, v))
            except ValueError:
                return False
        case _:  # LongText, Code, Link
            return isinstance(v, str)


class MatchRule(BaseModel):
    """`doc[field]` parmi les valeurs d'un périmètre de plugin (`provider`, #96), ou égal à `principal["user"][principal_attr]` (D6, gelé)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: _Fieldname
    principal_attr: _PrincipalAttr | None = None
    provider: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")] | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "MatchRule":
        if (self.principal_attr is None) == (self.provider is None):
            raise ValueError("match: il faut `provider` ou `principal_attr`, l'un des deux")
        return self


_ACTIONS = ("read", "write", "create", "delete", "submit", "cancel", "import", "export", "print", "email", "restore")
# `submit` et `cancel` n'existent que pour un DocType `submittable` (voir `DocTypeDef.rules_for`). Amender un document annulé
# est une CRÉATION (droit `create`) : une copie en brouillon, sans droit propre.
SUBMIT_ACTIONS = ("submit", "cancel")

# Une action sans règle explicite retombe sur la convention `<module>:<doctype>:<action>`. `create` partage le grant de
# `write` : chez xauth, `xsales:customer:write` signifie « Créer/modifier un client ».
CONVENTION = {
    "read": "read", "write": "write", "create": "write", "delete": "delete", "submit": "submit", "cancel": "cancel",
    "import": "import", "export": "export", "print": "print", "email": "email", "restore": "restore",
}
_CONVENTION_LABEL = {
    "read": "Consulter {label}",
    "write": "Créer/modifier {label}",
    "delete": "Supprimer {label}",
    "submit": "Soumettre {label}",
    "cancel": "Annuler {label}",
    "import": "Importer {label}",
    "export": "Exporter {label}",
    "print": "Imprimer {label}",
    "email": "Envoyer {label} par e-mail",
    "restore": "Restaurer {label} depuis la corbeille",
}


