"""Ce qu'il manque à une langue : les textes qu'un plugin AFFICHE et qu'aucun catalogue ne traduit (`xcore-doctype i18n`).

Un texte absent d'un catalogue n'est jamais une erreur au chargement (il s'affiche tel quel, `translations.py`) : sans cette liste, on ne
le découvre qu'en tombant dessus à l'écran. Les textes collectés sont EXACTEMENT ceux que `localize_*` traduit. La langue source n'est
pas déclarée : un texte identique dans les deux langues se dit en l'écrivant dans le catalogue (`Code: Code`).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.features.error_texts import HOLE, MAX_TEXT, read_errors
from xcore_doctype.features.translations import Translations

SURFACES = ("doctypes", "extends", "workspaces")


def _strings(node: Any, *keys: str) -> Iterator[str]:
    if isinstance(node, Mapping):
        yield from (node[k] for k in keys if isinstance(node.get(k), str) and node[k].strip())


def _maps(node: Any, key: str) -> list[Any]:
    value = node.get(key) if isinstance(node, Mapping) else None
    return value if isinstance(value, list) else []


def doctype_texts(raw: Any) -> Iterator[str]:
    """Un type, ou l'extension d'un type (D26) : ses champs s'affichent dans la fiche qu'elle étend."""
    yield from _strings(raw, "label", "description")
    for f in _maps(raw, "fields"):
        yield from _strings(f, "label", "description")
        if isinstance(f, Mapping) and f.get("fieldtype") == "Select":
            yield from (str(o) for o in _maps(f, "options") if str(o).strip())
    for section in _maps(raw, "layout"):
        yield from _strings(section, "tab", "section")
    flow = raw.get("workflow") if isinstance(raw, Mapping) else None
    for state in _maps(flow, "states"):
        yield from _strings(state, "name")
    for transition in _maps(flow, "transitions"):
        yield from _strings(transition, "action")


def workspace_texts(raw: Any) -> Iterator[tuple[str | None, str]]:
    """Les textes d'un espace, avec le type que cite leur bloc (le contexte dans lequel le moteur les traduit)."""
    for text in _strings(raw, "label", "description"):
        yield None, text
    for block in _maps(raw, "blocks"):
        for text in _strings(block, "label", "text", "title"):
            yield block.get("doctype"), text


def _texts(home: Path) -> Iterator[tuple[str | None, str]]:
    for surface in SURFACES:
        for path in sorted((home / surface).rglob("*.yaml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                raise InvalidDefinition(f"{path} : YAML invalide ({e})") from None
            if surface == "workspaces":
                yield from workspace_texts(raw)
            elif isinstance(raw, Mapping):
                doctype = raw.get("doctype") if surface == "extends" else raw.get("name")
                yield from ((doctype, text) for text in doctype_texts(raw))


def missing(homes: Sequence[Path], lang: str, extra: Sequence[Path] = ()) -> dict[Path, list[str]]:
    """Par dossier de plugin, les textes sans traduction en `lang`. Les catalogues de TOUS les dossiers (et de `extra`) se réunissent,
    comme sur un hôte : un texte traduit par l'un vaut pour les autres."""
    catalogs = Translations()
    for i, directory in enumerate([*(h / "translations" for h in homes), *extra]):
        catalogs.load_dir(f"{i:04}", directory)
    messages, context = catalogs.catalog(lang)
    out: dict[Path, list[str]] = {}
    for home in homes:
        lost = (text for doctype, text in _texts(home) if text not in messages and f"{doctype}|{text}" not in context)
        out[home] = list(dict.fromkeys(lost))  # une fois chacun, dans l'ordre des fichiers
    return out


def stub(texts: Sequence[str], *, errors: bool = False) -> str:
    """Un catalogue à compléter : chaque texte en face de lui-même."""
    entries = {t: t for t in texts}
    return yaml.safe_dump(entries if errors else {"messages": entries}, allow_unicode=True, sort_keys=False, width=10_000)


# ── Les messages d'erreur ─────────────────────────────────────────
# Lus dans le CODE : `error_texts.py` traduit la phrase finie, sa clé est celle que l'on retrouve ici. Une phrase est un texte français
# (un accent, un mot que l'anglais n'écrit pas ainsi), ou tout texte qu'un `raise` ou une clé `msg` / `message` / `reason` porte.

FRENCH = re.compile(
    r"[àâçéèêëîïôùûœÀÂÇÉÈÊÎÔÙŒ«»]|\b(?:[ldnj]|qu)['’]\w|\b(?:le|la|les|un|une|des|du|de|au|aux|dans|pour|par|sur|avec|sans|est|sont|son|sa|ses|cette|ce|qui|que|et|ou|pas|"
    r"doit|aucune?|sous|jours?|lignes?|inconnue?|interdite?|invalide|attendue?s?|absente?|champs?|habillage|gabarit|bonjour|connexion|brouillon|soumise?|retard)\b",
    re.IGNORECASE,
)
CSS = re.compile(r"[a-z-]+:[^;{} ]+;[a-z-]+:")  # une feuille de style
SAID = {"msg", "message", "reason", "hint", "why"}
# Ce que personne ne lit à l'écran : le démarrage refusé, un défaut de programmation, le journal, l'aide d'une commande.
SILENT_RAISES = {"ConfigurationError", "RuntimeError", "AssertionError", "NotImplementedError", "SystemExit", "TypeError", "HookRegistrationError"}
LOG_CALLS = {"debug", "info", "warning", "error", "exception", "critical", "log", "print", "add_argument", "add_parser", "ArgumentParser", "getLogger", "get_logger", "compile"}


def _called(node: ast.Call) -> str:
    return getattr(node.func, "id", getattr(node.func, "attr", ""))


def _template(node: ast.expr) -> str | None:
    """La phrase à trous d'une expression de texte : une constante, une f-string, ou leur somme. Deux valeurs qui se suivent font un trou."""
    parts: list[str | None] = []

    def walk(n: ast.expr) -> bool:
        if isinstance(n, ast.Constant):
            parts.append(str(n.value))
            return isinstance(n.value, str)
        if isinstance(n, ast.JoinedStr):
            return all([walk(v) if isinstance(v, ast.Constant) else parts.append(None) is None for v in n.values])
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            return any([walk(n.left), walk(n.right)])
        parts.append(None)
        return False

    if not walk(node):
        return None
    out, holes = "", 0
    for i, part in enumerate(parts):
        if part is not None:
            out += part
        elif i == 0 or parts[i - 1] is not None:
            holes += 1
            out += f"{{{holes}}}"
    return out


class _Messages(ast.NodeVisitor):
    def __init__(self) -> None:
        self.found: dict[str, int] = {}
        self.said = 0  # dans un `raise`, ou la valeur d'un `msg` : un seul mot suffit (« Obligatoire »)

    def _keep(self, node: ast.expr) -> bool:
        text = _template(node)
        fixed = HOLE.sub("", text) if text is not None else ""
        if CSS.search(fixed):
            return True
        words = re.findall(r"[^\W\d_]{2,}", fixed)
        sentence = bool(words) and (" " in fixed.strip() or HOLE.search(text or "")) and FRENCH.search(fixed)
        if text is not None and (sentence or (self.said and words and (" " in text.strip() or text[:1].isupper()))):
            self.found.setdefault(text, node.lineno)
        return text is not None

    def visit_Expr(self, node: ast.Expr) -> None:
        if not isinstance(node.value, ast.Constant):  # une docstring
            self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:
        if isinstance(node.exc, ast.Call):
            if _called(node.exc) in SILENT_RAISES:
                return
            self.said += 1
            self.generic_visit(node)
            self.said -= 1

    def visit_Call(self, node: ast.Call) -> None:
        if _called(node) in LOG_CALLS:
            return
        self.visit(node.func)
        for arg in node.args:
            self.visit(arg)
        for kw in node.keywords:
            self._spoken(kw.arg, kw.value)

    def visit_Dict(self, node: ast.Dict) -> None:
        for key, value in zip(node.keys, node.values, strict=True):
            self._spoken(key.value if isinstance(key, ast.Constant) else None, value)

    def _spoken(self, key: object, value: ast.expr) -> None:
        self.said += (said := key in SAID)
        self.visit(value)
        self.said -= said

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self.visit(node.value)  # `row["état"]` : une clé, pas une phrase

    def visit_Compare(self, node: ast.Compare) -> None:
        return  # une valeur comparée

    def visit_Constant(self, node: ast.Constant) -> None:
        self._keep(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if self._keep(node):
            self._inside(node)
        else:  # un calcul, `"…" % valeur` : chaque morceau pour lui-même
            self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._keep(node)
        self._inside(node)

    def _inside(self, node: ast.AST) -> None:
        """Les morceaux insérés sont des phrases à part (`{"une" if … else "aucune"}`) ; leurs textes fixes sont déjà dans la clé."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FormattedValue):
                self.visit(child.value)
            elif isinstance(child, (ast.BinOp, ast.JoinedStr)) and _template(child) is not None:
                self._inside(child)
            elif not isinstance(child, (ast.Constant, ast.operator)):
                self.visit(child)


def messages_of(source: str) -> dict[str, int]:
    """Les phrases d'un fichier Python (à trous), avec la ligne de leur première apparition."""
    seen = _Messages()
    seen.visit(ast.parse(source))
    return seen.found


def missing_errors(sources: Sequence[Path], lang: str, catalogs: Sequence[Path]) -> dict[Path, dict[str, int]]:
    """Par fichier Python, les phrases sans entrée dans `<catalogue>/errors/<lang>.yaml`. Une phrase que personne ne lit à l'écran s'y écrit
    en face d'elle-même."""
    known: set[str] = set()
    for directory in catalogs:
        if (path := directory / "errors" / f"{lang}.yaml").is_file():
            known |= set(read_errors(path))
    out: dict[Path, dict[str, int]] = {}
    for source in sources:
        for path in [source] if source.is_file() else sorted(source.rglob("*.py")):
            lost = {t: line for t, line in messages_of(path.read_text(encoding="utf-8")).items() if t not in known and len(t) <= MAX_TEXT}
            if lost:
                out[path] = lost
    return out
