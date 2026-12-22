"""Sauvegarder une INSTANCE entière et y revenir (process/mise-a-jour.md §1 et §3).

Pas l'archive d'une organisation (`features/backups`) : ici tout ce qui fait tourner l'instance, donc aussi les comptes et les rôles, les
automatisations, les licences, les clés de signature et les manifestes. C'est un dossier lisible, pas un format : on peut y prendre un fichier à
la main. Il contient des secrets : il n'est lisible que de son propriétaire et Git l'ignore.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from xcore_doctype import __version__

from .findings import Finding, InstanceError, load_yaml

SNAPSHOTS = "sauvegardes"
RECORD = ".xcore-doctype.json"  # dans le dossier des plugins : la version qui les a posés, et ce qui a été ajouté aux manifestes (manifests.py)
MANIFEST = "instance.json"
# À côté d'`integration.yaml`, ce qui se copie s'il existe. Le dossier des plugins et les fichiers stockés s'y ajoutent, d'après la configuration.
SETTINGS = ("integration.yaml", ".env", "main.py", "pyproject.toml", "poetry.lock", "requirements.txt", "conf")
# Un retour REMPLACE le dossier des plugins : ce qu'on ne copierait pas serait perdu. Vu sur une vraie installation, un plugin est un dépôt Git.
_SKIP = shutil.ignore_patterns("__pycache__", "*.pyc")
_VARIABLE = re.compile(r"\$\{(\w+)\}")


def take(app_dir: Path, config_path: Path, to: Path | None = None, *, why: str = "manual") -> tuple[Path, list[Finding]]:
    """Copie l'instance dans `<to>/<date>` (par défaut `sauvegardes/` à côté d'`integration.yaml`). Vérifie les bases copiées. Tout, ou rien."""
    root = config_path.resolve().parent
    config = load_yaml(config_path)
    home = (to or root / SNAPSHOTS).resolve()
    for copied in (app_dir.resolve(), root / "conf", *_stores(app_dir, config, root, [])):
        if home.is_relative_to(copied):
            raise InstanceError(f"{home} est dans {copied}, qui fait partie de la sauvegarde : choisissez un autre dossier (--to)")
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    (home / ".gitignore").write_text("*\n", encoding="utf-8")  # des secrets et des données : jamais dans un dépôt
    linked = _linking(home)
    _check_room(home, config, app_dir, root)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    dest = home / stamp
    n = 1
    while dest.exists():
        n += 1
        dest = home / f"{stamp}-{n}"
    partial = dest.with_name(dest.name + ".en-cours")
    partial.mkdir(mode=0o700)
    out: list[Finding] = []
    try:
        copied = [_copy_database(name, base, root, partial, out) for name, base in _databases(config, root)]
        bases = [base for base in copied if base is not None]
        kept = [name for name in SETTINGS if _copy(root / name, partial / "instance" / name)]
        _copy(app_dir, partial / "plugins", linked)
        stores = [_relative(store, root) for store in _stores(app_dir, config, root, out) if _copy(store, partial / "fichiers" / _slug(store, root), linked)]
        manifest = {
            "why": why, "engine": _installed_engine(app_dir), "taken_by": __version__, "date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "plugins": _relative(app_dir.resolve(), root), "config": config_path.name, "settings": kept, "databases": bases, "stores": stores,
        }
        (partial / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    out.append(Finding("ok", f"instance sauvegardée dans {dest} ({size_of(dest) / 1024 / 1024:.1f} Mo) : elle contient vos secrets et vos données, gardez-la en lieu sûr"))
    return dest, out


def duplicate(snapshot: Path, home: Path) -> Path:
    """Recopie une sauvegarde dans un autre dossier (un autre disque), et vérifie les bases une fois écrites."""
    dest = home / snapshot.name
    partial = dest.with_name(dest.name + ".en-cours")
    shutil.rmtree(partial, ignore_errors=True)
    try:
        partial.mkdir(mode=0o700)
        shutil.copytree(snapshot, partial, symlinks=True, dirs_exist_ok=True, copy_function=_linking(home))
        for base in json.loads((partial / MANIFEST).read_text(encoding="utf-8"))["databases"]:
            if _digest(partial / "bases" / base["file"]) != base["sha256"]:
                raise InstanceError(f"la copie de la base {base['name']} dans {home} est abîmée")
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return dest


def why(snapshot: Path) -> str | None:
    """Pourquoi cette sauvegarde a été faite (`nightly`, `manual`) ; `None` si ce dossier n'en est pas une."""
    try:
        return str(json.loads((snapshot / MANIFEST).read_text(encoding="utf-8")).get("why") or "manual")
    except (OSError, ValueError, AttributeError):
        return None


def bring_back(snapshot: Path, root: Path) -> list[Finding]:
    """Remet l'instance `root` dans l'état de `snapshot`. Le serveur doit être ARRÊTÉ. Ce qui est remplacé a été sauvegardé juste avant."""
    try:
        manifest = json.loads((snapshot / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise InstanceError(f"{snapshot} n'est pas une sauvegarde d'instance ({error})") from None
    for base in manifest["databases"]:  # vérifier AVANT de toucher à quoi que ce soit
        if _digest(snapshot / "bases" / base["file"]) != base["sha256"]:
            raise InstanceError(f"la base {base['name']} de {snapshot} est abîmée : rien n'a été changé")
    app_dir = root / manifest["plugins"]
    config_path = root / manifest["config"]
    out: list[Finding] = []
    broken = False
    if config_path.is_file() and app_dir.is_dir():
        try:
            current, said = take(app_dir, config_path)
            out += [*(f for f in said if f.level != "ok"), Finding("ok", f"état actuel gardé dans {current}")]
        except (InstanceError, sqlite3.Error, OSError) as error:  # c'est peut-être pour cela qu'on revient : ne pas l'interdire
            broken = True
            out.append(Finding("warn", f"l'état actuel n'a pas pu être sauvegardé ({error}) : sa base est mise de côté"))
    for name in manifest["settings"]:
        _replace(snapshot / "instance" / name, root / name)
    _replace(snapshot / "plugins", app_dir)
    for store in manifest["stores"]:  # les fichiers s'AJOUTENT : ceux déposés depuis ne gênent personne, et les effacer les perdrait
        shutil.copytree(snapshot / "fichiers" / _slug(root / store, root), root / store, dirs_exist_ok=True)
    out.append(Finding("ok", f"réglages, plugins et fichiers remis ({manifest['date']})"))
    for base in manifest["databases"]:
        saved = snapshot / "bases" / base["file"]
        if base["kind"] == "sqlite":
            if broken and (root / base["path"]).is_file():
                (root / base["path"]).replace((root / base["path"]).with_suffix(".avant-retour"))
            _restore_sqlite(saved, root / base["path"])
            out.append(Finding("ok", f"base {base['name']} remise ({base['path']})"))
        else:
            out.append(Finding("warn", f"base {base['name']} (PostgreSQL) : je ne remplace pas une base de serveur moi-même. Serveur arrêté, lancez : "
                                       f"pg_restore --clean --if-exists --no-owner --dbname=\"$DATABASE_URL\" {saved}"))
    if manifest["engine"] != __version__:
        before = f"xcore-doctype {manifest['engine']} : réinstallez-le (pip install \"xcore-doctype=={manifest['engine']}\")" if manifest["engine"] \
            else "une autre version d'xcore-doctype, que rien ne notait : réinstallez celle que vous aviez"
        out.append(Finding("warn", f"cette instance tournait avec {before}, puis relancez le serveur"))
    return out


# ── Les bases ─────────────────────────────────────────────────
def _databases(config: dict[str, Any], root: Path) -> list[tuple[str, dict[str, Any]]]:
    env = _environment(root)
    found = []
    for name, base in ((config.get("services") or {}).get("databases") or {}).items():
        url = _VARIABLE.sub(lambda m: env.get(m[1], ""), str((base or {}).get("url") or ""))
        if url.startswith(("sqlite", "postgres")) and url not in [b["url"] for _, b in found]:
            found.append((name, {"url": url}))
    if not found:
        raise InstanceError("aucune base SQLite ou PostgreSQL dans services.databases : rien à sauvegarder")
    return found


def _copy_database(name: str, base: dict[str, Any], root: Path, dest: Path, out: list[Finding]) -> dict[str, Any] | None:
    (dest / "bases").mkdir(exist_ok=True)
    if base["url"].startswith("sqlite"):
        source = sqlite_path(base["url"], root)
        if source is None or not source.is_file():
            out.append(Finding("warn", f"la base {name} n'existe pas encore ({base['url']}) : rien à copier"))
            return None
        target = dest / "bases" / f"{name}.sqlite3"
        # L'API de copie de SQLite : cohérente même si le serveur écrit pendant ce temps, ce qu'une copie du fichier n'est pas.
        with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=60)) as live, closing(sqlite3.connect(target)) as copy:
            live.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise InstanceError(f"la copie de la base {name} est abîmée")
        kind, extra = "sqlite", {"path": _relative(source, root)}
    else:
        target = dest / "bases" / f"{name}.pgdump"
        _pg_dump(name, base["url"], target)
        kind, extra = "postgresql", {}
    out.append(Finding("ok", f"base {name} copiée et vérifiée"))
    return {"name": name, "kind": kind, "file": target.name, "sha256": _digest(target), **extra}


def _pg_dump(name: str, url: str, target: Path) -> None:
    parts = urlsplit(url)
    # Le mot de passe passe par l'environnement : un argument se lit dans la liste des processus.
    env = {**os.environ, "PGPASSWORD": unquote(parts.password or "")}
    where = [f"--{flag}={value}" for flag, value in (
        ("host", parts.hostname), ("port", parts.port), ("username", unquote(parts.username or "")), ("dbname", parts.path.lstrip("/"))) if value]
    try:
        subprocess.run(["pg_dump", "--format=custom", f"--file={target}", *where], env=env, check=True, capture_output=True, text=True)
        subprocess.run(["pg_restore", "--list", str(target)], check=True, capture_output=True, text=True)
    except FileNotFoundError:
        raise InstanceError(f"pg_dump est introuvable : installez le client PostgreSQL pour sauvegarder la base {name}") from None
    except subprocess.CalledProcessError as error:
        raise InstanceError(f"la base {name} n'a pas pu être sauvegardée : {(error.stderr or '').strip()[:400]}") from None


def sqlite_path(url: str, root: Path) -> Path | None:
    """Le fichier d'une URL SQLite (`sqlite+aiosqlite:///./xcore.db`), relatif au dossier de l'instance comme pour le serveur."""
    _, _, path = url.partition(":///")
    path = path.split("?")[0]
    return None if not path or path == ":memory:" else (root / path).resolve()


def _restore_sqlite(saved: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{saved}?mode=ro", uri=True)) as source, closing(sqlite3.connect(target, timeout=5)) as live:
        try:
            source.backup(live)
        except sqlite3.OperationalError as error:
            raise InstanceError(f"{target} est occupée ({error}) : arrêtez le serveur, puis recommencez") from None


# ── Les fichiers ──────────────────────────────────────────────
def _stores(app_dir: Path, config: dict[str, Any], root: Path, out: list[Finding]) -> list[Path]:
    """Les dossiers où vivent les fichiers déposés : celui d'`ext.storage` s'il est local, et celui du moteur."""
    found = []
    storage = ((config.get("services") or {}).get("extensions") or {}).get("storage")
    settings = (storage or {}).get("config") or {}
    backend = str(settings.get("backend") or "local")
    if storage and backend == "local":
        found.append(root / str((settings.get("local") or {}).get("path") or "data/storage"))
    elif storage:
        out.append(Finding("warn", f"les fichiers déposés vivent dans un stockage distant ({backend}) : ils ne sont pas dans cette sauvegarde"))
    try:
        files = (load_yaml(app_dir / "xcore-doctype" / "plugin.yaml").get("doctype") or {}).get("files") or {}
    except (OSError, ValueError, yaml.YAMLError):
        files = {}
    found.append(root / str(files.get("dir") or "data/doctype-files"))
    return [store.resolve() for store in dict.fromkeys(found) if store.is_dir()]


def _linking(home: Path) -> Any:
    """Une copie qui ne réécrit pas ce que la dernière sauvegarde de `home` a déjà : même taille, même date, le MÊME fichier sur le disque.

    Sept nuits de pièces jointes tiennent ainsi dans la place d'une. Rien ne modifie jamais un fichier d'une sauvegarde, il peut donc se partager ;
    un disque qui ne sait pas partager (une clé USB) reçoit une vraie copie."""
    last = max((d for d in home.iterdir() if d.is_dir() and why(d) is not None), default=None, key=lambda d: d.name) if home.is_dir() else None

    def copy(src: str, dst: str) -> str:
        if last is not None:
            inside = Path(dst)
            top = next(p for p in inside.parents if p.parent == home)
            known = last / inside.relative_to(top)
            try:
                a, b = os.stat(src), os.stat(known, follow_symlinks=False)
                if (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns):
                    os.link(known, dst)
                    return dst
            except OSError:
                pass
        return shutil.copy2(src, dst)

    return copy


def _check_room(home: Path, config: dict[str, Any], app_dir: Path, root: Path) -> None:
    """Refuse avant de commencer si le disque ne peut pas tenir la copie : le remplir arrêterait la base elle-même."""
    sources = [app_dir, *(p for _, b in _databases(config, root) if (p := sqlite_path(b["url"], root)) is not None)]
    if not any(why(d) for d in home.iterdir() if d.is_dir()):
        sources += _stores(app_dir, config, root, [])  # la première seulement : ensuite les fichiers se partagent
    need = sum(size_of(p) for p in sources if p.exists())
    free = shutil.disk_usage(home).free
    if free < need * 1.2 + 50 * 1024 * 1024:
        raise InstanceError(f"disque presque plein : il reste {free // 1024 // 1024} Mo dans {home}, il en faut environ {int(need * 1.2) // 1024 // 1024 + 50}")


def _copy(source: Path, target: Path, copier: Any = shutil.copy2) -> bool:
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True, ignore=_SKIP, copy_function=copier)
    elif source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    else:
        return False
    return True


def _replace(source: Path, target: Path) -> None:
    """Remplace `target` par `source` : la copie se fait d'abord à côté, puis les deux s'échangent."""
    beside = target.with_name(target.name + ".retour")
    if beside.exists():
        shutil.rmtree(beside) if beside.is_dir() else beside.unlink()
    _copy(source, beside)
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    beside.replace(target)


def _environment(root: Path) -> dict[str, str]:
    env = {}
    try:
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and not key.startswith("#"):
                env[key.strip()] = value.strip().strip("\"'")
    except OSError:
        pass
    return env | dict(os.environ)


def _installed_engine(app_dir: Path) -> str:
    """La version du moteur qui a posé les plugins, notée par `install`. Pas celle du manifeste installé : il garde la sienne à vie."""
    try:
        return str(json.loads((app_dir / RECORD).read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _relative(path: Path, root: Path) -> str:
    return os.path.relpath(path, root)


def _slug(path: Path, root: Path) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", _relative(path.resolve(), root.resolve())).strip("_") or "fichiers"


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())
