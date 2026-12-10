"""Le vocabulaire des gabarits d'impression : constantes, valeurs (Money, Formats), blocs
pydantic, `parse_template`, refus au chargement et gabarit fabriqué.

Extrait de `printing.py` (découpe architecture.md §4) ; le rendu HTML est dans `render.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from decimal import Decimal
from typing import Annotated, Any, Literal, Mapping, Sequence
from pydantic import BaseModel, ConfigDict, Field as PydanticField, PrivateAttr, StringConstraints, TypeAdapter, ValidationError, model_validator
from xcore_doctype.features.printing import print_document, qrcodes
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.features.notifications.notification_rules import SPECIALS, template_problems
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, PARENT_PREFIX, DocTypeDef


# Un gabarit reste lisible d'un coup d'œil : au-delà, ce n'est plus une facture.
MAX_PRINT_BLOCKS = 100
MAX_PRINT_COLUMNS = 12
MAX_PRINT_FIELDS = 60  # champs d'un bloc `fields`
MAX_TEXT = 2000
MIN_BAND_MARGIN = 8  # mm : la marge où un en-tête ou un pied de page tient

# Ce qu'un bloc ne peut pas imprimer : un secret, un fichier, une table (elle a son bloc), une structure.
UNPRINTABLE = ("Password", "JSON", "TextEditor", *FILE_TYPES)
# Ce qu'une colonne de tableau peut sommer, et ce qu'un `group_by` peut regrouper.
NUMERIC = ("Number", "Int", "Percent", *DECIMAL_TYPES)
GROUPABLE = ("Text", "Select", "Link", "DynamicLink", "Date", "Boolean", "Int")

_Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
_Fieldname = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
_Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]

# Les variables que l'impression connaît. `notification_rules.SPECIALS` en contient d'autres (`event`, `actor`,
# `link`) qui n'ont aucun sens sur un document imprimé : on les REFUSE au chargement plutôt que de les laisser
# s'imprimer littéralement, ce que ferait la substitution pour un jeton qu'elle ne sait pas remplacer.
PRINT_SPECIALS = ("doctype", "name")
_OUT_OF_PLACE = tuple(s for s in SPECIALS if s not in PRINT_SPECIALS)
_TOKEN = re.compile(r"\{\{([^{}]*)\}\}")

# Les titres des documents que les LIENS du gabarit désignent : `(DocType cible, nom) -> titre`. Résolus par
# l'appelant (lui seul a les droits et la base) ; un lien absent de la table garde son identifiant.
Titles = Mapping[tuple[str, str], str] | None
# Les documents lus pour un `currency_from` à un saut (`company.default_currency`) : `(DocType, nom) -> données`.
Linked = Mapping[tuple[str, str], Mapping[str, Any]]


def _currency_source(field: Any, row: Mapping[str, Any] | None) -> tuple[str, bool] | None:
    """`(source, lue sur le parent)` pour un champ Currency à devise lue, ou None. Le préfixe `parent_` ne vaut que dans une ligne."""
    source = getattr(field, "currency_from", None)
    if not source or getattr(field, "fieldtype", None) != "Currency":
        return None
    if row is not None and source.startswith(PARENT_PREFIX):
        return source[len(PARENT_PREFIX):], True
    return source, False


@dataclass(frozen=True)
class Money:
    """La devise de chaque montant imprimé (M3) : `options` (fixe) ou `currency_from` résolu sur le document, la ligne ou
    un document lié (`linked`, lu par l'appelant avec SES droits ; illisible = pas de devise, jamais une erreur)."""

    definition: DocTypeDef
    data: Mapping[str, Any]
    children: Mapping[str, Any]
    linked: Linked

    def code(self, field: Any, row: Mapping[str, Any] | None = None, table: str | None = None) -> str | None:
        if getattr(field, "fieldtype", None) != "Currency":
            return None
        if isinstance(field.options, str) and field.options:
            return field.options
        found = _currency_source(field, row)
        if found is None:
            return None
        source, on_parent = found
        if row is None or on_parent:
            container, defn = self.data, self.definition
        else:
            container, defn = row, self.children.get(table or "")
        first, _, rest = source.partition(".")
        value = container.get(first)
        if not isinstance(value, str) or not value:
            return None
        if not rest:
            return value
        holder = defn.field_map.get(first) if defn is not None else None
        if holder is None or holder.fieldtype != "Link":
            return None
        code = self.linked.get((str(holder.options), value), {}).get(rest)
        return code if isinstance(code, str) and code else None


def currency_links(definition: DocTypeDef, data: Mapping[str, Any], children: Mapping[str, Any] | None = None) -> dict[str, set[str]]:
    """`{DocType: {noms}}` à lire pour les devises à un saut (`company.default_currency`). Pur : rien n'est lu."""
    wanted: dict[str, set[str]] = {}

    def note(source: str, container: Mapping[str, Any], defn: Any) -> None:
        first, _, rest = source.partition(".")
        holder = defn.field_map.get(first) if defn is not None else None
        value = container.get(first)
        if rest and holder is not None and holder.fieldtype == "Link" and isinstance(value, str) and value:
            wanted.setdefault(str(holder.options), set()).add(value)

    for f in definition.fields:
        if (found := _currency_source(f, None)) is not None:
            note(found[0], data, definition)
    for table, child in (children or {}).items():
        rows = data.get(table)
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, Mapping):
                continue
            for f in child.fields:
                if (found := _currency_source(f, row)) is not None:
                    source, on_parent = found
                    note(source, data if on_parent else row, definition if on_parent else child)
    return wanted


_PLAIN_NUMBER = re.compile(r"^(-?)(\d+)(?:\.(\d+))?$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
# Séparateur de milliers, virgule décimale. L'espace est INSÉCABLE (U+00A0) : un montant ne se coupe pas en fin de ligne. Pas l'espace
# fine (U+202F) de la typographie soignée : toutes les polices ne l'ont pas, et un carré vide dans un montant serait pire qu'une espace large.
_SEPARATORS = {"fr": ("\u00a0", ","), "en": (",", ".")}
_DATE_ORDERS = {"JJ/MM/AAAA": "{d}/{m}/{y}", "MM/JJ/AAAA": "{m}/{d}/{y}", "AAAA-MM-JJ": "{y}-{m}-{d}"}


@dataclass(frozen=True, slots=True)
class Formats:
    """Comment un nombre et une date se LISENT sur le papier (traoreera/doctype#62) : « 1 234,56 » et « 10/11/2026 », pas la forme
    stockée « 1234.56 » / « 2026-11-10 ». Rien n'est calculé ici : la valeur canonique reste celle des sommes, on ne fait que l'écrire
    autrement — chiffre pour chiffre, sans arrondi (un Decimal ne passe jamais par un flottant).

    `language` : `fr` ou `en` (toute autre langue se lit comme `fr`, la langue d'origine du moteur). `date_format` : le réglage
    « Format de date » de l'organisation, qui gagne sur la langue. `timezone` : celui de l'organisation, pour l'heure d'un Datetime
    (stocké en UTC) ; sans lui l'heure reste en UTC.
    """

    language: str = "fr"
    date_format: str | None = None
    timezone: tzinfo | None = None

    def number(self, text: str) -> str:
        m = _PLAIN_NUMBER.match(text)
        if not m:
            return text  # pas un nombre écrit comme le moteur les écrit : on n'invente rien
        sign, whole, frac = m.groups()
        thousands, comma = _SEPARATORS.get(self.language, _SEPARATORS["fr"])
        head = len(whole) % 3 or 3
        grouped = thousands.join([whole[:head], *(whole[i : i + 3] for i in range(head, len(whole), 3))])
        return sign + grouped + (comma + frac if frac else "")

    def date(self, iso: str) -> str:
        m = _ISO_DATE.match(iso)
        if not m:
            return iso
        order = _DATE_ORDERS.get(self.date_format or "", _DATE_ORDERS["JJ/MM/AAAA"])
        return order.format(y=m.group(1), m=m.group(2), d=m.group(3))

    def instant(self, iso: str) -> str:
        try:
            at = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return iso
        local = at.astimezone(self.timezone) if self.timezone is not None else at
        return f"{self.date(local.strftime('%Y-%m-%d'))} {local.strftime('%H:%M')}"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_BandText = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class PageBand(_Model):
    """Ce qui se répète en haut ou en bas de CHAQUE page (traoreera/doctype#63) : trois zones, à gauche, au centre, à droite.

    Du texte, avec la substitution des blocs de texte (`{{ name }}`, `{{ doctype }}`, `{{ doc.<champ> }}`) et deux compteurs que le
    moteur de rendu remplit page par page : `{page}` et `{pages}` — « Page {page} / {pages} ». Une seule ligne : c'est une marge.
    """

    left: _BandText | None = None
    center: _BandText | None = None
    right: _BandText | None = None

    @model_validator(mode="after")
    def _some(self) -> "PageBand":
        if self.left is None and self.center is None and self.right is None:
            raise ValueError("au moins une zone (left, center ou right)")
        for zone in ("left", "center", "right"):
            if "\n" in (getattr(self, zone) or "") or "\r" in (getattr(self, zone) or ""):
                raise ValueError(f"{zone}: une seule ligne (c'est une marge de page)")
        return self

    def zones(self) -> list[tuple[str, str]]:
        return [(z, getattr(self, z)) for z in ("left", "center", "right") if getattr(self, z) is not None]


class PageSetup(_Model):
    size: Literal["A3", "A4", "A5", "B4", "B5", "Letter", "Legal", "Ledger"] = "A4"
    orientation: Literal["portrait", "landscape"] = "portrait"
    # En millimètres. Jamais négatives : une marge négative sort de la page.
    top: Annotated[int, PydanticField(ge=0, le=100)] = 20
    bottom: Annotated[int, PydanticField(ge=0, le=100)] = 20
    left: Annotated[int, PydanticField(ge=0, le=100)] = 15
    right: Annotated[int, PydanticField(ge=0, le=100)] = 15
    # En-tête et pied de page, imprimés DANS les marges haute et basse de chaque page (`PageBand`).
    header: PageBand | None = None
    footer: PageBand | None = None

    @model_validator(mode="after")
    def _room(self) -> "PageSetup":
        # Une bande s'écrit dans la marge : sans marge, elle sortirait de la feuille ou recouvrirait le contenu.
        for band, margin, name in ((self.header, self.top, "top"), (self.footer, self.bottom, "bottom")):
            if band is not None and margin < MIN_BAND_MARGIN:
                raise ValueError(f"{'header' if name == 'top' else 'footer'}: exige une marge `{name}` d'au moins {MIN_BAND_MARGIN} mm (elle s'imprime dedans)")
        return self

    def bands(self) -> list[tuple[str, PageBand]]:
        return [(edge, band) for edge, band in (("top", self.header), ("bottom", self.footer)) if band is not None]


class TitleBlock(_Model):
    type: Literal["title"]
    text: _Text


class FieldsBlock(_Model):
    """Des champs en colonnes. Un TABLEAU sans bordure, pas une grille CSS."""

    type: Literal["fields"]
    columns: Annotated[int, PydanticField(ge=1, le=4)] = 2
    fields: Annotated[list[_Fieldname], PydanticField(min_length=1, max_length=MAX_PRINT_FIELDS)]
    label: str | None = None


class TableColumn(_Model):
    field: _Fieldname
    label: str | None = None
    align: Literal["left", "right", "center"] | None = None
    # Largeur en POURCENT de la table : leur somme ne dépasse pas 100 (vérifié au chargement).
    width: Annotated[int, PydanticField(ge=1, le=100)] | None = None
    # La forme STOCKÉE (« 1234.56 », « 2026-11-10 ») au lieu de celle de la langue : un code, une référence, une colonne qu'on ressaisit.
    raw: bool = False


class TableBlock(_Model):
    type: Literal["table"]
    field: _Fieldname  # le champ Table du document
    columns: Annotated[list[TableColumn], PydanticField(min_length=1, max_length=MAX_PRINT_COLUMNS)]
    style: print_document.TableStyle = "bordered"  # la galerie partagée avec les tableaux de mise en page
    density: Literal["compact", "normal"] = "normal"
    # L'en-tête se répète à chaque page : c'est du CSS paginé (`table-header-group`), vérifié contre le moteur.
    repeat_header: bool = True
    group_by: _Fieldname | None = None
    subtotal: list[_Fieldname] = PydanticField(default_factory=list)
    # Un champ Boolean des lignes : celles où il est vrai s'impriment en évidence (gras, filet au-dessus). Pour une ligne de TOTAL qui
    # vient des données (le bilan, une balance par classe) et qu'il fallait jusque-là écrire en MAJUSCULES pour la distinguer.
    emphasis: _Fieldname | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "TableBlock":
        widths = [c.width for c in self.columns if c.width is not None]
        if sum(widths) > 100:
            raise ValueError("columns: la somme des largeurs dépasse 100 %")
        if self.subtotal and self.group_by is None:
            raise ValueError("subtotal: exige `group_by` (un sous-total se calcule par groupe)")
        named = {c.field for c in self.columns}
        if missing := [f for f in self.subtotal if f not in named]:
            raise ValueError(f"subtotal: {', '.join(missing)} ne figure pas dans `columns`")
        return self


class TotalsBlock(_Model):
    """Les montants, alignés à droite. Le dernier est mis en évidence."""

    type: Literal["totals"]
    fields: Annotated[list[_Fieldname], PydanticField(min_length=1, max_length=MAX_PRINT_FIELDS)]
    label: str | None = None


class TextBlock(_Model):
    type: Literal["text"]
    text: _Text


class SpacerBlock(_Model):
    type: Literal["spacer"]
    size: Annotated[int, PydanticField(ge=1, le=100)] = 5  # millimètres


class PageBreakBlock(_Model):
    type: Literal["page_break"]


class QrBlock(_Model):
    """Le QR code de la valeur d'un champ texte (`qrcodes.py`) : celui d'une facture certifiée, un lien de paiement, une référence.

    Le contenu est la valeur du champ, telle quelle — jamais un texte composé dans le gabarit : un QR se LIT par une machine, et un
    gabarit qui lui ajouterait un mot le rendrait faux. Un champ vide n'imprime rien (une facture pas encore certifiée)."""

    type: Literal["qr"]
    field: _Fieldname
    size: Annotated[int, PydanticField(ge=15, le=80)] = 30  # millimètres de côté, zone calme comprise
    align: Literal["left", "center", "right"] = "left"
    label: Annotated[str, StringConstraints(max_length=140)] | None = None  # une légende sous le QR


PrintBlock = TitleBlock | FieldsBlock | TableBlock | TotalsBlock | TextBlock | SpacerBlock | PageBreakBlock | QrBlock
# Les champs dont la valeur peut devenir un QR : du texte.
QR_TYPES = ("Text", "LongText")
# Ce qu'un document libre peut INCORPORER : ce qui exige un calcul ou une répétition (le tableau des lignes et ses
# sous-totaux, les totaux, une grille de champs). Le texte, lui, s'écrit directement dans le document.
EMBEDDED_BLOCK: TypeAdapter[Any] = TypeAdapter(
    Annotated[FieldsBlock | TableBlock | TotalsBlock | QrBlock, PydanticField(discriminator="type")]
)


class LetterheadRef(_Model):
    """Le FOND PDF propre à ce gabarit (process/impression.md §5, §14), qui passe avant celui de l'organisation.

    Le papier à en-tête est UN PDF, et rien d'autre : l'en-tête, le pied de page et les mentions sont dedans. Le
    DocType `Letter Head` (un logo et un texte de pied) a été retiré le 4 nov. — deux façons de faire la même chose.
    """

    # L'identifiant d'un fichier `xdt_file` du tenant. JAMAIS une URL ni un chemin (process/impression.md §6).
    pdf: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None
    pages: Literal["first", "all"] = "all"
    # Les zones (mm) que le fond occupe : le contenu s'y interdit, en s'ajoutant aux marges de la page.
    offset_top: Annotated[int, PydanticField(ge=0, le=150)] = 0
    offset_bottom: Annotated[int, PydanticField(ge=0, le=150)] = 0

    @model_validator(mode="before")
    @classmethod
    def _forget_the_named_letterhead(cls, raw: Any) -> Any:
        """Un gabarit enregistré avant le 4 nov. peut citer un `Letter Head` par son nom : ce papier n'existe plus,
        et le gabarit doit rester lisible (sinon il serait IGNORÉ et l'organisation perdrait sa mise en page)."""
        if isinstance(raw, Mapping) and "name" in raw:
            raw = {k: v for k, v in raw.items() if k != "name"}
        return raw


class PrintTemplate(_Model):
    schema_version: Literal[1]
    doctype: str
    name: _Name = "standard"  # plusieurs gabarits par type : « standard », « duplicata »…
    label: str | None = None
    page: PageSetup = PydanticField(default_factory=PageSetup)
    letterhead: LetterheadRef | None = None
    # Une PILE de blocs (le format d'origine, celui des gabarits livrés)…
    blocks: Annotated[list[Annotated[PrintBlock, PydanticField(discriminator="type")]],
                      PydanticField(min_length=1, max_length=MAX_PRINT_BLOCKS)] | None = None
    # …ou un DOCUMENT LIBRE écrit comme dans un traitement de texte (`print_document`, §12). L'un OU l'autre.
    content: Annotated[str, StringConstraints(min_length=1, max_length=print_document.MAX_CONTENT)] | None = None
    # Vrai : nombres et dates sous leur forme STOCKÉE (« 1234.56 », « 2026-11-10 ») — un export, un document relu par une machine.
    # Par défaut ils suivent la langue et le format de date de l'organisation (`Formats`).
    raw_values: bool = False
    _document: print_document.Parsed | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _one_form(self) -> "PrintTemplate":
        if (self.blocks is None) == (self.content is None):
            raise ValueError("un gabarit a des `blocks` OU un `content` (document libre), exactement l'un des deux")
        if self.content is not None:
            parsed = print_document.parse(self.content, EMBEDDED_BLOCK)
            if parsed.problems:
                raise ValueError("document : " + " ; ".join(parsed.problems[:8]))
            self._document = parsed
        return self

    @property
    def document(self) -> print_document.Parsed | None:
        """Le document libre analysé (une fois, à la validation), ou `None` pour une pile de blocs."""
        return self._document

    def all_blocks(self) -> list[PrintBlock]:
        """Les blocs que ce gabarit imprime : sa pile, ou ceux que son document incorpore."""
        if self.blocks is not None:
            return list(self.blocks)
        return print_document.embedded_blocks(self._document.root) if self._document else []


def parse_template(raw: object, *, source: str = "<gabarit>") -> PrintTemplate:
    """Valide un gabarit brut (YAML/JSON) ou lève `InvalidDefinition`, comme `schema.parse_definition`."""
    if not isinstance(raw, Mapping):
        raise InvalidDefinition(f"{source}: un gabarit d'impression doit être un objet")
    try:
        return PrintTemplate.model_validate(dict(raw))
    except ValidationError as e:
        lines = [f"  - {'.'.join(str(p) for p in err['loc']) or '(racine)'}: {err['msg']}" for err in e.errors()]
        raise InvalidDefinition(f"{source}: gabarit d'impression invalide\n" + "\n".join(lines)) from e


# ── Refus au CHARGEMENT ───────────────────────────────────────────────────────


def template_fields_problems(template: PrintTemplate, definition: DocTypeDef, child_of: Any) -> list[str]:
    """Tout ce qui rendrait une impression impossible, dit AU CHARGEMENT (process/impression.md §8).

    `child_of(table_fieldname)` rend la définition du DocType de lignes, ou `None`. Rien n'est vérifié à la
    première impression : un gabarit qui cite un champ absent est une faute de définition.
    """
    problems: list[str] = []
    fields = definition.field_map
    specials = {s: "" for s in SPECIALS}

    def check_field(where: str, name: str, *, allow: Sequence[str] | None = None) -> None:
        f = fields.get(name)
        if f is None:
            problems.append(f"{where}: {name!r} n'est pas un champ de {definition.name}")
        elif f.fieldtype in UNPRINTABLE:
            problems.append(f"{where}: un champ {f.fieldtype} ne s'imprime pas ({name!r})")
        elif f.fieldtype == "Table":
            problems.append(f"{where}: {name!r} est une table, elle a son propre bloc")
        elif allow is not None and f.fieldtype not in allow:
            problems.append(f"{where}: {name!r} est un {f.fieldtype}, attendu : {', '.join(allow)}")

    for edge, band in template.page.bands():
        for zone, text in band.zones():
            at = f"page.{'header' if edge == 'top' else 'footer'}.{zone}"
            problems += [f"{at}: {p}" for p in template_problems(text, fields)]
            for m in _TOKEN.finditer(text):
                if m.group(1).strip() in _OUT_OF_PLACE:
                    problems.append(f"{at}: {{{{ {m.group(1).strip()} }}}} n'existe pas sur un document imprimé "
                                    f"(disponibles : {', '.join(PRINT_SPECIALS)} ou doc.<champ>)")
    if template.document is not None:
        for name in print_document.values_cited(template.document.root):
            check_field("content", name)
    where = "blocks" if template.blocks is not None else "content (bloc incorporé)"
    for i, block in enumerate(template.all_blocks()):
        at = f"{where}.{i} ({block.type})"
        if isinstance(block, (TitleBlock, TextBlock)):
            problems += [f"{at}: {p}" for p in template_problems(block.text, fields)]
            for m in _TOKEN.finditer(block.text):
                if m.group(1).strip() in _OUT_OF_PLACE:
                    problems.append(f"{at}: {{{{ {m.group(1).strip()} }}}} n'existe pas sur un document imprimé "
                                    f"(disponibles : {', '.join(PRINT_SPECIALS)} ou doc.<champ>)")
        elif isinstance(block, FieldsBlock):
            for name in block.fields:
                check_field(at, name)
        elif isinstance(block, TotalsBlock):
            for name in block.fields:
                check_field(at, name, allow=NUMERIC)
        elif isinstance(block, TableBlock):
            problems += _table_problems(at, block, definition, child_of)
        elif isinstance(block, QrBlock):
            check_field(at, block.field, allow=QR_TYPES)
    return problems


def _table_problems(at: str, block: TableBlock, definition: DocTypeDef, child_of: Any) -> list[str]:
    problems: list[str] = []
    parent_field = definition.field_map.get(block.field)
    if parent_field is None or parent_field.fieldtype != "Table":
        problems.append(f"{at}: {block.field!r} n'est pas un champ Table de {definition.name}")
        return problems
    child = child_of(block.field)
    if child is None:
        return problems  # le DocType de lignes manquant est déjà signalé par la compilation
    rows = child.field_map
    for col in block.columns:
        f = rows.get(col.field)
        if f is None:
            problems.append(f"{at}: la colonne {col.field!r} n'est pas un champ de {child.name}")
        elif f.fieldtype in UNPRINTABLE or f.fieldtype == "Table":
            problems.append(f"{at}: une colonne {f.fieldtype} ne s'imprime pas ({col.field!r})")
    if block.group_by is not None:
        g = rows.get(block.group_by)
        if g is None:
            problems.append(f"{at}: group_by: {block.group_by!r} n'est pas un champ de {child.name}")
        elif g.fieldtype not in GROUPABLE:
            problems.append(f"{at}: group_by: un champ {g.fieldtype} ne regroupe pas ({block.group_by!r})")
    for name in block.subtotal:
        f = rows.get(name)
        if f is not None and f.fieldtype not in NUMERIC:
            problems.append(f"{at}: subtotal: {name!r} est un {f.fieldtype}, pas un nombre")
    if block.emphasis is not None:
        e = rows.get(block.emphasis)
        if e is None:
            problems.append(f"{at}: emphasis: {block.emphasis!r} n'est pas un champ de {child.name}")
        elif e.fieldtype != "Boolean":
            problems.append(f"{at}: emphasis: {block.emphasis!r} est un {e.fieldtype}, il faut un Boolean (la ligne est en évidence quand il est vrai)")
    return problems



# ── Le gabarit FABRIQUÉ ───────────────────────────────────────────────────────


def generated_template(definition: DocTypeDef, children: Mapping[str, Any] | None = None) -> PrintTemplate:
    """Le gabarit d'un DocType qui n'en déclare aucun : aucun document n'est jamais inimprimable.

    Il suit le `layout` quand il y en a un (c'est l'ordre que l'utilisateur connaît), sinon l'ordre des champs,
    et il CHOISIT par type — jamais par une propriété nouvelle du schéma (process/impression.md §4) : il saute
    les secrets, les fichiers, les structures et les champs cachés. Les tables deviennent des blocs `table`,
    les numériques de la fin un bloc `totals`.
    """
    placed: list[str] = []
    for section in definition.layout or []:
        for column in section.columns:
            placed.extend(column)
    order = placed or [f.fieldname for f in definition.fields]
    seen: set[str] = set()
    simple: list[str] = []
    tables: list[str] = []
    for name in order:
        field = definition.field_map.get(name)
        if field is None or name in seen:
            continue
        seen.add(name)
        if field.hidden or field.fieldtype in UNPRINTABLE:
            continue
        (tables if field.fieldtype == "Table" else simple).append(name)
    # Les montants de la fin font les totaux : c'est la forme d'une facture, et ils sont alignés à droite.
    totals = [n for n in simple if definition.field_map[n].fieldtype in DECIMAL_TYPES]
    head = [n for n in simple if n not in totals]

    blocks: list[dict[str, Any]] = [{"type": "title", "text": f"{definition.label or definition.name} {{{{ name }}}}"}]
    if head:
        blocks.append({"type": "fields", "columns": 2, "fields": head[:MAX_PRINT_FIELDS]})
    for table in tables:
        child = (children or {}).get(table)
        columns = [
            {"field": c.fieldname, **({"align": "right"} if c.fieldtype in NUMERIC else {})}
            for c in (child.fields if child is not None else [])
            if not c.hidden and c.fieldtype not in UNPRINTABLE and c.fieldtype != "Table"
        ][:MAX_PRINT_COLUMNS]
        if columns:
            blocks.append({"type": "table", "field": table, "columns": columns,
                           "label": definition.field_map[table].label or table})
    if totals:
        blocks.append({"type": "totals", "fields": totals[:MAX_PRINT_FIELDS]})
    return parse_template({"schema_version": 1, "doctype": definition.name, "name": "standard",
                           "label": definition.label or definition.name, "blocks": blocks},
                          source=f"gabarit fabriqué de {definition.name}")
