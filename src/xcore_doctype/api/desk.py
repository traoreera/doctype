"""Sert le Desk (l'interface Vue de `ui/`) : fichiers statiques et configuration d'exécution.

Ces routes sont PUBLIQUES, à la différence de l'API : le navigateur doit pouvoir charger l'application avant que
l'utilisateur ait un jeton. Elles ne donnent donc jamais accès à une donnée, seulement à :

- `GET desk/`             : `index.html` du build (`src/xcore_doctype/ui/dist`, embarqué dans le wheel) ;
- `GET desk/<fichier>`    : un fichier du build, et rien d'autre (la traversée de chemin est refusée) ;
- `GET desk/config.json`  : où se trouve l'API et où se connecter. Dérivé de l'URL de la requête : le Desk n'a donc pas
                            à connaître le préfixe sous lequel xcore monte le plugin (`app.plugin_prefix`). Liste aussi les
                            extensions JavaScript que l'opérateur autorise (D28) ;
- `GET desk/ext/<plugin>/<fichier>` : un fichier de l'extension d'un plugin autorisé, avec la même garde qu'un fichier du build.

Le routeur du Desk est monté séparément de celui de l'API : la dépendance d'identité de l'API ne s'applique pas ici,
et une route ajoutée ici ne peut pas l'hériter par accident (voir `tests/integration/test_desk.py`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.core.errors import ConfigurationError
from xcore_doctype.features.pwa import PwaSettings
from xcore_doctype.features.translations import DESK_LANGUAGES, default_language
from .desk_build import COMMON_HEADERS, DeskBuild, extension_file, missing

DEFAULT_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"
# Le dossier sous lequel xcore monte ce plugin : sert à situer le plugin `auth` sur le même préfixe que l'API.
_PLUGIN_NAME = "xcore-doctype"
# Valeur sentinelle de `login_url` : le Desk déduit l'adresse de connexion du préfixe réel de la requête (`<préfixe>/auth/login`),
# au lieu de figer `/app/auth/login` (faux dès que `app.plugin_prefix` n'est pas `/app`).
LOGIN_FROM_PREFIX = "auth"


def _checked_login_url(url: Any) -> str:
    """La sentinelle, un chemin de la même origine, ou une URL http(s) : rien d'autre ne doit atteindre la CSP ni le navigateur."""
    if url == LOGIN_FROM_PREFIX:
        return url
    parts = urlsplit(url) if isinstance(url, str) else None
    relative = isinstance(url, str) and url.startswith("/") and not url.startswith("//")
    absolute = parts is not None and parts.scheme in ("http", "https") and bool(parts.netloc)
    if not (relative or absolute) or len(url) > 300 or any(c in url for c in "\r\n \t"):
        raise ConfigurationError(f"doctype.desk.login_url doit être « {LOGIN_FROM_PREFIX} » (déduit du préfixe), un chemin (/app/auth/login) ou une URL http(s)")
    return url


@dataclass(frozen=True, slots=True)
class DeskSettings:
    """Bloc `doctype.desk` du manifeste."""

    enabled: bool = True
    # Où le Desk envoie email et mot de passe (xauth : `/app/auth/login`). None : le Desk demande un jeton collé (développement).
    login_url: str | None = None
    dist_dir: Path = DEFAULT_DIST
    # Les plugins dont l'extension JavaScript est servie (D28). Par DÉFAUT toutes (`*`) : la liste, c'est le code des plugins — un plugin
    # qui appelle `load_desk` déclare son extension, et seul un plugin de confiance (dans le processus) le peut. L'opérateur peut
    # RESTREINDRE (des noms) ou fermer (`[]`) ; il n'a plus à recopier chaque nom (décision du 4 nov., process/extensions.md).
    extensions: tuple[str, ...] = field(default=("*",))
    # Le constructeur de DocTypes (mode développeur, devtools.py) : il ne fait que juger une définition et en rendre le YAML, mais c'est
    # un outil de développement — fermé par défaut, comme le developer mode de Frappe.
    developer_mode: bool = False
    # La langue de l'installation (`doctype.language`) : celle de l'écran de connexion, avant toute préférence.
    language: str = DESK_LANGUAGES[0]
    # Le Desk installable (manifeste, icônes, texte de la page) : le bloc `pwa` du YAML, lu par `pwa.py`.
    pwa: PwaSettings = field(default_factory=PwaSettings)

    @classmethod
    def from_plugin_config(cls, config: Mapping[str, Any]) -> "DeskSettings":
        block = ((config or {}).get("doctype") or {}).get("desk") or {}
        if not isinstance(block, Mapping):
            raise ConfigurationError("doctype.desk doit être un objet")
        unknown = sorted(set(block) - {"enabled", "login_url", "dist_dir", "extensions", "developer_mode", "pwa"})
        if unknown:
            raise ConfigurationError(f"doctype.desk: clé(s) inconnue(s) {unknown}")
        out: dict[str, Any] = {"language": default_language((config or {}).get("doctype") or {})}
        if "enabled" in block:
            if not isinstance(block["enabled"], bool):
                raise ConfigurationError("doctype.desk.enabled doit être un booléen")
            out["enabled"] = block["enabled"]
        if block.get("login_url") is not None:
            out["login_url"] = _checked_login_url(block["login_url"])
        if "dist_dir" in block:
            if not isinstance(block["dist_dir"], str) or not block["dist_dir"]:
                raise ConfigurationError("doctype.desk.dist_dir doit être un chemin")
            out["dist_dir"] = Path(block["dist_dir"]).expanduser()
        if "developer_mode" in block:
            if not isinstance(block["developer_mode"], bool):
                raise ConfigurationError("doctype.desk.developer_mode doit être un booléen")
            out["developer_mode"] = block["developer_mode"]
        if block.get("extensions") is not None:
            names = block["extensions"]
            if not isinstance(names, list) or not all(isinstance(n, str) and (n == "*" or re.fullmatch(r"[a-z0-9_]+", n)) for n in names):
                raise ConfigurationError("doctype.desk.extensions doit être une liste de noms de plugins (ou [\"*\"] : tous)")
            out["extensions"] = tuple(names)
        # Après `dist_dir` : les icônes par défaut sont celles du build qu'il désigne.
        out["pwa"] = PwaSettings.from_block(block.get("pwa"), out.get("dist_dir", DEFAULT_DIST))
        return cls(**out)


def _login_url(configured: str | None, api_base: str) -> str | None:
    """Adresse de connexion servie au Desk. La sentinelle `auth` se déduit du préfixe réel de la requête (`/app/xcore-doctype` -> `/app/auth/login`)."""
    if configured != LOGIN_FROM_PREFIX:
        return configured
    prefix = api_base[: -len(f"/{_PLUGIN_NAME}")] if api_base.endswith(f"/{_PLUGIN_NAME}") else api_base
    return f"{prefix}/auth/login"


# Ce que contient le build (`vite.config.ts`) : `index.html`, `assets/` (noms hachés) et `shared/` (l'import map de D28).
BUILD_DIRS = ("assets", "shared")


def build_desk_router(
    settings: DeskSettings,
    extensions: DeskExtensions | None = None,
    *,
    at: str = "/desk",
    api_base: str | None = None,
    catch_all: bool = True,
    realtime: Callable[[], bool] | None = None,
    extensions_from: bool = False,
    automations: Callable[[], bool] | None = None,
) -> APIRouter:
    """Les routes du Desk sous `at` (`/desk` dans le plugin ; `/` ou un autre chemin pour `mount_desk`).

    `api_base` : l'adresse de l'API annoncée par `config.json`. None (le plugin) : déduite de l'URL de la requête, `at` retiré.
    `catch_all=False` : seulement `index.html`, `assets/` et `shared/` au lieu de `<at>/{chemin}` — monté à la racine d'une
    application, une route attrape-tout masquerait toutes les routes que l'application déclare APRÈS (FastAPI essaie dans l'ordre).
    `extensions` None : aucune extension, la route `ext/` répond toujours « introuvable » (le plugin passe toujours les siennes).
    `realtime` : vrai quand le Desk peut ouvrir le flux temps réel d'xpulse (jugé à chaque `config.json` : l'ordre de chargement des
    plugins n'y change rien). Absent (mount_desk) : `config.json` renvoie à celui du PLUGIN (`extensions_from`), qui seul sait quelles
    extensions il sert et si xpulse est là — sinon un Desk monté ailleurs perdait toutes ses extensions (le défaut signalé le 4 nov.). Sans cette annonce le Desk demandait le flux partout, et un hôte sans xpulse
    répondait 404 à chaque page : une erreur de console permanente (mesuré dans le scénario Chromium de la caisse d'erp).
    """
    base = at.rstrip("/")
    if base and (not base.startswith("/") or "{" in base):
        raise ConfigurationError(f"chemin du Desk invalide : {at!r}")
    extensions = extensions if extensions is not None else DeskExtensions()
    build = DeskBuild(settings.dist_dir, settings.pwa, login_url=settings.login_url, api_base=api_base)
    router = APIRouter(include_in_schema=False)

    if base:
        leaf = base.rsplit("/", 1)[-1]

        @router.get(base)
        async def desk_without_slash() -> Response:
            # Relatif : la redirection reste correcte quel que soit le préfixe sous lequel xcore monte le plugin. Sans elle,
            # `config.json`, cherché RELATIVEMENT à la page, serait demandé un niveau trop haut.
            return RedirectResponse(f"{leaf}/", status_code=307)

    @router.get(f"{base}/config.json")
    async def desk_config(request: Request) -> Response:
        path = request.url.path
        suffix = f"{base}/config.json"
        served = api_base if api_base is not None else (path[: -len(suffix)] if path.endswith(suffix) else "")
        return JSONResponse(
            {
                "api_base": served,
                "login_url": _login_url(settings.login_url, served),
                "extensions": [{"name": e.name, "url": e.url} for e in extensions.served()],
                "developer": settings.developer_mode,  # le Desk n'offre le constructeur de DocTypes que si l'opérateur l'a ouvert
                "realtime": bool(realtime and realtime()),  # le flux d'xpulse existe : le Desk ne le demande que dans ce cas
                "automations": bool(automations and automations()),  # xflow est chargé : Paramètres › Automatisations existe
                # Monté hors du plugin : le Desk lit la liste des extensions (et `realtime`) dans le `config.json` du PLUGIN.
                # La langue de l'installation vient de là aussi : `mount_desk` ne lit pas le manifeste.
                **({"extensions_from": f"{served}/desk/config.json"} if extensions_from else {"language": settings.language}),
            },
            headers={**COMMON_HEADERS, "Cache-Control": "no-store"},
        )

    @router.get(f"{base}/")
    async def desk_index() -> Response:
        return build.index()

    # PWA : le manifeste et les icônes viennent du YAML (`pwa.py`), pour le plugin comme pour un Desk monté.
    @router.get(f"{base}/manifest.webmanifest")
    async def desk_manifest() -> Response:
        return JSONResponse(
            settings.pwa.manifest(),
            headers={**COMMON_HEADERS, "Cache-Control": "no-cache"},
            media_type="application/manifest+json; charset=utf-8",
        )

    @router.get(f"{base}/pwa/icon/{{index}}")
    async def desk_icon(index: int) -> Response:
        icons = settings.pwa.icons
        if not 0 <= index < len(icons):
            return missing()
        icon = icons[index]
        return FileResponse(icon.path, media_type=icon.media, headers={**COMMON_HEADERS, "Cache-Control": "no-cache"})

    @router.get(base + "/ext/{plugin}/{asset_path:path}")
    async def desk_extension_file(plugin: str, asset_path: str) -> Response:
        # D28 : seulement l'extension d'un plugin que l'opérateur autorise ; inconnue et refusée répondent pareil.
        return extension_file(extensions.get(plugin), asset_path)

    if catch_all:

        @router.get(base + "/{asset_path:path}")
        async def desk_file(asset_path: str, request: Request) -> Response:
            return build.file(asset_path, request.headers.get("accept-encoding", ""))

    else:
        _add_build_routes(router, base, build)

    return router


def _add_build_routes(router: APIRouter, base: str, build: DeskBuild) -> None:
    """Le build SANS route attrape-tout : la liste exacte de ce qu'il contient, pour ne masquer aucune route de l'application."""

    @router.get(f"{base}/index.html")
    async def desk_index_file() -> Response:
        return build.file("index.html")

    # PWA : le service worker est à la racine du Desk monté (les autres fichiers passent par `shared/`/`assets/`).
    @router.get(f"{base}/sw.js")
    async def desk_service_worker() -> Response:
        return build.file("sw.js")

    def build_file(folder: str):
        # Une fermeture, pas un paramètre par défaut : FastAPI ferait de `folder` un paramètre de requête choisi par le client.
        async def desk_build_file(asset_path: str, request: Request) -> Response:
            return build.file(f"{folder}/{asset_path}", request.headers.get("accept-encoding", ""))

        return desk_build_file

    for folder in BUILD_DIRS:
        router.add_api_route(base + f"/{folder}/{{asset_path:path}}", build_file(folder), methods=["GET"])
