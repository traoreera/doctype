"""Ce qu'il manque à une langue : les textes qu'un plugin AFFICHE et qu'aucun catalogue ne traduit (`xcore-doctype i18n`).

Un texte absent d'un catalogue n'est jamais une erreur au chargement (il s'affiche tel quel, `translations.py`) : sans cette liste, on ne
le découvre qu'en tombant dessus à l'écran. Les textes collectés sont EXACTEMENT ceux que `localize_*` traduit. La langue source n'est
pas déclarée : un texte identique dans les deux langues se dit en l'écrivant dans le catalogue (`Code: Code`).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from xcore_doctype.core.errors import InvalidDefinition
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


def stub(texts: Sequence[str]) -> str:
    """Un catalogue à compléter : chaque texte en face de lui-même."""
    return yaml.safe_dump({"messages": {t: t for t in texts}}, allow_unicode=True, sort_keys=False, width=10_000)
