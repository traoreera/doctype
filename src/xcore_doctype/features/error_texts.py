"""Les messages d'erreur dans la langue de la requête : un catalogue de PHRASES À TROUS, appliqué au moment où l'erreur sort.

Le moteur et les modules écrivent leurs refus en français, là où ils les prononcent (`f"{doctype} « {name} » introuvable"`). Les traduire
sur place obligerait des milliers de lignes, et tous les plugins, à passer par une fonction. On traduit donc la phrase FINIE, à la porte
HTTP, d'après `<plugin>/translations/errors/<langue>.yaml` :

    "{1} « {2} » introuvable": "{1:t} “{2}” not found"

- la clé est le texte du code, chaque valeur insérée remplacée par un trou numéroté dans l'ordre ;
- la traduction place les trous où elle veut, ou les omet. `{2}` recopie la valeur telle quelle : c'est une donnée. `{1:t}` la traduit
  aussi : un morceau de phrase (une autre entrée du catalogue), le libellé d'un type ou d'un champ, ou une liste de ceux-ci ;
- la phrase la plus précise gagne (le plus de texte fixe) ; sans entrée, le texte reste tel quel. Une phrase trop générale pour être
  reconnue sans risque (« Compte {1} ») s'écrit en face d'elle-même : elle est vue, et n'est pas appliquée. Le `code` ne change jamais ;
- un message qui en réunit plusieurs (« ; », une ligne chacun) se traduit phrase par phrase.

La recherche est linéaire (des `str.find` successifs, jamais d'expression régulière) : une valeur vient d'un utilisateur.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from fastapi import HTTPException, Request

from xcore_doctype.core.errors import InvalidDefinition

if TYPE_CHECKING:
    from xcore_doctype.features.translations import Translations

HOLE = re.compile(r"\{(\d{1,2})(:t)?\}")
JOINTS = ("\n", " ; ", "; ", " | ")  # ce qui sépare des phrases entières
LISTED = (*JOINTS, ", ", " ou ", " et ", " — ", " : ")  # ce qui sépare les morceaux d'un trou `{n:t}`
QUOTES = (("« ", " »", "“", "”"), ("“", "”", "“", "”"), ("'", "'", "'", "'"), ("(", ")", "(", ")"))
MAX_MESSAGE = 4000  # au-delà, le message part tel quel
MAX_LABEL_WORDS = 8
MAX_PIECES = 60  # au-delà, une liste reste telle quelle : chaque morceau parcourt tout le catalogue
MAX_DEPTH = 4  # un morceau traduit peut en contenir un autre
MAX_TEXT = 2000


class Phrase:
    """Une entrée du catalogue, découpée une fois : les textes fixes de la clé, et la traduction en morceaux."""

    __slots__ = ("literals", "parts", "spoken", "weight")

    def __init__(self, source: str, target: str) -> None:
        holes = HOLE.findall(source)
        if [int(n) for n, _ in holes] != list(range(1, len(holes) + 1)) or any(t for _, t in holes):
            raise ValueError("les trous de la clé se numérotent {1}, {2}… dans l'ordre, sans « :t »")
        self.literals = HOLE.split(source)[::3]
        if "" in self.literals[1:-1]:
            raise ValueError("deux trous qui se suivent ne se distinguent pas : un seul trou les réunit")
        self.weight = sum(map(len, self.literals))
        if holes and not any(c.isalnum() for text in self.literals for c in text):
            raise ValueError("une clé sans aucun mot conviendrait à n'importe quel message")
        self.parts: list[str | tuple[int, bool]] = []
        at = 0
        for m in HOLE.finditer(target):
            if not 1 <= int(m[1]) <= len(holes):
                raise ValueError(f"la traduction cite le trou {{{m[1]}}}, que la clé n'a pas")
            self.parts += [target[at:m.start()], (int(m[1]) - 1, bool(m[2]))]
            at = m.end()
        self.parts.append(target[at:])
        said = {part[0] for part in self.parts if not isinstance(part, str) and part[1]}
        self.spoken = [i in said for i in range(len(holes))]  # les trous que la traduction traduit aussi

    def match(self, text: str) -> list[str] | None:
        """Les valeurs des trous, ou None. Chaque texte fixe se prend au plus tôt, le dernier à la fin. Un trou qui ouvre la phrase, ou une
        donnée, ne traverse pas une jointure : ce serait avaler la phrase d'avant."""
        first, last = self.literals[0], self.literals[-1]
        if len(text) < self.weight or not text.startswith(first) or not text.endswith(last):
            return None
        at, end, values = len(first), len(text) - len(last), []
        for literal in self.literals[1:-1]:
            found = text.find(literal, at, end)
            if found < 0:
                return None
            values.append(text[at:found])
            at = found + len(literal)
        if at > end:
            return None
        values.append(text[at:end])
        if not first.strip() and any(j in values[0] for j in (*JOINTS, " : ")):
            return None
        return None if any("\n" in v or " ; " in v for v, spoken in zip(values, self.spoken) if not spoken) else values

    def resplit(self, values: list[str], known: Callable[[str], object]) -> list[str]:
        """Deux trous que seule une espace sépare (« {type} {nom} ») : le premier prend le plus long libellé connu (« Facture de vente »)."""
        for i, literal in enumerate(self.literals[1:-1]):
            if literal != " " or not self.spoken[i]:
                continue
            words = f"{values[i]} {values[i + 1]}".split(" ")
            for n in range(min(len(words) - 1, MAX_LABEL_WORDS), 0, -1):
                if known(" ".join(words[:n])) is not None:
                    values[i], values[i + 1] = " ".join(words[:n]), " ".join(words[n:])
                    break
        return values


class Phrasebook:
    """Les phrases d'une langue, les plus précises d'abord ; les phrases sans trou se lisent directement."""

    def __init__(self, entries: Mapping[str, str]) -> None:
        self.exact: dict[str, str] = {}
        phrases: list[Phrase] = []
        for source, target in entries.items():
            # Un morceau se cherche sans ses espaces du bord (`_fragment` les remet).
            for key, value in {source: target, source.strip(): target.strip()}.items():
                if not HOLE.search(key):
                    self.exact.setdefault(key, value)
                elif key != value:
                    phrases.append(Phrase(key, value))
        self.phrases = sorted(phrases, key=lambda p: -p.weight)

    def find(self, text: str) -> str | tuple[Phrase, list[str]] | None:
        if (hit := self.exact.get(text)) is not None:
            return hit
        for phrase in self.phrases:
            if (values := phrase.match(text)) is not None:
                return phrase, values
        return None


def parse_errors(raw: Any, *, source: str) -> dict[str, str]:
    """Le catalogue `errors/<langue>.yaml` : phrase → traduction. Une faute est une erreur de CHARGEMENT, comme pour les libellés."""
    if not isinstance(raw, Mapping):
        raise InvalidDefinition(f"{source} : un catalogue d'erreurs est un dictionnaire phrase → traduction")
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip() or len(k) > MAX_TEXT or len(v) > MAX_TEXT:
            raise InvalidDefinition(f"{source} : {k!r} → {v!r} — deux textes non vides d'au plus {MAX_TEXT} caractères")
        try:
            Phrase(k, v)
        except ValueError as e:
            raise InvalidDefinition(f"{source} : {k!r} : {e}") from None
    return dict(raw)


def read_errors(path: Path) -> dict[str, str]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise InvalidDefinition(f"{path} : YAML invalide ({e})") from None
    return parse_errors(raw or {}, source=str(path))


def translate(book: Phrasebook | None, text: str, label: Callable[[str], str | None], depth: int = 0) -> str | None:
    """La traduction de `text`, UNE phrase, ou None s'il n'en a pas. `label` traduit un libellé de type ou de champ."""
    if book is None or not text.strip() or len(text) > MAX_MESSAGE or depth > MAX_DEPTH:
        return None
    found, capital = book.find(text), False
    if found is None and text[:1].isupper():  # « Les taxes » en tête d'une phrase, « les taxes » au catalogue
        found, capital = book.find(text[:1].lower() + text[1:]), True
    if found is None and text.endswith("."):  # le point que le code ajoute à la phrase
        return None if (said := translate(book, text[:-1], label, depth + 1)) is None else f"{said}."
    if found is None:
        return None
    if isinstance(found, str):
        out = found
    else:
        phrase, values = found
        values = phrase.resplit(values, lambda t: label(t) or book.exact.get(t))
        out = "".join(
            part if isinstance(part, str) else _fragment(book, values[part[0]], label, depth + 1) if part[1] else values[part[0]]
            for part in phrase.parts
        )
    return out[:1].upper() + out[1:] if capital else out


def _join(separator: str, pieces: list[str]) -> str:
    return separator.replace(" ;", ";").replace(" :", ":").join(pieces)


def say(book: Phrasebook | None, text: str, label: Callable[[str], str | None], depth: int = 0) -> str:
    """Le message entier : une phrase, ou plusieurs que le code a jointes. Ce qui n'a pas de traduction reste tel quel."""
    if book is None or len(text) > MAX_MESSAGE or depth > MAX_DEPTH * 2 or any(text.count(j) > MAX_PIECES for j in JOINTS):
        return text
    # Une jointure d'abord : « Compte « A » introuvable ; Compte « B » introuvable » ressemble à UNE phrase, avec un drôle de nom. Mais une
    # phrase contient parfois « ; » : elle passe avant si l'un des morceaux, seul, ne dit rien.
    if (hit := book.exact.get(text)) is not None:
        return hit
    whole: str | None = None
    for separator in JOINTS:
        if separator in text:
            pieces = text.split(separator)
            spoken = [say(book, piece, label, depth + 1) for piece in pieces]
            if all(a != b or not a.strip() for a, b in zip(spoken, pieces)):
                return _join(separator, spoken)
            whole = translate(book, text, label)
            return whole if whole is not None else text if spoken == pieces else _join(separator, spoken)
    if (whole := translate(book, text, label)) is not None:
        return whole
    for mark in ("  - ", "- "):  # une ligne d'une liste de fautes
        if text.startswith(mark):
            return mark + say(book, text[len(mark):], label, depth + 1)
    head, colon, tail = text.partition(" : ") if " : " in text else text.partition(": ")
    if colon and (said := say(book, tail, label, depth + 1)) != tail:  # « Burkina Faso : ce qui reste à faire », « fields.3: la faute »
        return f"{translate(book, head, label) or label(head) or head}: {said}"
    return text


def _fragment(book: Phrasebook, text: str, label: Callable[[str], str | None], depth: int) -> str:
    """Un trou `{n:t}`. Le libellé AVANT les phrases : « Compte : Client » est un nom, pas une phrase à trous."""
    bare = text.strip()
    if not bare or depth > MAX_DEPTH + 2 or any(bare.count(j) > MAX_PIECES for j in LISTED):
        return text

    def inner(piece: str) -> str:
        return _fragment(book, piece, label, depth + 1)

    hit = book.exact.get(bare) or label(bare)
    if hit is None:
        for separator in JOINTS:
            if separator in bare:
                pieces = bare.split(separator)
                spoken = [inner(p) for p in pieces]
                if all(a != b for a, b in zip(spoken, pieces)):
                    hit = _join(separator, spoken)
                break
    hit = hit or translate(book, bare, label, depth)
    for opening, closing, left, right in QUOTES:
        if hit is None and bare.startswith(opening) and bare.endswith(closing) and closing not in bare[len(opening):-len(closing)]:
            hit = left + inner(bare[len(opening):-len(closing)]) + right
    for separator in LISTED:
        if hit is None and separator in bare:
            spoken = [inner(piece) for piece in bare.split(separator)]
            if spoken != bare.split(separator) or separator not in (" ou ", " et "):
                hit = _join(book.exact.get(separator, separator), spoken)
    if hit is None and " " in bare:  # « Facture de vente FA-1 », « Facture de vente (Client) » : le libellé, puis ce qui le suit
        words = bare.split(" ")
        for n in range(min(len(words) - 1, MAX_LABEL_WORDS), 0, -1):
            if (known := label(" ".join(words[:n]))) is not None:
                rest = " ".join(words[n:])
                hit = f"{known} {inner(rest) if rest.startswith('(') else rest}"
                break
    return text if hit is None else text.replace(bare, hit, 1)


# ── À la porte ────────────────────────────────────────────────────


def localize_detail(translations: Translations, lang: str | None, detail: Any) -> Any:
    """Le `detail` d'une erreur, ou le résultat d'un document dans un lot : ses `msg` / `message`, et ceux de ses `details`."""
    if isinstance(detail, str):
        return translations.error(lang, detail)
    if isinstance(detail, list):
        return [localize_detail(translations, lang, d) if isinstance(d, Mapping) else d for d in detail]
    if not isinstance(detail, Mapping):
        return detail
    out = dict(detail)
    for key in ("msg", "message"):
        if isinstance(out.get(key), str):
            out[key] = translations.error(lang, out[key])
    if isinstance(out.get("details"), list):
        out["details"] = localize_detail(translations, lang, out["details"])
    return out


def localized_errors(translations: Translations) -> Callable[[Request], AsyncIterator[None]]:
    """La dépendance FastAPI à poser sur un routeur : ce qu'une de ses routes refuse part dans la langue de la requête."""
    from xcore_doctype.features.translations import parse_language

    async def dep(request: Request) -> AsyncIterator[None]:
        try:
            yield
        except HTTPException as e:
            lang = parse_language(request.headers.get("accept-language"))
            raise HTTPException(e.status_code, detail=localize_detail(translations, lang, e.detail), headers=e.headers) from e

    return dep
