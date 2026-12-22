"""Le build du Desk (`src/xcore_doctype/ui/dist`) servi sous ses gardes : ce que `desk.py` répond quand on lui demande un FICHIER.

Tout ce qui protège un fichier est ici, en un seul endroit : la traversée de chemin et les liens symboliques refusés (`_safe_file`), la CSP qui
nomme l'empreinte de l'import map (`inline_script_hashes`), le cache, la compression. `desk.py` ne fait que nommer les routes.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.responses import FileResponse, JSONResponse, Response

from xcore_doctype.features.desk_extensions import DeskExtension
from xcore_doctype.features.pwa import PwaSettings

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

# Sur TOUTE réponse du Desk, refus compris.
COMMON_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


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


def not_built() -> Response:
    return JSONResponse(
        {"detail": {"code": "desk_not_built", "msg": "Le Desk n'est pas construit : lancez `pnpm build` dans ui/."}},
        status_code=503,
        headers={**COMMON_HEADERS, "Cache-Control": "no-store"},
    )


def missing() -> Response:
    return JSONResponse({"detail": {"code": "not_found", "msg": "Fichier introuvable"}}, status_code=404, headers=COMMON_HEADERS)


def _script_headers(headers: dict[str, str]) -> dict[str, str]:
    # Le Desk Tauri importe ces modules depuis l'origine du serveur. Ils sont publics et sans cookies : le wildcard
    # ouvre uniquement les scripts statiques, jamais les réponses de l'API.
    return {**headers, "Access-Control-Allow-Origin": "*"}


def extension_file(extension: DeskExtension | None, asset_path: str) -> Response:
    """Un fichier de l'extension d'un plugin (D28). `None` : le plugin est inconnu ou l'opérateur le refuse, la réponse est la même."""
    target = _safe_file(extension.directory, asset_path) if extension is not None else None
    media = _MEDIA.get(target.suffix.lower()) if target is not None else None
    if target is None or media is None or media.startswith("text/html"):
        return missing()  # ni type inconnu (servi comme quoi ?), ni page HTML (elle échapperait à la CSP du Desk)
    headers = {**COMMON_HEADERS, "Cache-Control": "no-cache"}
    if media.startswith("text/javascript"):
        headers = _script_headers(headers)
    return FileResponse(target, media_type=media, headers=headers)


class DeskBuild:
    """Les fichiers d'UN build, et ce qui se garde entre deux requêtes : l'empreinte de l'import map et les fichiers compressés.

    `login_url` et `api_base` sont ceux que la CSP doit nommer quand ils sont sur une autre origine (`_csp`).
    """

    def __init__(self, dist_dir: Path, pwa: PwaSettings, *, login_url: str | None, api_base: str | None) -> None:
        self._dist = dist_dir.resolve()
        self._pwa = pwa
        self._login_url, self._api_base = login_url, api_base
        # L'empreinte de l'import map se relit quand `index.html` change (un nouveau build sous un serveur qui tourne).
        self._stamp: tuple[int, int] | None = None
        self._hashes: tuple[str, ...] = ()
        self._packed: dict[Path, bytes] = {}  # borné : les seuls fichiers de `assets/`, que Vite nomme d'après leur contenu

    def index(self) -> Response:
        """La page du Desk, `desk/`."""
        index = self._dist / "index.html"
        return self._index_page(index) if index.is_file() else not_built()

    def file(self, asset_path: str, accept_encoding: str = "") -> Response:
        """Un fichier du build, et rien d'autre."""
        target = _safe_file(self._dist, asset_path)
        if target is None:
            return missing() if self._dist.is_dir() else not_built()
        if target == self._dist / "index.html":
            return self._index_page(target)
        if target.suffix.lower() == ".html":
            # `desk/index.html` est le Desk lui-même : mêmes en-têtes que `desk/` (CSP avec l'empreinte de SON import map, X-Frame-Options),
            # sinon il tournerait, extensions comprises, sans la politique de D28.
            return FileResponse(target, media_type=_MEDIA[".html"], headers=self._html_headers(target))
        return self._asset(target, accept_encoding)

    def _asset(self, target: Path, accept_encoding: str) -> Response:
        hashed = target.parent.name == "assets"  # Vite nomme ces fichiers d'après leur contenu : cache sans limite
        headers = {**COMMON_HEADERS, "Cache-Control": "public, max-age=31536000, immutable" if hashed else "no-cache"}
        media = _MEDIA.get(target.suffix.lower(), "application/octet-stream")
        if media.startswith("text/javascript"):
            headers = _script_headers(headers)
        if hashed and target.suffix.lower() in (".js", ".css"):
            headers = {**headers, "Vary": "Accept-Encoding"}
            if _accepts_gzip(accept_encoding):
                return Response(self._gzipped(target), media_type=media, headers={**headers, "Content-Encoding": "gzip"})
        return FileResponse(target, media_type=media, headers=headers)

    def _gzipped(self, target: Path) -> bytes:
        # Compressé une fois par fichier et par processus : le Desk pèse 3 à 4 fois moins, même sans proxy devant xcore.
        if target not in self._packed:
            self._packed[target] = gzip.compress(target.read_bytes(), mtime=0)
        return self._packed[target]

    def _index_page(self, index: Path) -> Response:
        # L'index porte le titre, la couleur de thème et l'icône du YAML (`pwa.py`) ; la CSP reste celle du fichier.
        page = self._pwa.page_head(index.read_text(encoding="utf-8"))
        return Response(page, media_type=_MEDIA[".html"], headers=self._html_headers(index))

    def _html_headers(self, page: Path) -> dict[str, str]:
        stat = page.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if self._stamp != stamp:
            self._hashes, self._stamp = inline_script_hashes(page.read_text(encoding="utf-8")), stamp
        return {
            **COMMON_HEADERS,
            "Content-Security-Policy": _csp(self._login_url, self._hashes, self._api_base),
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-cache",
        }
