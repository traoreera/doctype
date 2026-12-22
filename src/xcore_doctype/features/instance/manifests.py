"""Compléter les fichiers que l'opérateur a gardés d'une version précédente (process/mise-a-jour.md §2).

`install` ne réécrit jamais un manifeste : il porte les réglages de l'opérateur. Mais une version nouvelle demande parfois une ligne de plus, et
sans elle une fonction reste fermée sans rien dire. Ici on AJOUTE ce qui manque, et rien d'autre : une valeur que l'opérateur a écrite ne change
pas, seules la version et la borne d'xcore, qui appartiennent au paquet, sont mises à jour.

Chaque ajout se note (`.xcore-doctype.json` dans le dossier des plugins) et ne se refait pas : une ligne retirée exprès après coup reste retirée.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

import yaml

from xcore_doctype import PLATFORM_PLUGINS, __version__, platform_plugins_dir, plugin_dir

from .findings import Finding, load_yaml, main_database
from .snapshot import RECORD
from .yamledit import YamlEditError, YamlText

ENGINE = "xcore-doctype"
# Ce que chaque plugin de la plateforme demande à l'annuaire d'xauth : il doit y être nommé pour être écouté.
ASKS_AUTH = (ENGINE, "xpulse", "xflow", "xlicense")
# Les listes du paquet dont chaque élément nouveau s'ajoute (les autres listes sont un choix de l'opérateur).
GROWING = {"xlicense": (("config", "excluded_prefixes"),)}
SQLITE_WAIT = 60  # secondes : un enregistrement attend son tour au lieu d'échouer après 5 (process/index-declares.md §3)


class _File:
    """Un fichier à compléter : ses retouches se cumulent en mémoire, et s'écrivent d'un coup, ou pas du tout."""

    def __init__(self, path: Path, done: set[str]) -> None:
        self.path, self._done, self.out = path, done, []
        self.name = f"{path.parent.name}/{path.name}" if path.name == "plugin.yaml" else path.name
        self.yaml = YamlText(path.read_text(encoding="utf-8"))
        self._before = self.yaml.text

    @property
    def data(self) -> dict[str, Any]:
        return self.yaml.data

    def add(self, said: str, edit: Callable[[YamlText], None], *, once: bool = True) -> None:
        mark = f"{self.name}: {said}"
        if once and mark in self._done:
            return
        try:
            edit(self.yaml)
        except YamlEditError as error:
            self.out.append(Finding("warn", f"{self.name} : à ajouter à la main, {said} ({error})"))
            return
        if once:
            self._done.add(mark)
        self.out.append(Finding("ok", f"{self.name} : {said}"))

    def write(self) -> None:
        if self.yaml.text == self._before:
            return
        beside = self.path.with_name(self.path.name + ".nouveau")
        beside.write_text(self.yaml.text, encoding="utf-8")
        os.chmod(beside, self.path.stat().st_mode & 0o777)
        beside.replace(self.path)


def complete(app_dir: Path, config_path: Path | None) -> list[Finding]:
    """Complète les manifestes installés et `integration.yaml`. Rend chaque ligne ajoutée, et ce qui reste à faire à la main."""
    done = _noted(app_dir)
    packaged = {ENGINE: plugin_dir()} | {name: platform_plugins_dir() / name for name in PLATFORM_PLUGINS}
    out: list[Finding] = []

    def through(path: Path, work: Callable[[_File], None]) -> None:
        if not path.is_file():
            return
        try:
            file = _File(path, done)
            work(file)
            file.write()
            out.extend(file.out)
        except (OSError, ValueError, yaml.YAMLError, YamlEditError) as error:
            out.append(Finding("error", f"{path} illisible, laissé tel quel : {error}"))

    for name, home in packaged.items():
        through(app_dir / name / "plugin.yaml", lambda file, name=name, home=home: _follow(file, name, load_yaml(home / "plugin.yaml")))
    callers = [name for name in ASKS_AUTH if (app_dir / name).is_dir()]
    through(app_dir / "auth" / "plugin.yaml", lambda file: _let_ask(file, callers))
    if config_path is not None:
        engine = app_dir / ENGINE / "plugin.yaml"
        through(config_path, lambda file: _host(file, load_yaml(engine) if engine.is_file() else {}))
    note(app_dir, done)
    return out


def _noted(app_dir: Path) -> set[str]:
    try:
        return set(json.loads((app_dir / RECORD).read_text(encoding="utf-8")).get("done", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


def note(app_dir: Path, done: set[str] | None = None) -> None:
    """Note la version qui vient de poser les plugins, et les ajouts déjà faits (ceux d'avant, si `done` n'est pas donné)."""
    kept = sorted(_noted(app_dir) if done is None else done)
    (app_dir / RECORD).write_text(json.dumps({"version": __version__, "done": kept}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _follow(file: _File, name: str, shipped: dict[str, Any]) -> None:
    """Un manifeste livré par le paquet : ses versions suivent, ce qu'il gagne s'ajoute. Le bloc `doctype:` est à l'opérateur, on n'y touche pas."""
    for key in ("version", "framework_version"):
        if key in shipped and file.data.get(key) != shipped[key]:
            file.add(f"{key} passe à {shipped[key]}", lambda y, key=key: y.set([key], shipped[key]), once=False)
    for key, value in shipped.items():
        if key not in file.data and key != "doctype":
            file.add(f"{key}: {_short(value)}", lambda y, key=key, value=value: y.set([key], value))
    _by_name(file, ("permissions",), "resource", shipped)
    _by_name(file, ("rbac", "grants"), "name", shipped)
    for path in GROWING.get(name, ()):
        for item in _at(shipped, path) or []:
            if isinstance(mine := _at(file.data, path), list) and item not in mine:
                file.add(f"{'.'.join(path)} reçoit {item}", lambda y, path=path, item=item: y.append(path, item))


def _by_name(file: _File, path: tuple[str, ...], key: str, shipped: dict[str, Any]) -> None:
    """Une liste d'objets nommés : un objet nouveau s'ajoute, un objet connu reçoit les clés qu'il n'a pas."""
    mine, theirs = _at(file.data, path), _at(shipped, path)
    if not isinstance(mine, list) or not isinstance(theirs, list):
        return
    where = {entry.get(key): i for i, entry in enumerate(mine) if isinstance(entry, dict)}
    for entry in theirs:
        named = entry.get(key)
        if named not in where:
            file.add(f"{'.'.join(path)} reçoit {named}", lambda y, entry=entry: y.append(path, entry))
            continue
        i = where[named]
        for k, v in entry.items():
            if k not in mine[i]:
                file.add(f"{named} reçoit {k}: {_short(v)}", lambda y, i=i, k=k, v=v: y.set([*path, i, k], v))


def _let_ask(file: _File, callers: list[str]) -> None:
    listed = file.data.get("allowed_callers")
    if isinstance(listed, list) and "*" not in listed:
        for name in callers:
            if name not in listed:
                file.add(f"allowed_callers reçoit {name}", lambda y, name=name: y.append(["allowed_callers"], name))


def _host(file: _File, engine: dict[str, Any]) -> None:
    from xcore_doctype.features.mount import public_paths

    tenancy = file.data.get("tenancy")
    if isinstance(tenancy, dict) and tenancy.get("enabled"):
        claim = str((engine.get("doctype") or {}).get("tenant_claim") or "tenant_id")
        if not tenancy.get("tenant_claim"):
            file.add(f"tenancy.tenant_claim: {claim}", lambda y: y.set(["tenancy", "tenant_claim"], claim))
        listed = tenancy.get("public_paths")
        if not isinstance(listed, list):
            file.add("tenancy.public_paths", lambda y: y.set(["tenancy", "public_paths"], list(public_paths())))
        else:
            for path in public_paths():
                if path not in listed:
                    file.add(f"tenancy.public_paths reçoit {path}", lambda y, path=path: y.append(["tenancy", "public_paths"], path))
    key, base = main_database(file.data)
    if str(base.get("url", "")).startswith("sqlite") and "timeout" not in (base.get("connect_args") or {}):
        path = ["services", "databases", key, "connect_args"]
        file.add(f"SQLite attend son tour {SQLITE_WAIT} s pour écrire",
                 lambda y: y.set([*path, "timeout"], SQLITE_WAIT) if base.get("connect_args") else y.set(path, {"timeout": SQLITE_WAIT}))


def _at(data: Any, path: tuple[str, ...]) -> Any:
    for step in path:
        data = data.get(step) if isinstance(data, dict) else None
    return data


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "…"
