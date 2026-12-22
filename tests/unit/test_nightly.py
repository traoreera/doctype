"""La sauvegarde de nuit de l'instance (features/instance/nightly.py, process/mise-a-jour.md §1 bis).

Ce que ces tests défendent : elle se fait une fois par jour et se rattrape ; elle ne se fait pas deux fois à deux processus ; un échec se VOIT et ne
s'acharne pas ; un disque de copie débranché ne fait jamais écrire à côté ; et sept nuits de fichiers ne prennent pas sept fois leur place.
"""

from __future__ import annotations

import asyncio
import json
import os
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


# ── Le réglage ────────────────────────────────────────────────
@pytest.mark.parametrize("raw", ["02:30", {"at": "25:00"}, {"at": 150}, {"keep": 0}, {"keep": True}, {"heure": "02:30"}, {"copy_to": 3}])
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
