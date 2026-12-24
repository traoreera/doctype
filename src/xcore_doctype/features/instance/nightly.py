"""La sauvegarde de nuit de l'instance, faite par le serveur lui-même (process/mise-a-jour.md §1 bis).

Chaque jour à l'heure dite, `snapshot.take` dans un fil, serveur en marche. Une machine éteinte à cette heure se rattrape au démarrage : la
période due est « la dernière fois que l'heure est passée », comme pour les tâches récurrentes (`jobs.py`). Les copies de nuit au-delà de `keep`
partent ; celles faites à la main ou par une mise à jour, jamais.

L'état (dernière réussite, dernier échec et sa raison) s'écrit dans `etat.json` et se lit à l'écran : une sauvegarde qui échoue en silence est
pire que pas de sauvegarde, on croit en avoir une. Et il s'écrit par e-mail (`alert_email`) : la nuit abandonnée, la sauvegarde pas recopiée,
puis la première nuit où tout est rentré dans l'ordre — sans elle, qui a reçu l'alerte ne sait jamais si elle vaut encore.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from xcore_doctype.core.errors import ConfigurationError

from . import snapshot
from .findings import load_yaml

STATE = "etat.json"
NO_MAILER = "Ce serveur n'a pas d'extension d'e-mail"
CALM = 120.0  # secondes après le démarrage : ne pas s'ajouter à ce que les plugins font en arrivant
LOOK = 900.0  # on relit l'heure au plus tard tous les quarts d'heure : une machine mise en veille ne compte pas le temps qui passe
AGAIN = 3600.0
MAX_TRIES = 5  # essais par jour : un disque plein ne se vide pas parce qu'on insiste
STALE = 2 * 3600.0
MAX_ALERT_ADDRESSES = 5
ALERTS = ("backup", "copy")  # ce qui ne va pas ; « recovered » : c'est rentré dans l'ordre
# Une adresse sans rien qui casse un en-tête : ni espace, ni retour à la ligne, ni virgule (une seule adresse par entrée).
_ADDRESS = re.compile(r"[^\s@,;<>\"]+@[^\s@,;<>\"]+\.[^\s@,;<>\"]+")


class Mailer(Protocol):
    """Ce qu'il faut pour prévenir : le facteur des règles de notification (`notification_rules.ExtensionMailer`)."""

    @property
    def unavailable(self) -> str | None: ...

    async def send(self, to: str, subject: str, body: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class NightlySettings:
    at: str = "02:30"
    keep: int = 7
    to: str | None = None
    copy_to: str | None = None
    alert_email: tuple[str, ...] = ()

    @classmethod
    def read(cls, raw: Any) -> NightlySettings | None:
        """Le bloc `doctype.nightly_backup` ; absent ou `false` : pas de sauvegarde de nuit."""
        if raw is None or raw is False:
            return None
        if raw is True:
            return cls()
        if not isinstance(raw, Mapping) or set(raw) - {"at", "keep", "to", "copy_to", "alert_email"}:
            raise ConfigurationError(
                "doctype.nightly_backup : attendu { at: \"02:30\", keep: 7, to: dossier, copy_to: autre dossier, alert_email: adresse }"
            )
        alert = raw.get("alert_email")
        alert = [alert] if isinstance(alert, str) else [] if alert is None else alert
        if not isinstance(alert, list) or len(alert) > MAX_ALERT_ADDRESSES or not all(isinstance(a, str) and _ADDRESS.fullmatch(a) for a in alert):
            raise ConfigurationError(
                f"doctype.nightly_backup.alert_email doit être une adresse e-mail, ou une liste d'au plus {MAX_ALERT_ADDRESSES} adresses"
            )
        found = cls(**{**raw, "alert_email": tuple(dict.fromkeys(alert))})
        if not isinstance(found.at, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", found.at):
            raise ConfigurationError("doctype.nightly_backup.at doit être une heure entre guillemets, comme \"02:30\"")
        if not isinstance(found.keep, int) or isinstance(found.keep, bool) or found.keep < 1:
            raise ConfigurationError("doctype.nightly_backup.keep doit être un entier d'au moins 1")
        if any(v is not None and not isinstance(v, str) for v in (found.to, found.copy_to)):
            raise ConfigurationError("doctype.nightly_backup.to et copy_to doivent être des chemins")
        return found


class Nightly:
    def __init__(self, root: Path, settings: NightlySettings, *, timezone: tzinfo = UTC, logger: Any = None,
                 clock: Callable[[], datetime] | None = None, mailer: Mailer | None = None,
                 say: Callable[[str], str] | None = None) -> None:  # fmt: skip
        self._root, self._settings, self._tz, self._log = root.resolve(), settings, timezone, logger
        self._mailer = mailer
        self._say = say or (lambda text: text)
        self._news: dict[str, Any] | None = None  # ce que CE processus vient de constater et doit dire (un seul fait la sauvegarde)
        self._unwritten: dict[str, Any] | None = None  # l'échec que le disque n'a pas pu retenir : un disque plein n'écrit pas non plus l'état
        self._told: dict[str, Any] | None = None  # l'alerte partie que le disque n'a pas pu retenir : il faudra dire aussi que c'est fini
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
                await self.tell()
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
            before = self.state()
            if before.get("period") == period:
                return False  # un autre processus vient de finir
            self._sweep(self.home)
            config = self._root / "integration.yaml"
            if not config.is_file():
                raise FileNotFoundError(f"integration.yaml est introuvable dans {self._root}, le dossier où le serveur est lancé")
            plugins = self._root / str((load_yaml(config).get("plugins") or {}).get("directory") or "app")
            dest, _ = snapshot.take(plugins, config, self.home, why="nightly")
            state = {"period": period, "date": self._now(), "folder": dest.name, "size": snapshot.size_of(dest), "failure": None, "copy": self._copy(dest)}
            self._write(state)
            kept, self._told = self._told, None
            if kept is not None and str(before.get("period") or "") >= kept["period"]:
                kept = None  # un autre processus a fait une bonne nuit depuis : ce n'est plus à celui-ci de l'annoncer, des jours après
            told = kept or before.get("alert") or {}
            if state["copy"] and not state["copy"]["ok"]:  # elle existe, mais sur le seul disque qu'on voulait doubler : ça se dit aussi
                self._news = {"what": "copy", "period": period, "error": state["copy"]["error"], "to": state["copy"]["to"]}
            elif told.get("what") in ALERTS and told.get("sent") and (told["what"] == "backup" or state["copy"]):
                # Tout est rentré dans l'ordre : ça se dit, une fois, et seulement à qui l'on a écrit que ça n'allait pas. Une recopie que
                # l'opérateur a retirée du réglage n'est pas « rétablie » : il n'y a rien à annoncer.
                there = (state["copy"] or {}).get("to")
                self._news = {"what": "recovered", "period": period, "after": told["what"], "since": told["period"], "to": there}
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
            found = {}
        found = found if isinstance(found, dict) else {}
        kept = self._unwritten
        if kept is not None and str(found.get("period") or "") < kept["period"]:
            # L'échec de cette nuit n'a pas pu s'écrire (disque plein, dossier parti) : ce processus s'en souvient, sinon il réessaierait sans
            # fin et ne préviendrait jamais, puisque le compte des essais repartirait de un à chaque fois. Dès que le disque connaît une
            # réussite de cette nuit-là ou d'après (un autre processus l'a faite), ce souvenir ne vaut plus : l'écran ne montre pas une
            # panne réparée.
            found = {**found, "failure": kept}
        return found

    def summary(self) -> dict[str, Any]:
        """Ce que l'écran montre à l'administrateur de la plateforme."""
        state = self.state()
        return {
            "at": self._settings.at, "keep": self._settings.keep, "folder": str(self.home), "next": self.next().isoformat(),
            "last": {k: state[k] for k in ("date", "folder", "size")} if state.get("date") else None,
            "copy": state.get("copy"), "failure": state.get("failure"), "alert": self._alert_summary(state),
        }

    # ── Prévenir ─────────────────────────────────────────────
    def _alert_summary(self, state: Mapping[str, Any]) -> dict[str, Any] | None:
        """À qui l'échec s'écrit, et pourquoi il ne s'écrirait pas. `None` : personne n'est prévenu (le réglage manque)."""
        if not self._settings.alert_email:
            return None
        return {"to": list(self._settings.alert_email), "unavailable": self._cannot_mail(), "last": state.get("alert")}

    def _cannot_mail(self) -> str | None:
        return NO_MAILER if self._mailer is None else self._mailer.unavailable

    async def tell(self) -> bool:
        """Écrit aux adresses de `alert_email` ce que `make` vient de constater : une sauvegarde abandonnée pour cette nuit, faite mais
        pas recopiée ailleurs, ou de nouveau en ordre après une de ces deux alertes. Une fois par nuit et par constat. Ne lève jamais : un
        e-mail qui ne part pas se lit dans le journal et à l'écran."""
        news, self._news = self._news, None
        if news is None or not self._settings.alert_email:
            return False
        sent = 0
        why = self._cannot_mail()
        if why is None:
            assert self._mailer is not None
            subject, body = self._letter(news)
            for to in self._settings.alert_email:
                try:
                    sent += bool(await self._mailer.send(to, subject, body))
                except Exception as error:  # noqa: BLE001 - un facteur qui lève n'arrête pas la boucle de nuit
                    why = str(error) or type(error).__name__
        if self._log is not None and sent < len(self._settings.alert_email):
            self._log.error("instance backup alert not sent", what=news["what"], sent=sent, wanted=len(self._settings.alert_email), reason=why)
        try:
            state = self.state()
            state["alert"] = {"period": news["period"], "date": self._now(), "what": news["what"], "sent": sent, "wanted": len(self._settings.alert_email)}
            await asyncio.to_thread(self._write, state)
            self._told = None  # la ligne est écrite : c'est elle qu'on relira
        except OSError:
            # Le disque qui a fait échouer la sauvegarde ne retient pas non plus cette ligne : l'e-mail, lui, est parti, et ce processus s'en
            # souvient — sinon personne n'apprendrait que c'est rentré dans l'ordre, justement après la panne la plus courante.
            if sent and news["what"] in ALERTS:
                self._told = {"period": news["period"], "what": news["what"], "sent": sent}
        return sent > 0

    def _letter(self, news: Mapping[str, Any]) -> tuple[str, str]:
        """L'objet et le texte. UNE phrase par ligne, écrite en français : la nuit, personne ne lit, donc la langue est celle de
        l'installation (`doctype.language`), et le catalogue des messages traduit ligne par ligne (`error_texts`)."""
        state = self.state()
        where = f"Installation : {self._root} sur {socket.gethostname()}"
        # La date s'écrit sans mot (« à », « at ») : c'est une donnée, le catalogue ne la traduit pas.
        made = f"{datetime.fromisoformat(state['date']).astimezone(self._tz):%Y-%m-%d %H:%M} ({state['folder']})" if state.get("date") else None
        if news["what"] == "recovered":
            subject = "Sauvegarde de nuit rétablie"
            lines = [
                f"La sauvegarde de nuit est de nouveau recopiée dans {news['to']}." if news["after"] == "copy"
                else "La sauvegarde de nuit de cette installation se fait de nouveau.",
                "",
                where,
                f"Sauvegarde faite : {made}",
                f"Dernière alerte envoyée pour la nuit du {news['since']}",
            ]
        elif news["what"] == "copy":
            subject = "Sauvegarde de nuit non recopiée"
            lines = [
                f"La sauvegarde de cette nuit est faite, mais elle n'a pas pu être recopiée dans {news['to']}.",
                "",
                f"Erreur : {news['error']}",
                where,
                f"Sauvegarde faite : {made}",
                "",
                "Tant que la recopie échoue, la sauvegarde n'existe que sur le disque du serveur : s'il tombe en panne, elle part avec lui.",
            ]
        else:
            subject = "Sauvegarde de nuit échouée"
            lines = [
                f"La sauvegarde de nuit de cette installation n'a pas pu se faire, après {news['tries']} essais.",
                "",
                f"Erreur : {news['error']}",
                where,
                f"Dossier des sauvegardes : {self.home}",
                f"Dernière sauvegarde réussie : {made}" if made else "Dernière sauvegarde réussie : aucune",
                "",
                f"Le serveur continue de fonctionner. Le prochain essai aura lieu à {self._settings.at}.",
            ]
        return self._say(subject), "\n".join(self._say(line) if line else "" for line in lines) + "\n"

    def _failed(self, period: str, error: Exception) -> None:
        state = self.state()
        before = state.get("failure") or {}
        tries = before.get("tries", 0) + 1 if before.get("period") == period else 1
        state["failure"] = {"period": period, "date": self._now(), "error": str(error) or type(error).__name__, "tries": tries}
        if self._log is not None:
            self._log.error("instance backup failed", folder=str(self.home), error=repr(error))
        if tries == MAX_TRIES:  # on n'écrit qu'une fois la nuit abandonnée : un premier échec se rattrape souvent tout seul à l'essai suivant
            self._news = {"what": "backup", "period": period, "error": state["failure"]["error"], "tries": tries}
        try:
            self._write(state)
        except OSError:
            self._unwritten = state["failure"]  # le dossier même est inaccessible : le journal l'a dit, et ce processus s'en souvient

    def _write(self, state: dict[str, Any]) -> None:
        beside = self.home / f"{STATE}.nouveau"
        beside.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        beside.replace(self.home / STATE)
        self._unwritten = None

    def _now(self) -> str:
        return self._clock().astimezone(UTC).isoformat(timespec="seconds")
