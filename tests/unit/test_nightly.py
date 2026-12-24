"""La sauvegarde de nuit de l'instance (features/instance/nightly.py, process/mise-a-jour.md §1 bis).

Ce que ces tests défendent : elle se fait une fois par jour et se rattrape ; elle ne se fait pas deux fois à deux processus ; un échec se VOIT et ne
s'acharne pas ; un disque de copie débranché ne fait jamais écrire à côté ; et sept nuits de fichiers ne prennent pas sept fois leur place.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.unit.test_instance import instance  # noqa: F401 - la même instance ancienne
from xcore_doctype import cli
from xcore_doctype.core.errors import ConfigurationError
from xcore_doctype.features.instance import nightly, snapshot
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.instance.nightly import Nightly, NightlySettings
from xcore_doctype.features.translations import Translations


class Clock:
    def __init__(self, *at):
        self.now = datetime(*at, tzinfo=UTC)

    def __call__(self):
        return self.now

    def wait(self, **by):
        self.now += timedelta(**by)


@pytest.fixture
def clock():
    return Clock(2026, 12, 23, 3, 0)


def night(root, clock, **settings):
    return Nightly(root, NightlySettings(**settings), clock=clock)


def nights(home):
    return sorted(d.name for d in home.iterdir() if snapshot.why(d) == "nightly")


# ── L'heure ───────────────────────────────────────────────────
@pytest.mark.parametrize("hour, period, after", [(1, "2026-12-22", "2026-12-23T02:30"), (3, "2026-12-23", "2026-12-24T02:30")])
def test_the_period_is_the_last_time_the_hour_passed(tmp_path, hour, period, after):
    n = night(tmp_path, Clock(2026, 12, 23, hour, 0))
    assert n.period() == period and n.next().isoformat().startswith(after)


def test_the_hour_is_the_one_of_the_installation(tmp_path):
    n = Nightly(tmp_path, NightlySettings(), timezone=ZoneInfo("Pacific/Auckland"), clock=Clock(2026, 12, 23, 14, 0))  # 3 h du matin le 24
    assert n.period() == "2026-12-24"


def test_one_backup_a_day_and_a_machine_that_was_off_catches_up_once(instance, clock):  # noqa: F811
    n = night(instance, clock)
    assert n.due() and n.make() and not n.due() and not n.make()
    clock.wait(hours=20)
    assert not n.due()
    clock.wait(days=4)  # éteinte quatre jours : une seule sauvegarde, pas quatre
    assert n.due() and n.make() and not n.due()
    assert len(nights(n.home)) == 2


# ── La copie ──────────────────────────────────────────────────
def test_only_the_last_nights_are_kept_and_never_the_others_removed(instance, clock, monkeypatch):  # noqa: F811
    by_hand, _ = snapshot.take(instance / "app", instance / "integration.yaml")
    n = night(instance, clock, keep=2)
    made = []
    for _ in range(4):
        assert n.make()
        made.append(n.state()["folder"])
        clock.wait(days=1)
        time.sleep(0.01)
    assert nights(n.home) == sorted(made)[-2:] and by_hand.is_dir()


def test_files_already_saved_take_no_more_room(instance, clock):  # noqa: F811
    old = instance / "data/storage/facture.pdf"
    n = night(instance, clock)
    n.make()
    clock.wait(days=1)
    (instance / "data/storage/nouveau.pdf").write_bytes(b"%PDF-2")
    n.make()
    first, second = (n.home / name / "fichiers/data_storage" for name in nights(n.home))
    assert os.path.samefile(first / "facture.pdf", second / "facture.pdf") and (second / "nouveau.pdf").read_bytes() == b"%PDF-2"
    assert not os.path.samefile(old, first / "facture.pdf")  # partagé entre sauvegardes, jamais avec l'original
    old.write_bytes(b"%PDF-X")  # même taille, contenu changé : la date le dit
    clock.wait(days=1)
    n.make()
    last = n.home / nights(n.home)[-1] / "fichiers/data_storage/facture.pdf"
    assert last.read_bytes() == b"%PDF-X" and (first / "facture.pdf").read_bytes() == b"%PDF-1"


def test_a_copy_goes_to_the_other_disk_and_can_be_restored_from_there(instance, clock, tmp_path):  # noqa: F811
    disk = tmp_path / "disque"
    disk.mkdir()
    n = night(instance, clock, copy_to=str(disk), keep=1)
    assert n.make() and n.state()["copy"] == {"to": str(disk), "ok": True}
    clock.wait(days=1)
    time.sleep(1.1)  # les dossiers portent la seconde
    assert n.make() and len(nights(disk)) == 1  # l'autre disque aussi ne garde que `keep` nuits
    shutil.rmtree(n.home)  # le premier disque est perdu
    (instance / "db.sqlite3").unlink()
    snapshot.bring_back(disk / nights(disk)[0], instance)
    with closing(sqlite3.connect(instance / "db.sqlite3")) as db:
        assert db.execute("SELECT nom FROM xauth_users").fetchall() == [("awa",)]


def test_an_unplugged_disk_is_said_and_nothing_is_written_in_its_place(instance, clock, tmp_path):  # noqa: F811
    disk = tmp_path / "debranche"
    n = night(instance, clock, copy_to=str(disk))
    assert n.make()  # la première est faite
    assert n.summary()["last"] and not n.summary()["copy"]["ok"] and "débranché" in n.summary()["copy"]["error"]
    assert not disk.exists()


# ── L'échec se voit ───────────────────────────────────────────
def test_a_failure_is_shown_tried_again_later_and_not_forever(instance, clock, monkeypatch):  # noqa: F811
    n = night(instance, clock)
    n.make()
    good = n.state()["folder"]
    clock.wait(days=1)
    take = snapshot.take
    monkeypatch.setattr(snapshot, "take", lambda *a, **k: (_ for _ in ()).throw(OSError("disque plein")))
    assert not n.make()
    shown = n.summary()
    assert shown["failure"]["error"] == "disque plein" and shown["last"]["folder"] == good  # la dernière bonne reste dite
    assert not n.due()
    tries = 1
    for _ in range(20):
        clock.wait(hours=1)
        if n.due():
            n.make()
            tries += 1
    assert tries == nightly.MAX_TRIES
    monkeypatch.setattr(snapshot, "take", take)
    clock.wait(days=1)
    assert n.due() and n.make() and n.summary()["failure"] is None


def test_a_full_disk_is_refused_before_it_is_filled(instance, monkeypatch):  # noqa: F811
    monkeypatch.setattr(snapshot.shutil, "disk_usage", lambda _: type("U", (), {"free": 10})())
    with pytest.raises(snapshot.InstanceError, match="disque presque plein"):
        snapshot.take(instance / "app", instance / "integration.yaml")
    assert not nights(instance / "sauvegardes")


def test_two_servers_make_one_backup_and_a_dead_one_blocks_nobody(instance, clock):  # noqa: F811
    one, two = night(instance, clock), night(instance, clock)
    lock = one.home / f".nuit-{one.period()}"
    one.home.mkdir()
    lock.touch()
    assert not two.make() and not two.state()
    os.utime(lock, (0, 0))  # celui qui la tenait s'est arrêté il y a longtemps
    (one.home / "2026-12-01-023000.en-cours").mkdir()
    os.utime(one.home / "2026-12-01-023000.en-cours", (0, 0))
    assert two.make() and not lock.exists() and not one.make()
    assert not list(one.home.glob("*.en-cours"))


async def test_the_server_makes_it_after_its_start_and_stops_with_it(instance, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nightly, "CALM", 0.01)
    n = night(instance, clock)
    n.start()
    for _ in range(200):
        await asyncio.sleep(0.02)
        if n.state().get("folder"):
            break
    assert nights(n.home)
    await n.close()
    assert n._task.done()


# ── Prévenir quand elle échoue ────────────────────────────────
OPS = ("ops@exemple.fr", "dsi@exemple.fr")


class Post:
    """Le facteur : ce qu'il a porté, et la raison pour laquelle il ne porterait rien."""

    def __init__(self, unavailable=None, breaks=False):
        self.unavailable, self.breaks, self.sent = unavailable, breaks, []

    async def send(self, to, subject, body):
        if self.breaks:
            raise RuntimeError("le serveur d'e-mail ne répond pas")
        self.sent.append((to, subject, body))
        return True


class Journal:
    def __init__(self):
        self.errors = []

    def error(self, text, **fields):
        self.errors.append((text, fields))

    def info(self, *a, **k): ...


def watched(root, clock, post, to=OPS, say=None, **settings):
    return Nightly(root, NightlySettings(alert_email=to, **settings), clock=clock, mailer=post, logger=Journal(), say=say)


def full_disk(monkeypatch, error="disque plein"):
    monkeypatch.setattr(snapshot, "take", lambda *a, **k: (_ for _ in ()).throw(OSError(error)))


async def a_night(n, clock, post) -> list[int]:
    """Une nuit d'essais, heure par heure : combien d'e-mails sont partis après chacun."""
    seen = []
    for _ in range(20):
        if n.due():
            n.make()
            await n.tell()
            seen.append(len(post.sent))
        clock.wait(hours=1)
    return seen


async def test_a_night_given_up_is_written_once_to_each_address(instance, clock, monkeypatch):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post)
    assert n.make() and not await n.tell() and post.sent == []  # une nuit qui se passe bien n'écrit à personne
    good = n.state()["folder"]
    take = snapshot.take
    clock.wait(days=1)
    full_disk(monkeypatch)
    # Pas au premier échec, qui se rattrape souvent seul à l'essai suivant : quand la nuit est abandonnée. Et une seule fois.
    assert await a_night(n, clock, post) == [0] * (nightly.MAX_TRIES - 1) + [len(OPS)]
    assert [to for to, _, _ in post.sent] == list(OPS)
    to, subject, body = post.sent[0]
    assert subject == "Sauvegarde de nuit échouée"
    for said in ("disque plein", f"{nightly.MAX_TRIES} essais", str(n.home), good, str(instance.resolve()), "02:30"):
        assert said in body, said  # l'erreur, où, et la dernière bonne : de quoi agir sans ouvrir le serveur
    shown = n.summary()["alert"]
    assert (shown["to"], shown["unavailable"]) == (list(OPS), None)
    assert {k: shown["last"][k] for k in ("what", "sent", "wanted")} == {"what": "backup", "sent": 2, "wanted": 2}
    # La nuit suivante échoue encore : on l'écrit de nouveau. Puis elle réussit : cela s'écrit aussi (les tests plus bas), et plus rien ensuite.
    assert (await a_night(n, clock, post))[-1] == 2 * len(OPS)
    monkeypatch.setattr(snapshot, "take", take)
    assert (await a_night(n, clock, post)) == [3 * len(OPS)] and n.summary()["failure"] is None
    assert (await a_night(n, clock, post)) == [3 * len(OPS)]


async def test_a_failure_caught_up_at_the_next_try_writes_to_nobody(instance, clock, monkeypatch):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post)
    take = snapshot.take
    full_disk(monkeypatch)
    assert not n.make() and not await n.tell()
    monkeypatch.setattr(snapshot, "take", take)
    assert await a_night(n, clock, post) == [0] and n.state()["folder"]


async def test_a_full_disk_that_cannot_even_keep_the_state_is_still_written_about(instance, clock, monkeypatch):  # noqa: F811
    """La panne la plus courante : le disque est plein, donc l'état de l'échec ne s'écrit pas non plus. Sans mémoire, le compte des essais
    repartait de un à chaque fois : des essais sans fin, et jamais d'e-mail."""
    post = Post()
    n = watched(instance, clock, post)
    full_disk(monkeypatch, "No space left on device")
    monkeypatch.setattr(Nightly, "_write", lambda self, state: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    seen = await a_night(n, clock, post)
    assert seen == [0] * (nightly.MAX_TRIES - 1) + [len(OPS)]  # cinq essais, pas vingt ; et l'e-mail part
    assert "No space left on device" in post.sent[0][2] and n.summary()["failure"]["tries"] == nightly.MAX_TRIES


async def test_a_backup_made_but_not_copied_elsewhere_is_written_about(instance, clock):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post, copy_to="disque-absent")
    assert n.make() and await n.tell()  # elle est faite : mais sur le seul disque qu'on voulait doubler
    [(_, subject, body), _] = post.sent
    assert subject == "Sauvegarde de nuit non recopiée" and "disque-absent" in body and n.state()["folder"] in body
    assert not await n.tell() and len(post.sent) == 2  # une fois par nuit
    clock.wait(days=1)
    assert n.make() and await n.tell() and len(post.sent) == 4  # et chaque nuit tant que ça dure


# ── Dire aussi que c'est rentré dans l'ordre ──────────────────
def made(n) -> str:
    """La dernière sauvegarde réussie, comme la lettre l'écrit."""
    return f"{datetime.fromisoformat(n.state()['date']):%Y-%m-%d %H:%M} ({n.state()['folder']})"


async def an_alert(n, clock, post, monkeypatch) -> str:
    """Une nuit abandonnée, donc écrite ; puis la panne cesse. Rend le jour de cette nuit."""
    take = snapshot.take
    full_disk(monkeypatch)
    await a_night(n, clock, post)
    monkeypatch.setattr(snapshot, "take", take)
    return n.summary()["failure"]["period"]


async def test_a_night_that_works_again_is_written_once(instance, clock, monkeypatch):  # noqa: F811
    """Qui a reçu « échouée » ne sait jamais, sans cela, si l'alerte vaut encore : il lui faudrait ouvrir l'écran chaque matin."""
    post = Post()
    n = watched(instance, clock, post)
    bad = await an_alert(n, clock, post, monkeypatch)
    before = len(post.sent)
    assert before == len(OPS) and await a_night(n, clock, post) == [before + len(OPS)]  # la première nuit qui marche : un e-mail par adresse
    assert [to for to, _, _ in post.sent[before:]] == list(OPS)
    _, subject, body = post.sent[-1]
    assert subject == "Sauvegarde de nuit rétablie"
    assert body.splitlines() == [
        "La sauvegarde de nuit de cette installation se fait de nouveau.",
        "",
        f"Installation : {instance.resolve()} sur {socket.gethostname()}",
        f"Sauvegarde faite : {made(n)}",
        f"Dernière alerte envoyée pour la nuit du {bad}",
    ]
    shown = n.summary()["alert"]["last"]
    assert (shown["what"], shown["sent"], shown["wanted"]) == ("recovered", len(OPS), len(OPS))
    for _ in range(3):  # et les nuits suivantes, qui marchent aussi : plus rien
        assert await a_night(n, clock, post) == [before + len(OPS)]


async def test_another_server_that_makes_the_good_night_writes_it(instance, clock, monkeypatch):  # noqa: F811
    """L'alerte est dans l'état, sur le disque : le processus qui fait la bonne nuit n'est pas forcément celui qui a fait la mauvaise."""
    post, other = Post(), Post()
    await an_alert(watched(instance, clock, post), clock, post, monkeypatch)
    assert await a_night(watched(instance, clock, other), clock, other) == [len(OPS)]
    assert {subject for _, subject, _ in other.sent} == {"Sauvegarde de nuit rétablie"}


async def test_a_copy_that_works_again_is_written_about(instance, clock, tmp_path):  # noqa: F811
    disk = tmp_path / "autre-disque"
    post = Post()
    n = watched(instance, clock, post, to=OPS[:1], copy_to=str(disk))
    assert n.make() and await n.tell() and post.sent[-1][1] == "Sauvegarde de nuit non recopiée"
    disk.mkdir()  # le disque est rebranché
    clock.wait(days=1)
    time.sleep(1.1)  # les dossiers portent la seconde
    assert n.make() and await n.tell() and len(post.sent) == 2
    _, subject, body = post.sent[-1]
    assert subject == "Sauvegarde de nuit rétablie"
    assert body.splitlines()[0] == f"La sauvegarde de nuit est de nouveau recopiée dans {disk}." and n.state()["folder"] in body
    clock.wait(days=1)
    time.sleep(1.1)
    assert n.make() and not await n.tell() and len(post.sent) == 2


async def test_a_backup_back_but_still_not_copied_is_no_good_news(instance, clock, monkeypatch):  # noqa: F811
    """La sauvegarde se refait, mais sur le seul disque qu'on voulait doubler : on écrit ce qui ne va toujours pas, pas « rétablie »."""
    post = Post()
    n = watched(instance, clock, post, to=OPS[:1], copy_to="disque-absent")
    await an_alert(n, clock, post, monkeypatch)
    await a_night(n, clock, post)
    assert [subject for _, subject, _ in post.sent] == ["Sauvegarde de nuit échouée", "Sauvegarde de nuit non recopiée"]


async def test_a_copy_the_operator_turned_off_is_not_announced_as_back(instance, clock):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post, to=OPS[:1], copy_to="disque-absent")
    assert n.make() and await n.tell() and len(post.sent) == 1
    clock.wait(days=1)
    time.sleep(1.1)
    n = watched(instance, clock, post, to=OPS[:1])  # le réglage n'a plus de `copy_to`
    assert n.make() and not await n.tell() and len(post.sent) == 1


async def test_an_alert_nobody_received_is_followed_by_no_good_news(instance, clock, monkeypatch):  # noqa: F811
    """« Rétablie » ne s'écrit qu'à qui l'on a écrit « échouée » : seule, la bonne nouvelle inquiète plus qu'elle ne rassure."""
    post = Post(breaks=True)
    n = watched(instance, clock, post)
    await an_alert(n, clock, post, monkeypatch)
    assert n.summary()["alert"]["last"]["sent"] == 0
    post.breaks = False  # le serveur d'e-mail est revenu
    assert await a_night(n, clock, post) == [0] and n.summary()["failure"] is None


async def test_the_alert_of_a_full_disk_is_remembered_for_the_good_news(instance, clock, monkeypatch):  # noqa: F811
    """Le disque plein n'a pas pu retenir que l'e-mail est parti. C'est pourtant après cette panne-là qu'on attend le plus la suite."""
    post = Post()
    n = watched(instance, clock, post, to=OPS[:1])
    write = Nightly._write
    no_room(monkeypatch)
    bad = await an_alert(n, clock, post, monkeypatch)
    assert len(post.sent) == 1 and not (n.home / nightly.STATE).exists()  # parti, et rien d'écrit
    monkeypatch.setattr(Nightly, "_write", write)  # on a fait de la place
    assert await a_night(n, clock, post) == [2]
    assert post.sent[-1][1] == "Sauvegarde de nuit rétablie" and post.sent[-1][2].splitlines()[-1].endswith(bad)
    assert await a_night(n, clock, post) == [2]  # une fois


def no_room(monkeypatch):
    monkeypatch.setattr(Nightly, "_write", lambda self, state: (_ for _ in ()).throw(OSError(28, "No space left on device")))


async def test_the_good_news_names_the_last_alert_written(instance, clock, monkeypatch):  # noqa: F811
    """Une alerte que le disque n'a pas retenue, puis une autre qu'il retient : c'est la dernière que la bonne nouvelle cite."""
    post = Post()
    n = watched(instance, clock, post, to=OPS[:1])
    write = Nightly._write
    no_room(monkeypatch)
    first = await an_alert(n, clock, post, monkeypatch)
    monkeypatch.setattr(Nightly, "_write", write)  # de la place pour l'état ; la sauvegarde, elle, échoue encore une nuit
    second = await an_alert(n, clock, post, monkeypatch)
    assert first < second and len(post.sent) == 2
    await a_night(n, clock, post)
    assert post.sent[-1][1] == "Sauvegarde de nuit rétablie" and post.sent[-1][2].splitlines()[-1].endswith(second)


async def test_a_good_night_made_by_another_server_is_not_announced_days_later(instance, clock, monkeypatch):  # noqa: F811
    """Le souvenir d'une alerte non écrite appartient à un processus. Si un autre fait la bonne nuit, ce souvenir ne doit pas ressortir
    le jour — peut-être lointain — où le premier refait une sauvegarde : un « rétablie » daté d'une panne oubliée inquiète pour rien."""
    post, other = Post(), Post()
    n = watched(instance, clock, post, to=OPS[:1])
    write = Nightly._write
    no_room(monkeypatch)
    await an_alert(n, clock, post, monkeypatch)
    monkeypatch.setattr(Nightly, "_write", write)
    await a_night(watched(instance, clock, other, to=OPS[:1]), clock, other)
    assert other.sent == [] and n.summary()["failure"] is None  # l'autre fait la bonne nuit sans rien savoir de l'alerte : il n'écrit pas
    time.sleep(1.1)  # les dossiers portent la seconde
    assert await a_night(n, clock, post) == [1] and n.summary()["failure"] is None  # et le premier, une nuit plus tard, non plus


async def test_the_good_news_is_written_in_the_language_of_the_installation(instance, clock, monkeypatch, tmp_path):  # noqa: F811
    catalog = Translations()
    catalog.load_dir("xcore-doctype", Path(nightly.__file__).resolve().parents[2] / "translations")
    disk = tmp_path / "other-disk"
    post = Post()
    n = watched(instance, clock, post, to=("ops@example.com",), say=lambda text: catalog.error("en", text), copy_to=str(disk))
    assert n.make() and await n.tell()  # pas recopiée : le disque manque
    disk.mkdir()
    clock.wait(days=1)
    bad = await an_alert(n, clock, post, monkeypatch)  # puis une nuit abandonnée
    time.sleep(1.1)
    await a_night(n, clock, post)
    assert [subject for _, subject, _ in post.sent] == ["Nightly backup not copied elsewhere", "Nightly backup failed", "Nightly backup back to normal"]
    assert post.sent[-1][2].splitlines() == [
        "The nightly backup of this installation is being made again.",
        "",
        f"Installation: {instance.resolve()} on {socket.gethostname()}",
        f"Backup made: {made(n)}",
        f"Last alert sent for the night of {bad}",
    ]
    assert catalog.error("en", f"La sauvegarde de nuit est de nouveau recopiée dans {disk}.") == f"The nightly backup is copied to {disk} again."


async def test_the_letter_is_written_in_the_language_of_the_installation(instance, clock, monkeypatch):  # noqa: F811
    """La nuit, personne ne lit : pas de langue de requête. C'est `doctype.language` qui parle, par le catalogue du moteur."""
    catalog = Translations()
    catalog.load_dir("xcore-doctype", Path(nightly.__file__).resolve().parents[2] / "translations")
    post = Post()
    n = watched(instance, clock, post, to=("ops@example.com",), say=lambda text: catalog.error("en", text), copy_to="disque-absent")
    assert n.make() and await n.tell()
    good = n.state()["folder"]
    clock.wait(days=1)
    full_disk(monkeypatch)
    await a_night(n, clock, post)
    [(_, copy_subject, copy_body), (_, subject, body)] = post.sent
    assert copy_subject == "Nightly backup not copied elsewhere" and subject == "Nightly backup failed"
    assert body.splitlines() == [
        f"The nightly backup of this installation could not be made, after {nightly.MAX_TRIES} tries.",
        "",
        "Error: disque plein",
        f"Installation: {instance.resolve()} on {socket.gethostname()}",
        f"Backup folder: {n.home}",
        f"Last successful backup: 2026-12-23 03:00 ({good})",
        "",
        "The server keeps running. The next try will be at 02:30.",
    ]
    lines = copy_body.splitlines()
    assert lines[0].startswith("Tonight's backup is made, but it could not be copied to ") and lines[0].endswith("disque-absent.")
    assert lines[2].startswith("Error: ") and "was not found: is the disk unplugged" in lines[2]  # la raison, elle aussi, dans la langue
    assert lines[4] == f"Backup made: 2026-12-23 03:00 ({good})" and lines[-1].startswith("As long as the copy fails")
    french = ("La sauvegarde", "Erreur", "Installation :", "Dossier", "Dernière", "Sauvegarde faite", "Le serveur", "Tant que")
    assert not any(line.startswith(french) for line in (*lines, *body.splitlines()))  # (un chemin, lui, est une donnée : il reste tel quel)


async def test_before_any_backup_the_letter_says_there_is_none(instance, clock, monkeypatch):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post)
    full_disk(monkeypatch)
    await a_night(n, clock, post)
    assert "Dernière sauvegarde réussie : aucune" in post.sent[0][2].splitlines()


@pytest.mark.parametrize(("post", "reason"), [(None, nightly.NO_MAILER), (Post("Aucun serveur d'e-mail (SMTP) n'est configuré"), "Aucun serveur d'e-mail (SMTP) n'est configuré")])
async def test_an_alert_that_cannot_leave_says_so_on_screen_before_the_night_it_is_needed(instance, clock, monkeypatch, post, reason):  # noqa: F811
    n = watched(instance, clock, post)
    assert n.summary()["alert"] == {"to": list(OPS), "unavailable": reason, "last": None}  # dit AVANT la panne
    full_disk(monkeypatch)
    await a_night(n, clock, post or Post())
    assert (post is None or post.sent == []) and n.summary()["alert"]["last"]["sent"] == 0
    [(text, fields)] = [e for e in n._log.errors if e[0] == "instance backup alert not sent"]
    assert fields["reason"] == reason and (fields["sent"], fields["wanted"]) == (0, 2)


async def test_a_postman_that_breaks_never_stops_the_night(instance, clock, monkeypatch):  # noqa: F811
    post = Post(breaks=True)
    n = watched(instance, clock, post)
    full_disk(monkeypatch)
    await a_night(n, clock, post)  # ne lève pas
    assert n.summary()["alert"]["last"]["sent"] == 0 and n.summary()["failure"]["tries"] == nightly.MAX_TRIES
    assert [f["reason"] for t, f in n._log.errors if t == "instance backup alert not sent"] == ["le serveur d'e-mail ne répond pas"]


async def test_without_an_address_nobody_is_written_to(instance, clock, monkeypatch):  # noqa: F811
    post = Post()
    n = watched(instance, clock, post, to=())
    full_disk(monkeypatch)
    await a_night(n, clock, post)
    assert post.sent == [] and n.summary()["alert"] is None and n.summary()["failure"]["tries"] == nightly.MAX_TRIES


async def test_the_server_itself_writes_when_its_night_fails(instance, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nightly, "CALM", 0.01)
    monkeypatch.setattr(nightly, "MAX_TRIES", 1)
    full_disk(monkeypatch)
    post = Post()
    n = watched(instance, clock, post)
    n.start()
    for _ in range(200):
        await asyncio.sleep(0.02)
        if post.sent:
            break
    await n.close()
    assert [to for to, _, _ in post.sent] == list(OPS)


@pytest.mark.parametrize(("raw", "kept"), [("ops@exemple.fr", ("ops@exemple.fr",)), (["a@b.fr", "c@d.io", "a@b.fr"], ("a@b.fr", "c@d.io")), (None, ()), ([], ())])
def test_the_alert_goes_to_one_address_or_a_few(raw, kept):
    assert NightlySettings.read({"alert_email": raw}).alert_email == kept


WRONG_ADDRESSES = ["pas une adresse", "a@b", "a@b.fr\nBcc: x@y.fr", "a@b.fr, c@d.io", "Ops <a@b.fr>", 3, ["a@b.fr", 3], [f"a{i}@b.fr" for i in range(6)], {"to": "a@b.fr"}]


# ── Le réglage ────────────────────────────────────────────────
@pytest.mark.parametrize(
    "raw",
    ["02:30", {"at": "25:00"}, {"at": 150}, {"keep": 0}, {"keep": True}, {"heure": "02:30"}, {"copy_to": 3}, *({"alert_email": a} for a in WRONG_ADDRESSES)],
)
def test_a_wrong_setting_stops_the_start(raw):
    with pytest.raises(ConfigurationError):
        NightlySettings.read(raw)


def test_the_setting_is_offered_once_and_can_be_turned_off(instance):  # noqa: F811
    assert NightlySettings.read(None) is None and NightlySettings.read(False) is None and NightlySettings.read({"keep": 3}).keep == 3
    manifest = instance / "app/xcore-doctype/plugin.yaml"
    manifest.write_text("".join(line for line in manifest.read_text().splitlines(True) if not line.startswith("  nightly_backup:")))
    cli.upgrade(instance / "app", backup=False)
    assert '  nightly_backup: { at: "02:30", keep: 7 }\n' in manifest.read_text()
    manifest.write_text(manifest.read_text().replace('nightly_backup: { at: "02:30", keep: 7 }', "nightly_backup: false"))
    cli.upgrade(instance / "app", backup=False)
    assert "nightly_backup: false" in manifest.read_text()


# ── Le temps réel ─────────────────────────────────────────────
@pytest.mark.parametrize("cache, provider", [("", "memory"), ("  cache: { backend: redis, url: redis://cache:6379/0 }\n", "redis"),
                                             ("  cache: { backend: memory }\n", "memory")])
def test_real_time_is_turned_on_with_what_the_host_has(instance, cache, provider):  # noqa: F811
    config = instance / "integration.yaml"
    config.write_text(config.read_text().replace("services:\n", "services:\n" + cache))
    _, found = cli.upgrade(instance / "app", backup=False)
    bus = json.loads(json.dumps(snapshot.load_yaml(config)))["services"]["extensions"]["pubsub"]
    assert bus["module"] == "xcore_doctype.ext.pubsub.service:PubSubClient" and bus["config"]["provider"] == provider
    assert provider == "memory" or bus["config"]["redis"]["url"] == "redis://cache:6379/0"
    assert any("temps réel" in f.message for f in found)
    before = config.read_text()
    cli.upgrade(instance / "app", backup=False)
    assert config.read_text() == before


def test_a_bus_the_operator_chose_is_left_alone(instance):  # noqa: F811
    config = instance / "integration.yaml"
    config.write_text(config.read_text().replace("  extensions:\n", "  extensions:\n    pubsub: { module: mon.bus:Bus }\n"))
    cli.upgrade(instance / "app", backup=False)
    assert snapshot.load_yaml(config)["services"]["extensions"]["pubsub"] == {"module": "mon.bus:Bus"}


def test_a_silent_real_time_is_said(instance):  # noqa: F811
    config = instance / "integration.yaml"
    said = lambda: [f.message for f in cli.diagnose(config, instance / "app") if "temps réel" in f.message or "pubsub" in f.message]  # noqa: E731
    assert len(said()) == 1 and "upgrade" in said()[0]
    cli.upgrade(instance / "app", backup=False)
    assert not said()
    config.write_text(config.read_text() + "server: { workers: 4 }\n")
    assert "plusieurs processus" in said()[0]


def test_the_reason_of_a_failure_reads_in_english():
    """L'écran la montre à l'administrateur : elle s'écrit la nuit, en français, et se traduit à la lecture."""
    book = Translations()
    book.load_dir("xcore-doctype", Path(cli.__file__).parent / "translations")
    assert book.error("en", "disque presque plein : il reste 12 Mo dans /srv/erp, il en faut environ 400") == "disk almost full: 12 MB left in /srv/erp, about 400 needed"
