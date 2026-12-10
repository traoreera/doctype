"""Impression : le vocabulaire des gabarits et le rendu HTML (process/impression.md).

Ce module est PUR : il reçoit un DocType compilé, les données d'un document et un gabarit, il rend une chaîne
HTML. Il ne touche ni la base, ni les droits, ni le moteur PDF. C'est le découpage de `mapping.py` contre
`document.py`, et il se justifie pareil — l'HTML se teste sur des dictionnaires, à la ligne près, sans binaire.

Trois règles gouvernent tout :

- **Aucun code.** Sept types de blocs, fermés. La substitution est celle des règles de notification
  (`notification_rules.render`) : `{{ doc.<champ> }}`, motif linéaire, valeur bornée, **échappée**. On n'ouvre
  pas Jinja — c'est la décision prise pour les notifications, pour `compute:` (programme §3.7) et pour les
  extensions du Desk.
- **Pas de CSS grid**, parce que le moteur de rendu ne le sait pas (PlutoPrint, mesuré) : le gabarit est une
  PILE de blocs et la mise en page passe par le flux et les tableaux. La contrainte est tenue par construction,
  pas par surveillance.
- **Les sous-totaux sont exacts.** Une somme de colonne se fait en `decimal.Decimal` et sort à l'échelle du
  champ : on ne fait pas entrer un flottant dans un montant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Annotated, Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field as PydanticField, PrivateAttr, StringConstraints, TypeAdapter, ValidationError, model_validator

from xcore_doctype import print_document, qrcodes
from xcore_doctype.decimals import canonical, to_decimal
from xcore_doctype.errors import InvalidDefinition
from xcore_doctype.notification_rules import SPECIALS, render as render_text, template_problems
from xcore_doctype.schema import DECIMAL_TYPES, FILE_TYPES, PARENT_PREFIX, DocTypeDef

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
_PAGE_COUNTER = re.compile(r"\{(page|pages)\}")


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


# ── Rendu ─────────────────────────────────────────────────────────────────────


def _label(field: Any, fallback: str) -> str:
    return escape(getattr(field, "label", None) or fallback)


def _number(value: float) -> str:
    """Un FLOTTANT sur du papier, sans ses artefacts binaires. `3.0 × 19.9` vaut `59.699999999999996` en
    machine, et ce nombre-là n'a rien à faire sur une facture.

    Ce n'est pas la réponse au problème de l'argent — la réponse est `Decimal`, exact et à l'échelle déclarée,
    et le moteur refuse déjà un flottant pour un montant. Mais un `Number` existe (une quantité, un poids), et
    quand il s'imprime il ne doit pas montrer le bruit de sa représentation. Jamais d'exposant non plus : une
    pièce comptable n'affiche pas `1,23e+06`.
    """
    if value != value or value in (float("inf"), float("-inf")):  # le moteur ne stocke ni NaN ni Infinity
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _cell(value: Any, field: Any, titles: Mapping[tuple[str, str], str] | None = None, code: str | None = None, fmt: Formats | None = None) -> str:
    """La valeur d'un champ, en texte ÉCHAPPÉ. Un Decimal garde sa chaîne canonique : il ne passe pas par un float.

    Un LIEN montre le TITRE de ce qu'il désigne, jamais son identifiant : sur une facture, « Société Durand »
    et non « c99464b32801 ». C'est la convention du reste du moteur (`document.py` le dit en ces termes pour un
    refus de suppression) et sans elle un document imprimé est illisible — c'est ce que le premier PDF de bout
    en bout a montré. L'appelant résout les titres (lui seul a les droits et la base) ; ici on ne fait que les
    employer, et un titre absent laisse l'identifiant, qui vaut mieux qu'un vide.

    `fmt` : nombres et dates écrits pour un LECTEUR (`Formats`), d'après le TYPE du champ — jamais d'après l'allure de la valeur : un
    Text « 2026 » ou un code postal reste ce qu'il est. Sans `fmt`, la forme stockée.
    """
    if value is None or isinstance(value, (list, dict)):
        return ""
    kind = getattr(field, "fieldtype", None)
    if code and isinstance(value, str) and value:
        return f"{escape(fmt.number(value) if fmt else value)} {escape(code)}"  # un montant et sa devise : « 1 200,00 EUR »
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, float):
        return escape(fmt.number(_number(value)) if fmt else _number(value))
    if fmt is not None:
        if isinstance(value, int) and kind in NUMERIC:
            return escape(fmt.number(str(value)))
        if isinstance(value, str) and kind in DECIMAL_TYPES:
            return escape(fmt.number(value))
        if isinstance(value, str) and kind == "Date":
            return escape(fmt.date(value))
        if isinstance(value, str) and kind == "Datetime":
            return escape(fmt.instant(value))
    if titles and field is not None and isinstance(value, str) and field.fieldtype in ("Link", "DynamicLink"):
        found = titles.get((str(field.options), value))
        if found:
            return escape(found)
    return escape(str(value))


def _sum(rows: Sequence[Mapping[str, Any]], name: str, field: Any, fmt: Formats | None = None) -> str:
    """La somme d'une colonne, EXACTE (`Decimal`), rendue à l'échelle du champ — puis écrite comme les cellules (`fmt`)."""
    shown = fmt.number if fmt else (lambda text: text)
    total = Decimal(0)
    for row in rows:
        raw = row.get(name)
        if raw is None:
            continue
        try:
            total += to_decimal(raw)
        except (ArithmeticError, InvalidOperation, ValueError, TypeError):
            continue  # une valeur illisible dans une ligne déjà écrite ne casse pas l'impression
    if field is not None and field.fieldtype in DECIMAL_TYPES:
        return escape(shown(canonical(total, int(field.decimals or 0))))
    if field is not None and field.fieldtype == "Int":
        return escape(shown(str(int(total))))
    return escape(shown(_number(float(total))))  # le même rendu qu'une cellule : un seul formatage de flottant


def render_html(
    template: PrintTemplate,
    definition: DocTypeDef,
    data: Mapping[str, Any],
    *,
    name: str,
    children: Mapping[str, Any] | None = None,
    css_extra: str = "",
    titles: Titles = None,
    images: Mapping[str, str] | None = None,
    linked: Linked | None = None,
    formats: Formats | None = None,
) -> str:
    """Le document, en HTML prêt pour le moteur PDF. Pur : rien n'est lu ni écrit.

    `formats` : comment écrire nombres et dates (langue, format de date et fuseau de l'organisation, que l'appelant connaît) ; sans
    lui, ou si le gabarit dit `raw_values`, la forme stockée.

    `images` : pour un document libre, l'URL `data:` de chaque image citée, résolue par l'appelant (une image
    absente de la table ne s'imprime pas).

    `children` : par champ Table, la définition du DocType de ses lignes (pour les libellés et les échelles).
    `css_extra` : ce qui passe APRÈS la feuille de style, donc ce qui gagne (les marges
    réservées par un fond PDF, `reserved_margins_css`). Écrit tel quel, à un refus près (`_checked_css`).
    """
    fields = definition.field_map
    values = {"doctype": definition.label or definition.name, "name": name}
    money = Money(definition, data, children or {}, linked or {})
    fmt = None if template.raw_values else formats
    body: list[str] = []
    if template.document is not None:
        # Le document libre est ENVELOPPÉ : une image « devant le texte » se place depuis le coin de la zone
        # imprimable de la première page, comme dans l'éditeur.
        def value(token: str) -> str:
            if token in ("name", "doctype"):
                return escape(values[token])
            field_name = token[4:]
            return _cell(data.get(field_name), fields.get(field_name), titles, money.code(fields.get(field_name)), fmt)

        inner = print_document.render(
            template.document.root,
            value=value,
            block=lambda b: _render_block(b, definition, data, fields, children or {}, values, titles, money, fmt),
            image=lambda fid: (images or {}).get(fid),
        )
        body.append(f'<div class="doc">{inner}</div>')
    else:
        for block in template.blocks or []:
            body.append(_render_block(block, definition, data, fields, children or {}, values, titles, money, fmt))
    return (
        "<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>"
        + escape(f"{definition.label or definition.name} {name}")
        + "</title><style>"
        + _stylesheet(template.page)
        + page_bands_css(template.page, values, _readable(data, fields, fmt))
        + (print_document.STYLESHEET if template.document is not None else "")
        + _checked_css(css_extra)
        + "</style></head><body>"
        + "".join(body)
        + "</body></html>"
    )


def linked_values(
    template: PrintTemplate, definition: DocTypeDef, data: Mapping[str, Any], children: Mapping[str, Any] | None = None
) -> dict[str, set[str]]:
    """`{DocType cible: {noms cités}}` pour les LIENS que ce gabarit va imprimer. Pur : rien n'est lu.

    L'appelant s'en sert pour résoudre les titres en une lecture par type visé, et SEULEMENT ce que le gabarit
    montre : un document a cent champs, une facture en imprime dix. Un DynamicLink dit sa cible dans un champ
    voisin, lu ici sur la donnée.
    """
    wanted: dict[str, set[str]] = {}

    def note(field: Any, container: Mapping[str, Any]) -> None:
        if field is None or field.fieldtype not in ("Link", "DynamicLink"):
            return
        value = container.get(field.fieldname)
        if not isinstance(value, str) or not value:
            return
        target = str(field.options) if field.fieldtype == "Link" else container.get(str(field.options))
        if isinstance(target, str) and target:
            wanted.setdefault(target, set()).add(value)

    fields = definition.field_map
    if template.document is not None:
        for name in print_document.values_cited(template.document.root):
            note(fields.get(name), data)
    for block in template.all_blocks():
        if isinstance(block, (FieldsBlock, TotalsBlock)):
            for name in block.fields:
                note(fields.get(name), data)
        elif isinstance(block, TableBlock):
            child = (children or {}).get(block.field)
            rows = data.get(block.field)
            if child is None or not isinstance(rows, list):
                continue
            columns = [c.field for c in block.columns] + ([block.group_by] if block.group_by else [])
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                for name in columns:
                    note(child.field_map.get(name), row)
    return wanted


def content_files(template: PrintTemplate) -> list[str]:
    """Les fichiers (images) qu'un document libre cite : le service les résout en URL `data:`."""
    return list(template.document.files) if template.document is not None else []


def reserved_margins_css(page: PageSetup, *, top: int = 0, bottom: int = 0) -> str:
    """La règle `@page` qui RÉSERVE les zones qu'un fond PDF occupe : le contenu s'y interdit (process/impression.md §5).

    Elle s'ajoute aux marges du gabarit et passe après la feuille de style, donc elle gagne (cascade CSS). Vide
    quand il n'y a rien à réserver, pour que le HTML d'un aperçu ordinaire ne change pas d'un caractère.
    """
    if not top and not bottom:
        return ""
    return f"@page{{margin-top:{page.top + top}mm;margin-bottom:{page.bottom + bottom}mm}}"


def _render_block(block: PrintBlock, definition: DocTypeDef, data: Mapping[str, Any],
                  fields: Mapping[str, Any], children: Mapping[str, Any], values: Mapping[str, str],
                  titles: Titles = None, money: Money | None = None, fmt: Formats | None = None) -> str:
    money = money or Money(definition, data, children, {})
    if isinstance(block, TitleBlock):
        return f"<h1>{escape(render_text(block.text, values, _readable(data, fields, fmt)))}</h1>"
    if isinstance(block, TextBlock):
        return f"<p class=t>{escape(render_text(block.text, values, _readable(data, fields, fmt)))}</p>"
    if isinstance(block, SpacerBlock):
        return f'<div style="height:{block.size}mm"></div>'
    if isinstance(block, PageBreakBlock):
        return '<div class="pb"></div>'
    if isinstance(block, FieldsBlock):
        return _render_fields(block, data, fields, titles, money, fmt)
    if isinstance(block, TotalsBlock):
        return _render_totals(block, data, fields, titles, money, fmt)
    if isinstance(block, TableBlock):
        return _render_table(block, data, children.get(block.field), titles, money, fmt)
    if isinstance(block, QrBlock):
        return _render_qr(block, data)
    return ""


def _render_qr(block: QrBlock, data: Mapping[str, Any]) -> str:
    value = data.get(block.field)
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        src = qrcodes.data_uri(value)
    except ValueError:  # trop long pour un QR lisible : rien plutôt qu'une image fausse (la limite est dite dans `qrcodes`)
        return ""
    caption = f'<div class="qr-label">{escape(block.label)}</div>' if block.label else ""
    return (f'<div class="qr" style="text-align:{block.align}"><img src="{src}" alt="QR" '
            f'style="width:{block.size}mm;height:{block.size}mm">{caption}</div>')


def _readable(data: Mapping[str, Any], fields: Mapping[str, Any], fmt: Formats | None) -> Mapping[str, Any]:
    """Les données telles qu'un TEXTE les cite (`{{ doc.date }}` dans un titre) : nombres et dates écrits comme dans les cellules."""
    if fmt is None:
        return data
    out = dict(data)
    for name, value in data.items():
        kind = getattr(fields.get(name), "fieldtype", None)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        if kind in NUMERIC:
            out[name] = fmt.number(_number(value) if isinstance(value, float) else str(value))
        elif kind == "Date" and isinstance(value, str):
            out[name] = fmt.date(value)
        elif kind == "Datetime" and isinstance(value, str):
            out[name] = fmt.instant(value)
    return out


def _render_fields(block: FieldsBlock, data: Mapping[str, Any], fields: Mapping[str, Any], titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    cells = [
        f"<td><span class=k>{_label(fields.get(n), n)}</span><br>{_cell(data.get(n), fields.get(n), titles, money.code(fields.get(n)), fmt)}</td>"
        for n in block.fields
    ]
    rows = [cells[i : i + block.columns] for i in range(0, len(cells), block.columns)]
    pad = lambda r: r + ["<td></td>"] * (block.columns - len(r))  # noqa: E731 — une ligne incomplète garde ses colonnes
    head = f"<h2>{escape(block.label)}</h2>" if block.label else ""
    return head + '<table class="fields">' + "".join(f"<tr>{''.join(pad(r))}</tr>" for r in rows) + "</table>"


def _render_totals(block: TotalsBlock, data: Mapping[str, Any], fields: Mapping[str, Any], titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    last = len(block.fields) - 1
    rows = []
    for i, n in enumerate(block.fields):
        strong = ' class="grand"' if i == last else ""
        rows.append(f"<tr{strong}><td>{_label(fields.get(n), n)}</td><td class=r>{_cell(data.get(n), fields.get(n), titles, money.code(fields.get(n)), fmt)}</td></tr>")
    return '<table class="totaux">' + "".join(rows) + "</table>"


def _render_table(block: TableBlock, data: Mapping[str, Any], child: Any, titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    rows = data.get(block.field)
    rows = [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []
    child_fields = child.field_map if child is not None else {}
    head = "".join(
        f'<th class={c.align or "left"}'
        + (f' style="width:{c.width}%"' if c.width else "")
        + f">{escape(c.label) if c.label else _label(child_fields.get(c.field), c.field)}</th>"
        for c in block.columns
    )
    thead = f"<thead><tr>{head}</tr></thead>" if block.repeat_header else ""
    groups: list[tuple[Any, list[Mapping[str, Any]]]] = []
    if block.group_by is None:
        groups = [(None, rows)]
    else:
        seen: dict[Any, list[Mapping[str, Any]]] = {}
        for row in rows:  # l'ordre de PREMIÈRE apparition : celui que l'utilisateur a saisi
            seen.setdefault(row.get(block.group_by), []).append(row)
        groups = list(seen.items())
    out: list[str] = []
    for key, members in groups:
        if block.group_by is not None:
            out.append(f'<tr class="grp"><td colspan={len(block.columns)}>{_cell(key, child_fields.get(block.group_by), titles, None, fmt)}</td></tr>')
        for row in members:
            strong = ' class="em"' if block.emphasis is not None and row.get(block.emphasis) is True else ""
            out.append(f"<tr{strong}>" + "".join(
                f"<td class={c.align or 'left'}>"
                f"{_cell(row.get(c.field), child_fields.get(c.field), titles, money.code(child_fields.get(c.field), row, block.field), None if c.raw else fmt)}</td>"
                for c in block.columns) + "</tr>")
        if block.subtotal:
            cells = []
            for c in block.columns:
                if c.field in block.subtotal:
                    code = money.code(child_fields.get(c.field), members[0], block.field) if members else None
                    total = _sum(members, c.field, child_fields.get(c.field), None if c.raw else fmt) + (f" {escape(code)}" if code else "")
                    cells.append(f"<td class={c.align or 'right'}>{total}</td>")
                else:
                    cells.append(f"<td class={c.align or 'left'}></td>")
            out.append('<tr class="sub">' + "".join(cells) + "</tr>")
    label = f"<h2>{escape(block.label)}</h2>" if block.label else ""
    return f'{label}<table class="lines {block.style} {block.density}">{thead}<tbody>{"".join(out)}</tbody></table>'


def _css_string(text: str) -> str:
    """Un texte dans une chaîne CSS, TOUT caractère non alphanumérique écrit `\\HHHHHH` (six chiffres : aucun séparateur à ajouter,
    donc aucune espace avalée après l'échappement). Ni guillemet, ni `<`, ni `&` ne sort tel quel : la chaîne ne peut ni se fermer,
    ni fermer la balise <style>, ni être relue comme une entité — le nom d'une société « Durand & Fils » s'imprime tel quel."""
    return '"' + "".join(c if c.isascii() and c.isalnum() else f"\\{ord(c):06x}" for c in text) + '"'


# La SEULE suite qui termine un élément de texte brut : voir `_checked_css`. Insensible à la casse, comme le tokenizer HTML.
_CLOSES_STYLE = re.compile(r"</style", re.IGNORECASE)


def _checked_css(css: str) -> str:
    """Du CSS d'appelant (`render_html(css_extra=…)`), posé TEL QUEL dans le <style>.

    Il était échappé en HTML, et c'était une faute : <style> est un élément de TEXTE BRUT, où les entités ne sont pas
    relues. L'échappement ne protégeait donc de rien et cassait le CSS — « &amp; » imprimé pour le `&` d'un `content:`,
    « &gt; » pour un sélecteur enfant, « &lt; » pour un `@media (width < 600px)`. C'est ce qui obligeait l'appelant à
    échapper lui-même ses chaînes (traoreera/doctype#63, qui a réglé le cas des bandes de page avec `_css_string`).

    Ce qui protège, c'est de refuser la seule suite capable de fermer la balise. Aucun CSS ne contient `</style` : on le
    refuse au lieu de le nettoyer, comme le reste du moteur (`print_document` refuse un style, il ne le corrige pas)."""
    if _CLOSES_STYLE.search(css):
        raise ValueError("css_extra ne peut pas contenir `</style` : il fermerait la feuille de style")
    return css


def page_bands_css(page: PageSetup, values: Mapping[str, str], data: Mapping[str, Any]) -> str:
    """Les boîtes de marge `@page` de l'en-tête et du pied de page. `{page}` / `{pages}` deviennent les compteurs du moteur de
    rendu (`counter(page)`, `counter(pages)`) ; le reste passe par la substitution bornée des textes, puis par `_css_string`."""
    out: list[str] = []
    for edge, band in page.bands():
        for zone, text in band.zones():
            shown = render_text(text, values, data)
            pieces: list[str] = []
            at = 0
            for m in _PAGE_COUNTER.finditer(shown):
                if m.start() > at:
                    pieces.append(_css_string(shown[at : m.start()]))
                pieces.append(f"counter({m.group(1)})")
                at = m.end()
            if at < len(shown):
                pieces.append(_css_string(shown[at:]))
            if pieces:
                # `no-contextual` ICI AUSSI : une boîte de marge n'hérite pas de `body`, et sans lui le tiret entre deux chiffres
                # d'un numéro (« FA-2026-00001 ») sortait en glyphe sans correspondance Unicode — introuvable dans le PDF (mesuré).
                out.append(f"@{edge}-{zone}{{content:{' '.join(pieces)};font-family:sans-serif;font-size:8pt;color:#555;"
                           "font-variant-ligatures:no-contextual}")
    return f"@page{{{''.join(out)}}}" if out else ""


def _stylesheet(page: PageSetup) -> str:
    """La feuille de style. Flux et tableaux SEULEMENT : le moteur ne connaît pas CSS grid."""
    size = f"{page.size} {page.orientation}" if page.orientation == "landscape" else page.size
    return (
        f"@page{{size:{size};margin:{page.top}mm {page.right}mm {page.bottom}mm {page.left}mm}}"
        # `no-contextual` : une police comme Inter remplace le tiret ENTRE DEUX CHIFFRES par une variante sans
        # correspondance Unicode — « FA-2026-00001 » s'imprimait juste mais ne se retrouvait plus en cherchant dans
        # le PDF (le texte extrait portait U+E088). Un numéro de facture doit se copier et se chercher.
        "body{font-family:sans-serif;font-size:10pt;color:#000;margin:0;font-variant-ligatures:no-contextual}"
        "h1{font-size:16pt;margin:0 0 5mm}h2{font-size:11pt;margin:5mm 0 2mm}"
        "p.t{margin:2mm 0;white-space:pre-wrap}"
        "span.k{font-size:8pt;color:#555}"
        "div.qr{margin:2mm 0;break-inside:avoid}div.qr img{image-rendering:pixelated}div.qr-label{font-size:7pt;color:#555}"
        "table.fields{width:100%;border-collapse:collapse;margin-bottom:4mm}"
        "table.fields td{padding:1mm 2mm 1mm 0;vertical-align:top}"
        "table.lines{width:100%;border-collapse:collapse}"
        "table.lines thead{display:table-header-group}"  # l'en-tête se répète : mesuré sur 11 pages
        "table.lines tbody tr{page-break-inside:avoid}"
        + print_document.table_css()
        + "table.lines.normal th,table.lines.normal td{padding:1.2mm 2mm}"
        "table.lines.compact th,table.lines.compact td{padding:0.6mm 1.5mm;font-size:9pt}"
        "tr.grp td{font-weight:bold;background:#f4f4f4}"
        "tr.sub td{font-weight:bold;border-top:0.3mm solid #888}"
        "table.lines tr.em td{font-weight:bold;border-top:0.3mm solid #888}"
        "table.totaux{margin:5mm 0 0 auto;width:70mm;border-collapse:collapse}"
        "table.totaux td{padding:1mm 0}table.totaux tr.grand td{font-weight:bold;border-top:0.3mm solid #000}"
        ".left{text-align:left}.right{text-align:right}.center{text-align:center}td.r,th.r{text-align:right}"
        ".pb{page-break-before:always}"
    )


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
