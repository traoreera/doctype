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

import base64
import gzip
import hashlib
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

DEFAULT_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"
# Le dossier sous lequel xcore monte ce plugin : sert à situer le plugin `auth` sur le même préfixe que l'API.
_PLUGIN_NAME = "xcore-doctype"
# Valeur sentinelle de `login_url` : le Desk déduit l'adresse de connexion du préfixe réel de la requête (`<préfixe>/auth/login`),
# au lieu de figer `/app/auth/login` (faux dès que `app.plugin_prefix` n'est pas `/app`).
LOGIN_FROM_PREFIX = "auth"

# Types de média explicites : `mimetypes` dépend du système (woff2 manque souvent) et son registre est global.
_MEDIA = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".map": "application/json",
}


def _accepts_gzip(header: str) -> bool:
    """`Accept-Encoding` accepte-t-il gzip ? `gzip;q=0` est un refus ; `*` vaut pour gzip s'il n'est pas nommé."""
    quality: dict[str, float] = {}
    for part in header.lower().split(","):
        coding, *params = (p.strip() for p in part.split(";"))
        q = next((p[2:] for p in params if p.startswith("q=")), "1")
        try:
            quality[coding] = float(q)
        except ValueError:
            quality[coding] = 0.0  # illisible : le fichier tel quel convient toujours
    return quality.get("gzip", quality.get("*", 0.0)) > 0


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
        out: dict[str, Any] = {}
        if "enabled" in block:
            if not isinstance(block["enabled"], bool):
                raise ConfigurationError("doctype.desk.enabled doit être un booléen")
            out["enabled"] = block["enabled"]
        if block.get("login_url") is not None:
            url = block["login_url"]
            if url == LOGIN_FROM_PREFIX:
                out["login_url"] = url
            else:
                parts = urlsplit(url) if isinstance(url, str) else None
                relative = isinstance(url, str) and url.startswith("/") and not url.startswith("//")
                absolute = parts is not None and parts.scheme in ("http", "https") and bool(parts.netloc)
                if not (relative or absolute) or len(url) > 300 or any(c in url for c in "\r\n \t"):
                    raise ConfigurationError(f"doctype.desk.login_url doit être « {LOGIN_FROM_PREFIX} » (déduit du préfixe), un chemin (/app/auth/login) ou une URL http(s)")
                out["login_url"] = url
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


def _origin(url: str | None) -> str | None:
    if url and url.startswith(("http://", "https://")):
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"
    return None


def _csp(login_url: str | None, script_hashes: tuple[str, ...] = (), api_base: str | None = None) -> str:
    """Politique stricte. Les styles en ligne restent permis : PrimeVue injecte ses feuilles de style à l'exécution.

    `script_hashes` : l'empreinte de l'import map d'`index.html` (D28), le seul script en ligne permis ; jamais `'unsafe-inline'`.
    `api_base` : une API servie sur une AUTRE origine (`mount_desk`) doit être nommée dans `connect-src`, comme la connexion — et dans
    `script-src`, parce que les extensions JavaScript (D28) sont servies par le PLUGIN, donc depuis l'origine de l'API.
    """
    connect = ["'self'"]
    for url in (login_url, api_base):
        origin = _origin(url)
        if origin and origin not in connect:
            connect.append(origin)
    api_origin = _origin(api_base)
    scripts = ["'self'", *([api_origin] if api_origin else [])]
    return "; ".join(
        [
            "default-src 'self'",
            " ".join(["script-src", *scripts, *(f"'sha256-{h}'" for h in script_hashes)]),
            "style-src 'self' 'unsafe-inline'",
            "manifest-src 'self'",  # PWA : le manifeste vient du Desk, jamais d'une autre origine
            "worker-src 'self'",  # PWA : le service worker vient du Desk (sans cette ligne, `script-src` l'autoriserait depuis l'API)
            "img-src 'self' data:",
            "font-src 'self' data:",
            f"connect-src {' '.join(connect)}",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


def _login_url(configured: str | None, api_base: str) -> str | None:
    """Adresse de connexion servie au Desk. La sentinelle `auth` se déduit du préfixe réel de la requête (`/app/xcore-doctype` -> `/app/auth/login`)."""
    if configured != LOGIN_FROM_PREFIX:
        return configured
    prefix = api_base[: -len(f"/{_PLUGIN_NAME}")] if api_base.endswith(f"/{_PLUGIN_NAME}") else api_base
    return f"{prefix}/auth/login"


_IMPORT_MAP = re.compile(r'<script type="importmap">(.*?)</script>', re.DOTALL)


def inline_script_hashes(html: str) -> tuple[str, ...]:
    """Les empreintes SHA-256 (base64) des import maps d'une page : ce que la CSP doit nommer pour que le navigateur les accepte."""
    return tuple(base64.b64encode(hashlib.sha256(m.encode()).digest()).decode() for m in _IMPORT_MAP.findall(html))


def _safe_file(root: Path, relative: str) -> Path | None:
    """Le fichier `relative` sous `root`, ou `None` : traversée, lien symbolique qui sort, octet nul, absent."""
    try:
        target = (root / relative).resolve()
    except (ValueError, OSError):  # octet nul, chemin trop long…
        return None
    # `resolve()` suit les liens symboliques : un lien qui sort du dossier est refusé comme une traversée.
    return target if target.is_relative_to(root) and target.is_file() else None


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
    `extensions` None : pas de route `ext/` (le plugin passe toujours les siennes).
    `realtime` : vrai quand le Desk peut ouvrir le flux temps réel d'xpulse (jugé à chaque `config.json` : l'ordre de chargement des
    plugins n'y change rien). Absent (mount_desk) : `config.json` renvoie à celui du PLUGIN (`extensions_from`), qui seul sait quelles
    extensions il sert et si xpulse est là — sinon un Desk monté ailleurs perdait toutes ses extensions (le défaut signalé le 4 nov.). Sans cette annonce le Desk demandait le flux partout, et un hôte sans xpulse
    répondait 404 à chaque page : une erreur de console permanente (mesuré dans le scénario Chromium de la caisse d'erp).
    """
    base = at.rstrip("/")
    if base and (not base.startswith("/") or "{" in base):
        raise ConfigurationError(f"chemin du Desk invalide : {at!r}")
    dist = settings.dist_dir.resolve()
    extensions = extensions if extensions is not None else DeskExtensions()
    router = APIRouter(include_in_schema=False)
    common = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
    # L'empreinte de l'import map se relit quand `index.html` change (un nouveau build sous un serveur qui tourne).
    seen: dict[str, Any] = {"stamp": None, "hashes": ()}

    def html_headers(index: Path) -> dict[str, str]:
        stat = index.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if seen["stamp"] != stamp:
            seen["hashes"], seen["stamp"] = inline_script_hashes(index.read_text(encoding="utf-8")), stamp
        return {
            **common,
            "Content-Security-Policy": _csp(settings.login_url, seen["hashes"], api_base),
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-cache",
        }

    def not_built() -> Response:
        return JSONResponse(
            {"detail": {"code": "desk_not_built", "msg": "Le Desk n'est pas construit : lancez `pnpm build` dans ui/."}},
            status_code=503,
            headers={**common, "Cache-Control": "no-store"},
        )

    def missing() -> Response:
        return JSONResponse({"detail": {"code": "not_found", "msg": "Fichier introuvable"}}, status_code=404, headers=common)

    def script_headers(headers: dict[str, str]) -> dict[str, str]:
        # Le Desk Tauri importe ces modules depuis l'origine du serveur. Ils sont publics et sans cookies : le wildcard
        # ouvre uniquement les scripts statiques, jamais les réponses de l'API.
        return {**headers, "Access-Control-Allow-Origin": "*"}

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
                **({"extensions_from": f"{served}/desk/config.json"} if extensions_from else {}),
            },
            headers={**common, "Cache-Control": "no-store"},
        )

    def index_response(index: Path) -> Response:
        # L'index porte le titre, la couleur de thème et l'icône du YAML (`pwa.py`) ; la CSP reste celle du fichier.
        page = settings.pwa.page_head(index.read_text(encoding="utf-8"))
        return Response(page, media_type=_MEDIA[".html"], headers=html_headers(index))

    @router.get(f"{base}/")
    async def desk_index() -> Response:
        index = dist / "index.html"
        if not index.is_file():
            return not_built()
        return index_response(index)

    # PWA : le manifeste et les icônes viennent du YAML (`pwa.py`), pour le plugin comme pour un Desk monté.
    @router.get(f"{base}/manifest.webmanifest")
    async def desk_manifest() -> Response:
        return JSONResponse(
            settings.pwa.manifest(),
            headers={**common, "Cache-Control": "no-cache"},
            media_type="application/manifest+json; charset=utf-8",
        )

    @router.get(f"{base}/pwa/icon/{{index}}")
    async def desk_icon(index: int) -> Response:
        icons = settings.pwa.icons
        if not 0 <= index < len(icons):
            return missing()
        icon = icons[index]
        return FileResponse(icon.path, media_type=icon.media, headers={**common, "Cache-Control": "no-cache"})

    if extensions is not None:

        @router.get(base + "/ext/{plugin}/{asset_path:path}")
        async def desk_extension_file(plugin: str, asset_path: str) -> Response:
            # D28 : seulement l'extension d'un plugin que l'opérateur autorise ; inconnue et refusée répondent pareil.
            ext = extensions.get(plugin)
            target = _safe_file(ext.directory, asset_path) if ext is not None else None
            media = _MEDIA.get(target.suffix.lower()) if target is not None else None
            if target is None or media is None or media.startswith("text/html"):
                return missing()  # ni type inconnu (servi comme quoi ?), ni page HTML (elle échapperait à la CSP du Desk)
            headers = {**common, "Cache-Control": "no-cache"}
            if media.startswith("text/javascript"):
                headers = script_headers(headers)
            return FileResponse(target, media_type=media, headers=headers)

    packed: dict[Path, bytes] = {}  # borné : les seuls fichiers de `assets/`, que Vite nomme d'après leur contenu

    def serve(asset_path: str, request: Request | None = None) -> Response:
        target = _safe_file(dist, asset_path)
        if target is None:
            return missing() if dist.is_dir() else not_built()
        if target == dist / "index.html":
            return index_response(target)
        if target.suffix.lower() == ".html":
            # `desk/index.html` est le Desk lui-même : mêmes en-têtes que `desk/` (CSP avec l'empreinte de SON import map, X-Frame-Options),
            # sinon il tournerait, extensions comprises, sans la politique de D28.
            return FileResponse(target, media_type=_MEDIA[".html"], headers=html_headers(target))
        hashed = target.parent.name == "assets"  # Vite nomme ces fichiers d'après leur contenu : cache sans limite
        headers = {**common, "Cache-Control": "public, max-age=31536000, immutable" if hashed else "no-cache"}
        media = _MEDIA.get(target.suffix.lower(), "application/octet-stream")
        if media.startswith("text/javascript"):
            headers = script_headers(headers)
        if hashed and target.suffix.lower() in (".js", ".css"):
            headers = {**headers, "Vary": "Accept-Encoding"}
            if request is not None and _accepts_gzip(request.headers.get("accept-encoding", "")):
                # Compressé une fois par fichier et par processus : le Desk pèse 3 à 4 fois moins, même sans proxy devant xcore.
                if target not in packed:
                    packed[target] = gzip.compress(target.read_bytes(), mtime=0)
                return Response(packed[target], media_type=media, headers={**headers, "Content-Encoding": "gzip"})
        return FileResponse(target, media_type=media, headers=headers)

    if catch_all:

        @router.get(base + "/{asset_path:path}")
        async def desk_file(asset_path: str, request: Request) -> Response:
            return serve(asset_path, request)

    else:

        @router.get(f"{base}/index.html")
        async def desk_index_file() -> Response:
            return serve("index.html")

        # PWA : le service worker est à la racine du Desk monté (les autres fichiers passent par `shared/`/`assets/`).
        @router.get(f"{base}/sw.js")
        async def desk_service_worker() -> Response:
            return serve("sw.js")

        def build_file(folder: str):
            # Une fermeture, pas un paramètre par défaut : FastAPI ferait de `folder` un paramètre de requête choisi par le client.
            async def desk_build_file(asset_path: str, request: Request) -> Response:
                return serve(f"{folder}/{asset_path}", request)

            return desk_build_file

        for folder in BUILD_DIRS:
            router.add_api_route(base + f"/{folder}/{{asset_path:path}}", build_file(folder), methods=["GET"])

    return router
