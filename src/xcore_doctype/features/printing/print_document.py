"""Le gabarit d'impression comme DOCUMENT LIBRE, façon traitement de texte (process/impression.md §12).

Un gabarit peut être une pile de blocs (`printing.PrintTemplate.blocks`) ou, depuis le 29 oct., un document
écrit à l'écran comme dans Word : du texte mis en forme, des tableaux de mise en page, des images (dans le texte,
habillées, ou posées librement sur la page), les VALEURS du document insérées dans le texte, et le tableau des
lignes. Ce module est PUR, comme `printing.py` : il valide ce HTML et le rend, sans base ni droits.

Trois règles, qui sont celles du reste de l'impression :

- **Un sous-ensemble FERMÉ, refusé et non nettoyé.** Toute balise, tout attribut, toute propriété de style hors
  liste est une FAUTE dite à l'enregistrement — la règle de `fieldtypes.rich_text`, jamais un « nettoyage » qui
  laisserait croire qu'un gabarit dit ce qu'il ne dit plus. Et le rendu ne recopie JAMAIS l'entrée : il
  réécrit l'arbre analysé, attribut par attribut, depuis des valeurs vérifiées. Un `style` n'est pas une chaîne
  qu'on laisse passer, c'est une liste de couples propriété/valeur reconstruits.
- **Aucun code, aucune URL.** Pas de `<script>`, pas d'événement, pas de `href`, pas de `src` : une image est
  un IDENTIFIANT de fichier du tenant (`data-file`), que le service résout lui-même en URL `data:` (§6 : le
  moteur n'a pas de réseau). Un `url(...)` dans un style n'a aucune propriété où se loger.
- **Les valeurs sont celles du document, échappées.** Un champ inséré (`<span data-value="doc.client">`) est
  remplacé à l'impression par la valeur, rendue comme une cellule (`printing._cell` : le titre d'un lien, un
  décimal à son échelle). Le tableau des lignes, les totaux et une grille de champs sont des blocs du
  vocabulaire existant, INCORPORÉS (`<div data-block='{…}'>`) et rendus par le même code : un seul rendu de
  tableau, sous-totaux exacts compris.

Une image « devant le texte » se place en millimètres depuis le coin haut-gauche de la zone imprimable de la
PREMIÈRE page (`left`/`top`), comme dans l'éditeur : mesuré, PlutoPrint suit `position:absolute` dans un
conteneur `position:relative` au millimètre (tests/unit/test_pdf_engine.py).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from typing import Any, Callable, Iterator, Literal, get_args

from pydantic import TypeAdapter, ValidationError
from xcore_doctype.core.errors import said

# Bornes : un gabarit reste un gabarit. 200 000 caractères tiennent dans un habillage (256 Kio).
MAX_CONTENT = 200_000
MAX_NODES = 20_000
MAX_DEPTH = 40
MAX_IMAGES = 30
MAX_EMBEDDED_BLOCKS = 40
MAX_BLOCK_DEPTH = 20  # un bloc du vocabulaire en compte 3 (bloc, colonnes, colonne)

# Se jugent par `fullmatch` : en Python `$` accepte aussi un retour à la ligne final (pas en JavaScript, donc pas au Desk).
FILE_ID = re.compile(r"[0-9a-f]{32}")
VALUE = re.compile(r"name|doctype|doc\.[a-z][a-z0-9_]{0,62}")
# Un entier d'attribut (`colspan`, `start`) : `[0-9]` et une longueur bornée. `str.isdigit()` dit vrai de « ² », que `int()` refuse,
# et `int()` lève aussi au-delà de 4300 chiffres.
INTEGER = re.compile(r"[0-9]{1,5}")

# Balise -> attributs permis. Rien d'autre n'existe.
_TEXT_BLOCK = frozenset({"style"})
TAGS: dict[str, frozenset[str]] = {
    "p": _TEXT_BLOCK, "h1": _TEXT_BLOCK, "h2": _TEXT_BLOCK, "h3": _TEXT_BLOCK, "blockquote": frozenset(),
    "ul": frozenset(), "ol": frozenset({"start"}), "li": _TEXT_BLOCK,
    "strong": frozenset(), "b": frozenset(), "em": frozenset(), "i": frozenset(), "u": frozenset(), "s": frozenset(),
    "sub": frozenset(), "sup": frozenset(), "br": frozenset(), "hr": frozenset(),
    "span": frozenset({"style", "data-value"}),
    "table": frozenset({"style", "data-style", "data-borders"}), "colgroup": frozenset(), "col": frozenset({"style"}),
    "thead": frozenset(), "tbody": frozenset(), "tr": frozenset(),
    "td": frozenset({"style", "colspan", "rowspan", "colwidth"}), "th": frozenset({"style", "colspan", "rowspan", "colwidth"}),
    "img": frozenset({"data-file", "data-wrap", "style"}),
    "div": frozenset({"data-block", "data-page-break"}),
}
VOID = frozenset({"br", "hr", "img", "col"})
WRAPS = ("inline", "left", "right", "front")

# Les STYLES DE TABLEAU, une liste fermée et PARTAGÉE : le tableau des lignes (`TableBlock.style`) et un tableau de
# mise en page (`<table data-style>`) choisissent dans la même galerie et s'impriment par les mêmes règles
# (`table_css`). Le Desk dessine la galerie avec la même liste (`tests/vectors/table_styles.json`).
TableStyle = Literal["bordered", "ruled", "plain", "striped", "accent", "boxed"]
TABLE_STYLES: tuple[str, ...] = get_args(TableStyle)
# L'ancien attribut d'un tableau de mise en page (avant la galerie) : `all` = quadrillé, `none` = sans bordure.
# Toujours LU, pour les gabarits enregistrés avant ; l'éditeur n'écrit plus que `data-style`.
_LEGACY_BORDERS = {"all": "bordered", "none": "plain"}


def table_style(attrs: dict[str, str]) -> str:
    """Le style d'un tableau de mise en page : `data-style`, sinon l'ancien `data-borders`, sinon quadrillé."""
    if "data-style" in attrs:
        return attrs["data-style"]
    return _LEGACY_BORDERS.get(attrs.get("data-borders", "all"), "bordered")


def table_css() -> str:
    """Les règles des styles de tableau, pour les DEUX sortes de tableau. Une seule écriture, donc un seul rendu.

    L'« en-tête » n'est pas le même élément : les `th` du tableau des lignes, la PREMIÈRE ligne d'un tableau de
    mise en page (TipTap n'y met pas de `thead`). PlutoPrint suit `:first-child` et `:nth-child` (mesuré).
    """
    cell = lambda s: f"table.lines.{s} th,table.lines.{s} td,table.lay.{s} td,table.lay.{s} th"  # noqa: E731
    head = lambda s: f"table.lines.{s} th,table.lay.{s} tr:first-child>*"  # noqa: E731
    body = lambda s: f"table.lines.{s} tbody tr:nth-child(even) td,table.lay.{s} tr:nth-child(even)>*"  # noqa: E731
    return (
        f"{cell('bordered')}{{border:0.2mm solid #888}}{head('bordered')}{{background:#eee}}"
        f"{cell('ruled')}{{border-bottom:0.2mm solid #bbb}}{head('ruled')}{{background:#eee}}"
        f"{head('striped')}{{font-weight:bold;border-bottom:0.3mm solid #555}}{body('striped')}{{background:#f2f4f7}}"
        f"{cell('accent')}{{border-bottom:0.2mm solid #ccc}}{head('accent')}{{background:#2f3e4e;color:#fff;font-weight:bold}}"
        "table.lines.boxed,table.lay.boxed{border:0.3mm solid #555}"
        f"{head('boxed')}{{background:#eee;border-bottom:0.3mm solid #555}}"
    )

# Les propriétés de style permises, et la forme de leur valeur. Une couleur est une couleur, une taille une
# taille BORNÉE : jamais un `url(`, une `expression(`, un `position` choisi par l'auteur.
# Un nom de couleur CSS (`red`, `navy`) est un mot : sans parenthèse ni deux-points, il ne cache rien.
# `[0-9]` et non `\d`, qui en Python admet tout chiffre Unicode (« ٤٠mm ») : le Desk (`printdoc.ts`) ne les prend pas.
_COLOR = r"#[0-9a-f]{3}|#[0-9a-f]{6}|rgba?\(\s*[0-9]{1,3}\s*,\s*[0-9]{1,3}\s*,\s*[0-9]{1,3}\s*(,\s*(0|1|0?\.[0-9]{1,3})\s*)?\)|[a-z]{3,20}"
_LEN = r"[0-9]{1,4}(\.[0-9]{1,3})?(mm|px|%)"
STYLES: dict[str, re.Pattern[str]] = {
    "color": re.compile(rf"^({_COLOR})$"),
    "background-color": re.compile(rf"^({_COLOR})$"),
    "font-size": re.compile(r"^[0-9]{1,2}(\.[0-9]{1,2})?(pt|px)$"),
    "line-height": re.compile(r"^[0-4](\.[0-9]{1,2})?$"),
    "text-align": re.compile(r"^(left|right|center|justify)$"),
    "vertical-align": re.compile(r"^(top|middle|bottom)$"),
    "width": re.compile(rf"^({_LEN})$"),
    "min-width": re.compile(rf"^({_LEN})$"),
    "height": re.compile(rf"^({_LEN})$"),
    "left": re.compile(r"^-?[0-9]{1,3}(\.[0-9]{1,2})?mm$"),
    "top": re.compile(r"^-?[0-9]{1,3}(\.[0-9]{1,2})?mm$"),
    # Une zone de signature, un tableau court : ne pas le couper entre deux pages. Le seul mot permis est `avoid`.
    "page-break-inside": re.compile(r"^avoid$"),
}
# Où chaque propriété a un sens : une position n'existe que sur une image « devant le texte ».
_STYLE_ON: dict[str, frozenset[str]] = {
    "p": frozenset({"text-align", "line-height", "color", "background-color", "font-size", "page-break-inside"}),
    "h1": frozenset({"text-align", "line-height", "color", "background-color", "font-size"}),
    "h2": frozenset({"text-align", "line-height", "color", "background-color", "font-size"}),
    "h3": frozenset({"text-align", "line-height", "color", "background-color", "font-size"}),
    "li": frozenset({"text-align", "line-height"}),
    "span": frozenset({"color", "background-color", "font-size", "line-height"}),
    "table": frozenset({"width", "min-width", "page-break-inside"}),
    "col": frozenset({"width", "min-width"}),
    # `height` : la place d'une signature ou d'un cachet, réservée par une mesure et non par une suite de <br>.
    "td": frozenset({"width", "height", "background-color", "vertical-align", "text-align"}),
    "th": frozenset({"width", "height", "background-color", "vertical-align", "text-align"}),
    "img": frozenset({"width", "height", "left", "top"}),
}
_FONT_PX = (6.0, 96.0)  # en points comme en pixels : un caractère illisible ou une page entière sont des fautes
_MAX_MM, _MAX_PX = 500.0, 2000.0


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    style: list[tuple[str, str]] = field(default_factory=list)
    children: list["Node | str"] = field(default_factory=list)
    block: Any = None  # le bloc incorporé, une fois validé (`data-block`)


class _TooDeep(Exception):
    """L'imbrication dépasse `MAX_DEPTH` : `_Builder` a noté la faute, l'analyse s'arrête là."""


class _Builder(HTMLParser):
    """Construit l'arbre en notant CHAQUE faute : un gabarit refusé dit tout ce qui ne va pas, pas seulement la première."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack: list[Node] = [self.root]
        self.problems: list[str] = []
        self.count = 0

    def _fault(self, msg: str) -> None:
        if len(self.problems) < 20:
            self.problems.append(msg)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.count += 1
        if tag not in TAGS:
            self._fault(f"la balise <{tag}> n'est pas permise dans un gabarit")
            tag = "span"  # on continue l'analyse pour signaler le reste ; le gabarit est refusé de toute façon
            attrs = []
        node = Node(tag)
        allowed = TAGS[tag]
        for key, value in attrs:
            if key not in allowed:
                self._fault(f"<{tag}> : l'attribut {key!r} n'est pas permis")
                continue
            value = value or ""
            if key == "style":
                node.style = _parse_style(tag, value, self._fault)
            else:
                node.attrs[key] = value
        if len(self.stack) > MAX_DEPTH:
            self._fault(f"le document est imbriqué trop profondément (plus de {MAX_DEPTH} niveaux)")
            # Continuer construirait un arbre que tout parcours récursif (vérification, rendu) descendrait jusqu'à déborder la pile.
            raise _TooDeep
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        # Une balise fermée sans avoir été ouverte, ou dans le désordre : HTML que l'éditeur ne produit pas.
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return
        self._fault(f"</{tag}> ferme une balise qui n'est pas ouverte")

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)

    def handle_comment(self, data: str) -> None:
        self._fault("un commentaire HTML n'est pas permis dans un gabarit")

    def handle_decl(self, decl: str) -> None:
        self._fault("une déclaration (<!…>) n'est pas permise dans un gabarit")

    def handle_pi(self, data: str) -> None:
        self._fault("une instruction (<?…>) n'est pas permise dans un gabarit")

    def unknown_decl(self, data: str) -> None:
        self._fault("une section <![…]> n'est pas permise dans un gabarit")


def _parse_style(tag: str, raw: str, fault: Callable[[str], None]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    allowed = _STYLE_ON.get(tag, frozenset())
    for part in raw.split(";"):
        if not part.strip():
            continue
        prop, sep, value = part.partition(":")
        prop, value = prop.strip().lower(), value.strip().lower()
        if not sep or prop not in STYLES or prop not in allowed:
            fault(f"<{tag}> : la propriété de style {prop or part.strip()!r} n'est pas permise ici")
            continue
        if not STYLES[prop].match(value) or not _bounded(prop, value):
            fault(f"<{tag}> : {prop}: {value!r} n'est pas une valeur permise")
            continue
        out.append((prop, value))
    return out


def _bounded(prop: str, value: str) -> bool:
    """Une valeur NUMÉRIQUE dans ses bornes ; un mot-clé (`center`) ou une couleur l'est déjà par son motif."""
    if prop in ("text-align", "vertical-align", "color", "background-color", "page-break-inside"):
        return True
    number = float(re.match(r"-?[\d.]+", value).group(0))  # type: ignore[union-attr]  # le motif l'a garanti
    if prop == "font-size":
        return _FONT_PX[0] <= number <= _FONT_PX[1]
    if prop == "line-height":
        return 0.5 <= number <= 4
    if prop in ("left", "top"):
        return -50 <= number <= _MAX_MM
    if value.endswith("%"):
        return number <= 100
    return number <= (_MAX_MM if value.endswith("mm") else _MAX_PX)


@dataclass
class Parsed:
    """Le document analysé : son arbre, ses fautes, et ce que le service doit résoudre (images, liens)."""

    root: Node
    problems: list[str]
    files: list[str]


def parse(content: str, block_adapter: TypeAdapter[Any] | None = None) -> Parsed:
    """Analyse le HTML d'un gabarit. Ne lève pas : rend les fautes (`problems`), que l'appelant transforme en refus.

    `block_adapter` valide un bloc incorporé (`printing` le fournit : le module ne l'importe pas, pour éviter le
    cycle `printing` → `print_document` → `printing`).
    """
    if not isinstance(content, str):
        return Parsed(Node("#root"), ["le contenu d'un gabarit est du texte (HTML)"], [])
    if len(content) > MAX_CONTENT:
        return Parsed(Node("#root"), [f"le contenu dépasse {MAX_CONTENT} caractères"], [])
    if "\x00" in content:
        return Parsed(Node("#root"), ["le contenu contient un caractère nul"], [])
    b = _Builder()
    try:
        b.feed(content)
        b.close()
    except _TooDeep:
        return Parsed(Node("#root"), b.problems, [])
    except ValueError:  # `html` convertit `&#999…;` par `int()`, qui lève au-delà de 4300 chiffres : rien d'autre ne lève ici
        b._fault("une référence de caractère (&#…;) est démesurée")
        return Parsed(Node("#root"), b.problems, [])
    if b.count > MAX_NODES:
        b._fault(f"le document compte plus de {MAX_NODES} balises")
    c = _Checker(b._fault, block_adapter)
    c.walk(b.root)
    if len(c.files) > MAX_IMAGES:
        b._fault(f"{MAX_IMAGES} images au plus dans un gabarit")
    if c.blocks > MAX_EMBEDDED_BLOCKS:
        b._fault(f"{MAX_EMBEDDED_BLOCKS} blocs incorporés au plus dans un gabarit")
    return Parsed(b.root, b.problems, c.files)


def _integer_within(text: str, low: int, high: int) -> bool:
    return INTEGER.fullmatch(text) is not None and low <= int(text) <= high


class _Checker:
    """Vérifie l'arbre construit, balise par balise : `_Builder` a jugé les NOMS (balises, attributs, styles), ici ce
    sont les VALEURS des attributs. Relève au passage les images citées et valide les blocs incorporés."""

    def __init__(self, fault: Callable[[str], None], block_adapter: TypeAdapter[Any] | None) -> None:
        self._fault, self._adapter = fault, block_adapter
        self.files: list[str] = []  # sans doublon, dans l'ordre du document
        self.blocks = 0

    def walk(self, node: Node) -> None:
        for child in node.children:
            if isinstance(child, str):
                continue
            match child.tag:
                case "span":
                    self._value(child.attrs)
                case "img":
                    self._image(child)
                case "td" | "th":
                    self._cell(child.tag, child.attrs)
                case "ol":
                    self._list(child.attrs)
                case "table":
                    self._table(child.attrs)
                case "div":
                    self._block(child)
            self.walk(child)

    def _value(self, a: dict[str, str]) -> None:
        if "data-value" in a and not VALUE.fullmatch(a["data-value"]):
            self._fault(f"valeur insérée inconnue : {a['data-value']!r} (permis : name, doctype, doc.<champ>)")

    def _image(self, node: Node) -> None:
        a = node.attrs
        fid = a.get("data-file", "")
        if not FILE_ID.fullmatch(fid):
            self._fault("une image cite un fichier du tenant par son identifiant (data-file), jamais une adresse")
        elif fid not in self.files:
            self.files.append(fid)
        if a.get("data-wrap", "inline") not in WRAPS:
            self._fault(f"image : data-wrap doit être {', '.join(WRAPS)}")
        if a.get("data-wrap") != "front" and any(p in ("left", "top") for p, _ in node.style):
            self._fault("image : une position (left/top) n'existe que pour une image « devant le texte »")

    def _cell(self, tag: str, a: dict[str, str]) -> None:
        for key in ("colspan", "rowspan"):
            if key in a and not _integer_within(a[key], 1, 20):
                self._fault(f"<{tag}> : {key} doit être un entier de 1 à 20")
        if "colwidth" in a and not re.fullmatch(r"\d{1,4}(,\d{1,4})*", a["colwidth"]):
            self._fault(f"<{tag}> : colwidth doit être une liste d'entiers")

    def _list(self, a: dict[str, str]) -> None:
        if "start" in a and not _integer_within(a["start"], 0, 10_000):
            self._fault("<ol> : start doit être un entier")

    def _table(self, a: dict[str, str]) -> None:
        if a.get("data-borders", "all") not in _LEGACY_BORDERS:
            self._fault("<table> : data-borders doit être all ou none")
        if a.get("data-style", "bordered") not in TABLE_STYLES:
            self._fault(f"<table> : data-style doit être {', '.join(TABLE_STYLES)}")

    def _block(self, node: Node) -> None:
        """Un `<div>` n'est jamais du texte : un bloc incorporé OU un saut de page, et vide (son contenu est retiré de l'arbre)."""
        a = node.attrs
        if ("data-block" in a) == ("data-page-break" in a):
            self._fault("<div> : seulement un bloc incorporé (data-block) ou un saut de page (data-page-break)")
        elif "data-block" in a:
            self.blocks += 1
            node.block = _embedded(a["data-block"], self._adapter, self._fault)
        if node.children and any(not isinstance(c, str) or c.strip() for c in node.children):
            self._fault("<div> : un bloc incorporé ou un saut de page n'a pas de contenu")
        node.children = []


def _too_nested(raw: str) -> bool:
    """Plus de `MAX_BLOCK_DEPTH` crochets ouverts à la fois, hors des chaînes. Compté ici, avant `json` : la profondeur où il déborde la pile dépend
    de la machine, et là où elle est grande un bloc sans fond passait."""
    depth, in_text, escaped = 0, False, False
    for c in raw:
        if in_text:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_text = False
        elif c == '"':
            in_text = True
        elif c in "[{":
            depth += 1
            if depth > MAX_BLOCK_DEPTH:
                return True
        elif c in "]}":
            depth -= 1
    return False


def _embedded(raw: str, adapter: TypeAdapter[Any] | None, fault: Callable[[str], None]) -> Any:
    if _too_nested(raw):
        fault("bloc incorporé : data-block est imbriqué trop profondément")
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        fault("bloc incorporé : data-block n'est pas du JSON")
        return None
    if not isinstance(data, dict) or data.get("type") not in ("table", "totals", "fields", "qr"):
        fault("bloc incorporé : seulement un tableau des lignes, des totaux, une grille de champs ou un QR code")
        return None
    if adapter is None:
        return data
    try:
        return adapter.validate_python(data)
    except ValidationError as e:
        fault("bloc incorporé invalide : " + "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {said(err)}" for err in e.errors()[:3]))
        return None


def iter_nodes(node: Node) -> Iterator[Node]:
    for child in node.children:
        if isinstance(child, Node):
            yield child
            yield from iter_nodes(child)


def values_cited(root: Node) -> list[str]:
    """Les `doc.<champ>` que le texte insère, dans l'ordre (pour les refus au chargement et la résolution des titres)."""
    out: list[str] = []
    for n in iter_nodes(root):
        v = n.attrs.get("data-value") if n.tag == "span" else None
        if v and v.startswith("doc.") and v[4:] not in out:
            out.append(v[4:])
    return out


def embedded_blocks(root: Node) -> list[Any]:
    return [n.block for n in iter_nodes(root) if n.tag == "div" and n.block is not None]


# ── Rendu ─────────────────────────────────────────────────────────────────────


def render(
    root: Node,
    *,
    value: Callable[[str], str],
    block: Callable[[Any], str],
    image: Callable[[str], str | None],
) -> str:
    """Réécrit l'arbre en HTML pour le moteur. `value(token)` rend une valeur DÉJÀ échappée, `block(b)` un bloc
    incorporé, `image(id)` une URL `data:` (ou `None` : l'image absente ne s'imprime pas, rien ne casse)."""
    return "".join(_render(c, value, block, image) for c in root.children)


def _style(pairs: list[tuple[str, str]]) -> str:
    return ";".join(f"{p}:{v}" for p, v in pairs)


def _render(node: Node | str, value: Callable[[str], str], block: Callable[[Any], str], image: Callable[[str], str | None]) -> str:
    if isinstance(node, str):
        return escape(node, quote=False)
    tag, a = node.tag, node.attrs
    if tag == "span" and "data-value" in a:
        return value(a["data-value"])
    if tag == "div":
        if "data-page-break" in a:
            return '<div class="pb"></div>'
        return block(node.block) if node.block is not None else ""
    if tag == "img":
        src = image(a.get("data-file", ""))
        if src is None:
            return ""
        wrap = a.get("data-wrap", "inline")
        style = _style(node.style)
        return f'<img class="im {wrap}" src="{src}" alt=""' + (f' style="{style}"' if style else "") + ">"
    attrs = ""
    if node.style:
        attrs += f' style="{_style(node.style)}"'
    for key in ("colspan", "rowspan", "start"):
        if key in a and INTEGER.fullmatch(a[key]):
            attrs += f' {key}="{int(a[key])}"'
    if tag == "table":
        attrs += f' class="lay {table_style(a)}"'
    if tag in VOID:
        return f"<{tag}{attrs}>"
    inner = "".join(_render(c, value, block, image) for c in node.children)
    return f"<{tag}{attrs}>{inner}</{tag}>"


# La feuille du document libre. Le Desk applique LES MÊMES règles à sa page d'édition (`PrintDocEditor.vue`) :
# ce qu'on voit en écrivant est ce qui s'imprime.
STYLESHEET = (
    # `padding-top` : sans lui la marge haute du premier titre « traverse » le conteneur et décale TOUTES les
    # images placées (mesuré : 4,2 mm sous un <p> par défaut). `display:flow-root` ferait pareil ailleurs, mais
    # PlutoPrint l'ignore — mesuré aussi.
    "div.doc{position:relative;padding-top:0.01mm}"
    "div.doc p{margin:0 0 2mm}div.doc h1{font-size:18pt;margin:0 0 3mm}div.doc h2{font-size:14pt;margin:3mm 0 2mm}"
    "div.doc h3{font-size:11pt;margin:2mm 0 1mm}div.doc ul,div.doc ol{margin:0 0 2mm;padding-left:6mm}"
    "div.doc li p{margin:0}div.doc blockquote{margin:0 0 2mm;padding-left:3mm;border-left:0.6mm solid #bbb}"
    "div.doc hr{border:0;border-top:0.2mm solid #888;margin:3mm 0}"
    "table.lay{border-collapse:collapse;width:100%;margin:0 0 2mm}"
    "table.lay td,table.lay th{padding:1mm 1.5mm;vertical-align:top}"
    "table.lay p{margin:0}"
    "img.im{max-width:100%}img.im.left{float:left;margin:0 3mm 2mm 0}img.im.right{float:right;margin:0 0 2mm 3mm}"
    "img.im.front{position:absolute;max-width:none;z-index:2}"
)
