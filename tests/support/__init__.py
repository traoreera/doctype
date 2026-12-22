"""Aides de test : le backend d'authentification de TEST (`dev-auth/`, jetons HMAC) et de quoi fabriquer des jetons.

Le produit s'authentifie avec xauth (`app/auth`). Les tests du moteur, eux, fabriquent n'importe quel principal (grants, tenant) sans démarrer xauth : ce
plugin de test le permet. Son fichier est autonome, donc posé tel quel dans un hôte de test (`install_dev_auth`) et importé ici pour `mint_token`.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

DEV_AUTH_DIR = Path(__file__).resolve().parent / "dev-auth"

# Les plugins de démonstration/test versionnés (`geo`, `sales`, `stock`, `hr`, `iam`, `crm`) vivent ICI, pas dans `app/` :
# `app/` n'est plus du dépôt (gitignoré, hôte de développement local). Les tests ne dépendent que de ce dossier.
FIXTURES = Path(__file__).resolve().parent / "plugins"

# Le VRAI xauth : sur le poste de développement (`app/auth`), hors dépôt. Sans lui, les tests qui le démarrent sautent.
XAUTH_DIR = Path(__file__).resolve().parents[2] / "app" / "auth"

_spec = importlib.util.spec_from_file_location("xdt_test_devauth", DEV_AUTH_DIR / "src" / "main.py")
assert _spec is not None and _spec.loader is not None
devauth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(devauth)
mint_token = devauth.mint_token


def hermetic_services(config: dict) -> dict:
    """Ce qu'un hôte de TEST garde de l'`integration.yaml` du dépôt : tout, sauf les services extérieurs. L'hôte de développement met le cache
    et l'ordonnanceur sur Redis (D30, `process/programme.md` §3.1) ; un test ne dépend jamais d'un serveur Redis qui tourne (un clone neuf doit
    passer `make check`), il les remet en mémoire. Modifie `config` en place et le rend."""
    services = config.get("services", {})
    for key in ("cache", "scheduler"):
        block = services.get(key)
        if isinstance(block, dict) and block.get("backend") == "redis":
            block["backend"] = "memory"
            block.pop("url", None)
    # La diffusion (pubsub) : en mémoire, dans le processus de l'hôte de test.
    pubsub = (services.get("extensions") or {}).get("pubsub")
    if isinstance(pubsub, dict) and isinstance(pubsub.get("config"), dict):
        pubsub["config"] = {"provider": "memory"}
    return config


def host_tenancy(config: dict, *, enabled: bool, isolate_db: bool = False) -> dict:
    """La tenancy d'un hôte de TEST : le bloc de l'`integration.yaml` du dépôt (son claim et ses chemins publics, D32), activé ou
    non. Un test ne réécrit jamais ce bloc à la main : il aurait une tenancy que l'hôte de développement n'a pas."""
    block = dict(config.get("tenancy") or {})
    block.update(enabled=enabled, isolate_db=isolate_db)
    return block


def install_dev_auth(dest: Path, *, link: bool = False) -> None:
    """Pose le plugin de test `dev-auth` dans `dest` (une copie, ou un lien symbolique)."""
    if link:
        dest.symlink_to(DEV_AUTH_DIR)
        return
    shutil.copytree(DEV_AUTH_DIR, dest, ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
