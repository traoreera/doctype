"""Retoucher un YAML de l'opérateur sans le réécrire : ses commentaires, son ordre et sa mise en forme restent (process/mise-a-jour.md §2).

PyYAML ne sait pas réécrire un fichier avec ses commentaires, mais il dit où COMMENCE et FINIT chaque valeur. On insère donc du texte à ces
endroits, et chaque retouche se vérifie : le fichier relu doit donner exactement ce qu'on voulait. Sinon `YamlEditError`, et rien ne change.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Sequence

import yaml


class YamlEditError(Exception):
    """La retouche n'a pas donné le résultat voulu (une mise en forme inattendue) : à faire à la main."""


def _flow(value: Any) -> str:
    """Une valeur sur une ligne. Du JSON, sauf les mots simples, qui se lisent mieux sans guillemets."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k}: {_flow(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_flow(v) for v in value) + "]"
    if isinstance(value, str) and value and value.replace("_", "a").replace("-", "a").isalnum() and yaml.safe_load(value) == value:
        return value
    return json.dumps(value, ensure_ascii=False)


def _end(node: yaml.Node) -> int:
    """Où finit vraiment une valeur : la marque de fin d'un bloc tombe APRÈS les commentaires et les lignes vides qui le suivent."""
    if isinstance(node, yaml.ScalarNode) or getattr(node, "flow_style", False) or not node.value:
        return node.end_mark.index
    last = node.value[-1]
    return _end(last[1] if isinstance(last, tuple) else last)


class YamlText:
    """Le texte et ce qu'il veut dire, tenus ensemble. Un chemin est une suite de clés ; un entier désigne un élément de liste."""

    def __init__(self, text: str) -> None:
        self.text, self.data = text, yaml.safe_load(text) or {}
        if not isinstance(self.data, dict):
            raise YamlEditError("la racine n'est pas un objet")

    # ── Les trois gestes ─────────────────────────────────────
    def set(self, path: Sequence[Any], value: Any) -> None:
        """Change la valeur d'une clé, ou l'ajoute à la fin de son objet."""
        *home, key = path
        parent = self._data_at(home)
        if key in parent:
            node = self._node(path)
            self._apply(node.start_mark.index, _end(node), _flow(value), path, value)
        else:
            self._add(home, key, value)

    def append(self, path: Sequence[Any], value: Any) -> None:
        """Ajoute un élément à une liste, écrite `[a, b]` ou en lignes `- a`."""
        node = self._node(path)
        if not isinstance(node, yaml.SequenceNode):
            raise YamlEditError(f"{path} n'est pas une liste")
        wanted = [*self._data_at(path), value]
        if node.flow_style:
            at = _end(node.value[-1]) if node.value else node.start_mark.index + 1
            self._apply(at, at, (", " if node.value else "") + _flow(value), path, wanted)
            return
        at = self._line_after(_end(node.value[-1]))
        self._apply(at, at, f"{' ' * node.start_mark.column}- {_flow(value)}\n", path, wanted)

    # ── Coulisses ────────────────────────────────────────────
    def _add(self, home: Sequence[Any], key: str, value: Any) -> None:
        node = self._node(home) if home else yaml.compose(self.text, Loader=yaml.SafeLoader)
        if not isinstance(node, yaml.MappingNode) or not node.value:
            raise YamlEditError(f"{list(home)} n'est pas un objet rempli")
        if node.flow_style:
            at = _end(node)
            at = self.text.rindex("}", 0, at)
            self._apply(at, at, f", {key}: {_flow(value)} ", [*home, key], value)
            return
        at = self._line_after(_end(node))
        self._apply(at, at, f"{' ' * node.value[0][0].start_mark.column}{key}: {_flow(value)}\n", [*home, key], value)

    def _line_after(self, index: int) -> int:
        """Le début de la ligne qui suit `index`. Un texte sur plusieurs lignes (`|`) finit déjà au début de la suivante."""
        if index and self.text[index - 1] == "\n":
            return index
        found = self.text.find("\n", index)
        if found < 0:
            self.text += "\n"
            return len(self.text)
        return found + 1

    def _apply(self, start: int, end: int, piece: str, path: Sequence[Any], value: Any) -> None:
        wanted = copy.deepcopy(self.data)
        home = wanted
        for step in path[:-1]:
            home = home[step]
        home[path[-1]] = value
        text = self.text[:start] + piece + self.text[end:]
        try:
            got = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise YamlEditError(str(error)) from error
        if got != wanted:
            raise YamlEditError(f"la retouche de {'.'.join(map(str, path))} ne donne pas le résultat voulu")
        self.text, self.data = text, wanted

    def _data_at(self, path: Sequence[Any]) -> Any:
        found: Any = self.data
        for step in path:
            try:
                found = found[step]
            except (KeyError, IndexError, TypeError):
                raise YamlEditError(f"{'.'.join(map(str, path))} est absent") from None
        return found

    def _node(self, path: Sequence[Any]) -> yaml.Node:
        node = yaml.compose(self.text, Loader=yaml.SafeLoader)
        for step in path:
            if isinstance(node, yaml.MappingNode):
                node = next((v for k, v in node.value if k.value == str(step)), None)
            elif isinstance(node, yaml.SequenceNode) and isinstance(step, int):
                node = node.value[step] if step < len(node.value) else None
            else:
                node = None
            if node is None:
                raise YamlEditError(f"{'.'.join(map(str, path))} est absent")
        return node
