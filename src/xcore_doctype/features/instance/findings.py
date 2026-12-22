"""Ce que la ligne de commande dit de ce qu'elle a fait et trouvé."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

Level = Literal["ok", "warn", "error"]
_MARK = {"ok": "✔", "warn": "⚠", "error": "✖"}


@dataclass(frozen=True, slots=True)
class Finding:
    level: Level
    message: str

    def __str__(self) -> str:
        return f"{_MARK[self.level]} {self.message}"


class InstanceError(Exception):
    """Une opération sur l'instance n'a pas pu se faire ; le message dit quoi, et ce qui a été laissé en l'état."""


def load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("la racine doit être un objet")
    return data


def main_database(config: dict) -> tuple[str, dict]:
    """La base qu'xcore donne aux plugins sous le nom `db` : celle nommée `db`, sinon la première déclarée (`services/database/manager.py`)."""
    bases = (config.get("services") or {}).get("databases") or {}
    key = next((k for k in ("db", *bases) if k in bases), "default")
    return key, bases.get(key) or {}
