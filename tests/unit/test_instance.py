"""Mettre à jour une instance, la sauvegarder et y revenir (features/instance, process/mise-a-jour.md).

Ce que ces tests défendent : rien de ce que l'opérateur a écrit ne change ni ne se perd (réglages, commentaires, dépôt Git d'un plugin) ; une
mise à jour qui ne peut pas se sauvegarder ne change rien ; et un retour remet vraiment l'état d'avant, même quand la base actuelle est abîmée.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing

import pytest
import yaml

from tests.conftest import PG_URL
from xcore_doctype import __version__, cli, platform_plugins_dir
from xcore_doctype.features.instance import manifests, snapshot
from xcore_doctype.features.instance.findings import InstanceError
from xcore_doctype.features.instance.yamledit import YamlEditError, YamlText

HOST = """# mon hôte
services:
  databases:
    db:
      type: sqlasync
      url: sqlite+aiosqlite:///db.sqlite3   # la base
  extensions:
    storage:
      config: { backend: local, local: { path: data/storage } }
plugins: { directory: ./app, strict_trusted: false }
tenancy:
  enabled: true
  tenant_claim: tenant_id
  public_paths:
    - /app/auth/login   # la connexion
"""
AUTH = """name: auth
allowed_callers: ["iam", "hr"]  # qui interroge l'annuaire
"""


@pytest.fixture
def instance(tmp_path):
    """Une instance posée par une version ancienne : ses manifestes n'ont pas ce que le paquet a gagné depuis."""
    root = tmp_path / "hote"
    app = root / "app"
    app.mkdir(parents=True)
    (root / "integration.yaml").write_text(HOST)
    (root / "main.py").write_text("app = FastAPI()\nxcore.setup(app)\n")
    (root / ".env").write_text("SECRET=un-secret\n")
    (root / "data/storage").mkdir(parents=True)
    (root / "data/storage/facture.pdf").write_bytes(b"%PDF-1")
    cli.install(app)
    engine = app / "xcore-doctype" / "plugin.yaml"
    engine.write_text(engine.read_text().replace("timezone: UTC", "timezone: Africa/Ouagadougou  # chez nous").replace(f'version: "{__version__}"', "version: 0.1.0")
                      .replace(f"version: {__version__}", "version: 0.1.0"))
    pulse = app / "xpulse" / "plugin.yaml"
    pulse.write_text("".join(line for line in pulse.read_text().splitlines(True) if not line.startswith("allowed_callers") and "default_roles" not in line))
    (app / ".xcore-doctype.json").unlink()
    (app / "auth" / ".git").mkdir(parents=True)
    (app / "auth" / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
    (app / "auth" / "plugin.yaml").write_text(AUTH)
    with closing(sqlite3.connect(root / "db.sqlite3")) as db:
        db.executescript("CREATE TABLE xauth_users (nom TEXT); INSERT INTO xauth_users VALUES ('awa');")
    return root


def users(root) -> list[str]:
    with closing(sqlite3.connect(root / "db.sqlite3")) as db:
        return [r[0] for r in db.execute("SELECT nom FROM xauth_users")]


def files(home) -> dict[str, bytes]:
    return {p.relative_to(home).as_posix(): p.read_bytes() for p in home.rglob("*") if p.is_file()}


# ── Retoucher un YAML ─────────────────────────────────────────
@pytest.mark.parametrize("text, edit, wanted", [
    ("a: 1\n# fin\n", lambda y: y.set(["b"], ["*"]), "a: 1\nb: [\"*\"]\n# fin\n"),
    ("a: 1", lambda y: y.set(["b"], 2), "a: 1\nb: 2\n"),
    ("a: '1'  # un\nb: 2\n", lambda y: y.set(["a"], ">=2,<3"), 'a: ">=2,<3"  # un\nb: 2\n'),
    ("a: [x, y]  # ici\n", lambda y: y.append(["a"], "z"), "a: [x, y, z]  # ici\n"),
    ("a: []\n", lambda y: y.append(["a"], "/p/*"), 'a: ["/p/*"]\n'),
    ("t:\n  l:\n    - x  # un\n    - y\n\n# suite\nb: 1\n", lambda y: y.append(["t", "l"], "z"), "t:\n  l:\n    - x  # un\n    - y\n    - z\n\n# suite\nb: 1\n"),
    ("l:\n- n: x\n  d: |\n    long\n    texte\n- n: y\n", lambda y: y.set(["l", 0, "r"], ["a"]), "l:\n- n: x\n  d: |\n    long\n    texte\n  r: [a]\n- n: y\n"),
    ("c: { x: 1 }\n", lambda y: y.set(["c", "t"], 60), "c: { x: 1 , t: 60 }\n"),
], ids=["clé", "sans fin de ligne", "valeur", "liste en ligne", "liste vide", "liste en lignes", "objet d'une liste", "objet en ligne"])
def test_an_edit_adds_its_line_and_leaves_the_rest(text, edit, wanted):
    y = YamlText(text)
    edit(y)
    assert y.text == wanted and yaml.safe_load(y.text) == y.data


def test_an_edit_that_would_change_something_else_is_refused():
    for text, path in (("a: &x [1]\nb: *x\n", ["b"]), ("a: 1\n", ["a"]), ("a: 1\n", ["z"])):
        y = YamlText(text)
        with pytest.raises(YamlEditError):
            y.append(path, 2)
        assert y.text == text


# ── Compléter les manifestes ──────────────────────────────────
def test_an_upgrade_adds_what_is_missing_and_keeps_what_the_operator_wrote(instance):
    _, found = cli.upgrade(instance / "app")
    assert [f for f in found if f.level != "ok"] == []
    pulse = yaml.safe_load((instance / "app/xpulse/plugin.yaml").read_text())
    assert pulse["allowed_callers"] == ["*"]
    assert {g["name"] for g in pulse["rbac"]["grants"] if g.get("default_roles")} >= {"xpulse:tenant:publish", "xpulse:tenant:broadcast"}
    engine = (instance / "app/xcore-doctype/plugin.yaml").read_text()
    assert "timezone: Africa/Ouagadougou  # chez nous" in engine and yaml.safe_load(engine)["version"] == __version__
    auth = (instance / "app/auth/plugin.yaml").read_text()
    assert "# qui interroge l'annuaire" in auth and set(yaml.safe_load(auth)["allowed_callers"]) >= {"iam", "hr", "xpulse", "xcore-doctype"}
    host = (instance / "integration.yaml").read_text()
    assert "# mon hôte" in host and "- /app/auth/login   # la connexion" in host and "# la base" in host
    assert yaml.safe_load(host)["services"]["databases"]["db"]["connect_args"] == {"timeout": 60}
    assert "/app/xcore-doctype/desk/*" in yaml.safe_load(host)["tenancy"]["public_paths"]


def test_a_second_upgrade_changes_nothing_and_a_line_removed_since_stays_removed(instance):
    cli.upgrade(instance / "app", backup=False)
    before = files(instance / "app")
    cli.upgrade(instance / "app", backup=False)
    assert files(instance / "app") == before
    auth = instance / "app/auth/plugin.yaml"
    auth.write_text(AUTH)  # l'opérateur referme
    cli.upgrade(instance / "app", backup=False)
    assert auth.read_text() == AUTH


def test_a_value_the_operator_chose_is_never_replaced(instance):
    pulse = instance / "app/xpulse/plugin.yaml"
    pulse.write_text(pulse.read_text() + "allowed_callers: [mail]\n")
    cli.upgrade(instance / "app", backup=False)
    assert yaml.safe_load(pulse.read_text())["allowed_callers"] == ["mail"]


def test_an_unreadable_manifest_is_said_and_left_alone(instance):
    auth = instance / "app/auth/plugin.yaml"
    auth.write_text("name: [auth\n")
    out = manifests.complete(instance / "app", instance / "integration.yaml")
    assert auth.read_text() == "name: [auth\n" and any(f.level == "error" and "auth" in f.message for f in out)


# ── Sauvegarder, revenir ──────────────────────────────────────
def test_an_upgrade_is_undone_whole(instance):
    before = files(instance)
    saved, _ = cli.upgrade(instance / "app")
    with closing(sqlite3.connect(instance / "db.sqlite3")) as db, db:
        db.execute("INSERT INTO xauth_users VALUES ('intrus')")
    (instance / "data/storage/depuis.pdf").write_bytes(b"%PDF-2")
    found = snapshot.bring_back(saved, instance)
    assert users(instance) == ["awa"]
    after = {k: v for k, v in files(instance).items() if not k.startswith("sauvegardes/")}
    assert after.pop("data/storage/depuis.pdf") == b"%PDF-2"  # un fichier déposé depuis n'est jamais effacé
    assert {k: v for k, v in after.items() if k != "db.sqlite3"} == {k: v for k, v in before.items() if k != "db.sqlite3"}
    assert "app/auth/.git/HEAD" in after  # un plugin peut être un dépôt Git
    assert any("réinstallez celle que vous aviez" in f.message for f in found)
    kept = [d for d in (instance / "sauvegardes").iterdir() if d.is_dir() and d != saved]
    with closing(sqlite3.connect(kept[0] / "bases/db.sqlite3")) as db:  # et le retour se défait aussi
        assert ("intrus",) in db.execute("SELECT nom FROM xauth_users").fetchall()


def test_the_snapshot_is_private_and_out_of_git(instance):
    saved, _ = snapshot.take(instance / "app", instance / "integration.yaml")
    assert saved.stat().st_mode & 0o077 == 0 and saved.parent.stat().st_mode & 0o077 == 0
    assert (saved.parent / ".gitignore").read_text() == "*\n"
    assert (saved / "instance/.env").read_text() == "SECRET=un-secret\n"
    assert not list(saved.parent.glob("*.en-cours"))


def test_a_snapshot_taken_while_the_server_writes_is_whole(instance):
    with closing(sqlite3.connect(instance / "db.sqlite3", isolation_level=None)) as db:
        db.execute("BEGIN")
        db.execute("INSERT INTO xauth_users VALUES ('en cours')")
        saved, _ = snapshot.take(instance / "app", instance / "integration.yaml")
        db.execute("COMMIT")
    with closing(sqlite3.connect(saved / "bases/db.sqlite3")) as db:
        assert db.execute("SELECT nom FROM xauth_users").fetchall() == [("awa",)]


def test_an_upgrade_that_cannot_be_saved_changes_nothing(instance, monkeypatch, capsys):
    before = files(instance / "app")
    monkeypatch.setattr(snapshot, "_copy", lambda *a: (_ for _ in ()).throw(OSError("disque plein")))
    assert cli.main(["upgrade", str(instance / "app")]) == 2
    assert "disque plein" in capsys.readouterr().err
    assert files(instance / "app") == before
    assert [p.name for p in (instance / "sauvegardes").iterdir()] == [".gitignore"]


def test_a_damaged_snapshot_is_refused_before_anything_changes(instance):
    saved, _ = snapshot.take(instance / "app", instance / "integration.yaml")
    with (saved / "bases/db.sqlite3").open("ab") as f:
        f.write(b"x")
    before = files(instance / "app")
    with pytest.raises(InstanceError, match="abîmée"):
        snapshot.bring_back(saved, instance)
    assert files(instance / "app") == before and users(instance) == ["awa"]


def test_a_broken_database_does_not_prevent_coming_back(instance):
    """C'est souvent pour cela qu'on revient : la base illisible est mise de côté, jamais effacée."""
    saved, _ = snapshot.take(instance / "app", instance / "integration.yaml")
    (instance / "db.sqlite3").write_bytes(b"ceci n'est plus une base" * 50)
    found = snapshot.bring_back(saved, instance)
    assert users(instance) == ["awa"] and (instance / "db.avant-retour").read_bytes().startswith(b"ceci")
    assert any("mise de côté" in f.message for f in found)


def test_the_commands_say_what_to_do_and_ask_before_replacing(instance, monkeypatch, capsys):
    monkeypatch.chdir(instance)
    assert cli.main(["upgrade"]) == 0
    said = capsys.readouterr().out
    folder = next(line.split("rollback ")[1].split(" --yes")[0] for line in said.splitlines() if "rollback" in line)
    assert cli.main(["rollback", folder]) == 2 and "--yes" in capsys.readouterr().err
    assert cli.main(["rollback", folder, "--yes"]) == 0
    assert cli.main(["backup"]) == 0
    assert cli.main(["backup", "--to", "app/copies"]) == 2 and "choisissez un autre dossier" in capsys.readouterr().err
    shutil.rmtree("app/xcore-doctype")
    assert cli.main(["upgrade"]) == 2 and "n'est pas installé" in capsys.readouterr().err


def test_an_instance_without_a_database_yet_is_saved_all_the_same(instance):
    (instance / "db.sqlite3").unlink()
    _, found = snapshot.take(instance / "app", instance / "integration.yaml")
    assert any(f.level == "warn" and "n'existe pas encore" in f.message for f in found)


@pytest.mark.skipif(not PG_URL or not shutil.which("pg_dump"), reason="PostgreSQL ou pg_dump absent")
def test_a_postgresql_database_is_dumped_without_showing_its_password(instance, monkeypatch):
    monkeypatch.setenv("BASE", PG_URL)
    config = instance / "integration.yaml"
    config.write_text(config.read_text().replace("sqlite+aiosqlite:///db.sqlite3", "${BASE}"))
    ran, run = [], subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: (ran.append(args), run(args, **kw))[1])
    try:
        saved, _ = snapshot.take(instance / "app", config)
    except InstanceError as error:
        if "version" in str(error):
            pytest.skip("pg_dump plus ancien que le serveur")
        raise
    manifest = json.loads((saved / "instance.json").read_text())
    assert manifest["databases"][0]["kind"] == "postgresql" and (saved / "bases/db.pgdump").stat().st_size > 0
    assert not any("PGPASSWORD" in a or "://" in a for args in ran for a in args)
    found = snapshot.bring_back(saved, instance)
    assert any("pg_restore" in f.message for f in found)  # une base de serveur ne se remplace pas toute seule


def test_a_store_kept_elsewhere_is_announced(instance):
    config = instance / "integration.yaml"
    config.write_text(config.read_text().replace("backend: local,", "backend: s3,"))
    _, found = snapshot.take(instance / "app", config)
    assert any("distant (s3)" in f.message for f in found)


def test_the_packaged_manifests_already_have_all_that_an_upgrade_adds(tmp_path):
    """Une installation neuve n'a rien à compléter : sinon le paquet se contredit."""
    app = tmp_path / "app"
    app.mkdir()
    (tmp_path / "integration.yaml").write_text(HOST)
    cli.install(app)
    assert [f.message for f in manifests.complete(app, None)] == []
    assert platform_plugins_dir().is_dir() and os.path.isfile(app / ".xcore-doctype.json")
