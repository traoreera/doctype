"""La sauvegarde de nuit de l'instance, faite par le serveur lui-même (process/mise-a-jour.md §1 bis).

Chaque jour à l'heure dite, `snapshot.take` dans un fil, serveur en marche. Une machine éteinte à cette heure se rattrape au démarrage : la
période due est « la dernière fois que l'heure est passée », comme pour les tâches récurrentes (`jobs.py`). Les copies de nuit au-delà de `keep`
partent ; celles faites à la main ou par une mise à jour, jamais.

L'état (dernière réussite, dernier échec et sa raison) s'écrit dans `etat.json` et se lit à l'écran : une sauvegarde qui échoue en silence est
pire que pas de sauvegarde, on croit en avoir une.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Callable, Mapping

from xcore_doctype.core.errors import ConfigurationError

from . import snapshot
from .findings import load_yaml

STATE = "etat.json"
CALM = 120.0  # secondes après le démarrage : ne pas s'ajouter à ce que les plugins font en arrivant
LOOK = 900.0  # on relit l'heure au plus tard tous les quarts d'heure : une machine mise en veille ne compte pas le temps qui passe
AGAIN = 3600.0
MAX_TRIES = 5  # essais par jour : un disque plein ne se vide pas parce qu'on insiste
STALE = 2 * 3600.0


@dataclass(frozen=True, slots=True)
class NightlySettings:
    at: str = "02:30"
    keep: int = 7
    to: str | None = None
    copy_to: str | None = None

    @classmethod
    def read(cls, raw: Any) -> NightlySettings | None:
        """Le bloc `doctype.nightly_backup` ; absent ou `false` : pas de sauvegarde de nuit."""
        if raw is None or raw is False:
            return None
        if raw is True:
            return cls()
        if not isinstance(raw, Mapping) or set(raw) - {"at", "keep", "to", "copy_to"}:
            raise ConfigurationError("doctype.nightly_backup : attendu { at: \"02:30\", keep: 7, to: dossier, copy_to: autre dossier }")
        found = cls(**raw)
        if not isinstance(found.at, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", found.at):
            raise ConfigurationError("doctype.nightly_backup.at doit être une heure entre guillemets, comme \"02:30\"")
        if not isinstance(found.keep, int) or isinstance(found.keep, bool) or found.keep < 1:
            raise ConfigurationError("doctype.nightly_backup.keep doit être un entier d'au moins 1")
        if any(v is not None and not isinstance(v, str) for v in (found.to, found.copy_to)):
            raise ConfigurationError("doctype.nightly_backup.to et copy_to doivent être des chemins")
        return found


class Nightly:
    def __init__(self, root: Path, settings: NightlySettings, *, timezone: tzinfo = UTC, logger: Any = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._root, self._settings, self._tz, self._log = root.resolve(), settings, timezone, logger
        self._clock = clock or (lambda: datetime.now(UTC))
        self.home = (self._root / (settings.to or snapshot.SNAPSHOTS)).resolve()
        self._task: asyncio.Task[None] | None = None

    # ── Le cycle de vie ──────────────────────────────────────
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait([self._task])

    async def _run(self) -> None:
        await asyncio.sleep(CALM)
        while True:
            wait = min(LOOK, max(1.0, (self.next() - self._clock()).total_seconds()))
            if self.due():
                await asyncio.to_thread(self.make)
            await asyncio.sleep(wait)

    # ── L'heure ──────────────────────────────────────────────
    def period(self) -> str:
        """Le jour de la dernière fois que l'heure est passée."""
        now = self._clock().astimezone(self._tz)
        today = now.strftime("%H:%M") >= self._settings.at
        return (now if today else now - timedelta(days=1)).date().isoformat()

    def next(self) -> datetime:
        now = self._clock().astimezone(self._tz)
        hour, minute = map(int, self._settings.at.split(":"))
        found = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return (found if found > now else found + timedelta(days=1)).astimezone(UTC)

    def due(self) -> bool:
        state = self.state()
        if state.get("period") == self.period():
            return False
        failed = state.get("failure") or {}
        if failed.get("period") != self.period():
            return True
        since = self._clock() - datetime.fromisoformat(failed["date"])
        return failed["tries"] < MAX_TRIES and since.total_seconds() >= AGAIN

    # ── La copie ─────────────────────────────────────────────
    def make(self) -> bool:
        """Fait la sauvegarde due, si aucun autre processus de cette machine ne la fait déjà. Ne lève jamais : l'échec s'enregistre."""
        period = self.period()
        lock = self.home / f".nuit-{period}"
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            if not self._take_lock(lock):
                return False
        except OSError as error:
            self._failed(period, error)
            return False
        try:
            if self.state().get("period") == period:
                return False  # un autre processus vient de finir
            self._sweep(self.home)
            config = self._root / "integration.yaml"
            if not config.is_file():
                raise FileNotFoundError(f"integration.yaml est introuvable dans {self._root}, le dossier où le serveur est lancé")
            plugins = self._root / str((load_yaml(config).get("plugins") or {}).get("directory") or "app")
            dest, _ = snapshot.take(plugins, config, self.home, why="nightly")
            state = {"period": period, "date": self._now(), "folder": dest.name, "size": snapshot.size_of(dest), "failure": None, "copy": self._copy(dest)}
            self._write(state)
            self._prune(self.home)
            if self._log is not None:
                self._log.info("instance backup done", folder=str(dest), size=state["size"], copy=state["copy"])
            return True
        except Exception as error:  # noqa: BLE001 - quoi qu'il arrive, le serveur continue et l'écran le dit
            self._failed(period, error)
            return False
        finally:
            lock.unlink(missing_ok=True)

    def _copy(self, dest: Path) -> dict[str, Any] | None:
        """Recopie la sauvegarde ailleurs. Son échec ne défait pas la première : il se dit à part."""
        if self._settings.copy_to is None:
            return None
        there = Path(self._settings.copy_to).expanduser()
        there = there if there.is_absolute() else self._root / there
        try:
            if not there.is_dir():  # surtout ne pas le créer : un disque débranché ferait écrire à côté, sur celui qu'on veut doubler
                raise FileNotFoundError(f"{there} est introuvable : disque débranché, ou dossier à créer ?")
            self._sweep(there)
            snapshot.duplicate(dest, there)
            self._prune(there)
            return {"to": str(there), "ok": True}
        except Exception as error:  # noqa: BLE001
            if self._log is not None:
                self._log.error("instance backup not copied elsewhere", to=str(there), error=repr(error))
            return {"to": str(there), "ok": False, "error": str(error)}

    def _prune(self, home: Path) -> None:
        nights = [d for d in sorted(home.iterdir()) if d.is_dir() and snapshot.why(d) == "nightly"]
        for old in nights[: -self._settings.keep]:
            shutil.rmtree(old, ignore_errors=True)

    @staticmethod
    def _sweep(home: Path) -> None:
        """Ce qu'un arrêt brutal a laissé à moitié."""
        for left in home.glob("*.en-cours"):
            if time.time() - left.stat().st_mtime > STALE:
                shutil.rmtree(left, ignore_errors=True)

    @staticmethod
    def _take_lock(lock: Path) -> bool:
        if lock.exists() and time.time() - lock.stat().st_mtime > STALE:
            lock.unlink(missing_ok=True)
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            return False
        return True

    # ── L'état ───────────────────────────────────────────────
    def state(self) -> dict[str, Any]:
        try:
            found = json.loads((self.home / STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def summary(self) -> dict[str, Any]:
        """Ce que l'écran montre à l'administrateur de la plateforme."""
        state = self.state()
        return {
            "at": self._settings.at, "keep": self._settings.keep, "folder": str(self.home), "next": self.next().isoformat(),
            "last": {k: state[k] for k in ("date", "folder", "size")} if state.get("date") else None,
            "copy": state.get("copy"), "failure": state.get("failure"),
        }

    def _failed(self, period: str, error: Exception) -> None:
        state = self.state()
        before = state.get("failure") or {}
        tries = before.get("tries", 0) + 1 if before.get("period") == period else 1
        state["failure"] = {"period": period, "date": self._now(), "error": str(error) or type(error).__name__, "tries": tries}
        if self._log is not None:
            self._log.error("instance backup failed", folder=str(self.home), error=repr(error))
        try:
            self._write(state)
        except OSError:
            pass  # le dossier même est inaccessible : le journal l'a dit

    def _write(self, state: dict[str, Any]) -> None:
        beside = self.home / f"{STATE}.nouveau"
        beside.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        beside.replace(self.home / STATE)

    def _now(self) -> str:
        return self._clock().astimezone(UTC).isoformat(timespec="seconds")
