"""Le Desk installable (PWA) : son manifeste, ses icônes et l'en-tête de sa page, décrits dans le YAML du plugin.

Le bloc `doctype.desk.pwa` du manifeste (ou `pwa` dans `mount_desk`) donne le nom, la description, la langue, le mode d'affichage,
les couleurs et les icônes. Le serveur en fait le manifeste (`manifest.webmanifest`), sert les fichiers d'icône, et réécrit les
quelques balises de tête de `index.html` (titre, couleur de thème, icône) : le build reste le même pour tous les opérateurs.

Vocabulaire fermé, comme le reste du bloc `doctype.desk` : une clé inconnue, une couleur qui n'est pas `#rrggbb` ou une icône
introuvable sont des erreurs de DÉMARRAGE, jamais un réglage ignoré. Absent, le bloc donne le Desk par défaut (les icônes du build).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from xcore_doctype.core.errors import ConfigurationError

# Le type de chaque format d'icône accepté ; un autre suffixe est refusé au démarrage (le navigateur ne l'afficherait pas).
ICON_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon"}
DISPLAYS = ("standalone", "fullscreen", "minimal-ui", "browser")
PURPOSES = ("any", "maskable")
KEYS = {"name", "short_name", "description", "lang", "display", "theme_color", "background_color", "icons"}
ICON_KEYS = {"src", "sizes", "purpose"}
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
SIZES = re.compile(r"(\d+x\d+|any)")
LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")
# Le Desk web sert ses icônes par cette route, relative au manifeste : `pwa/icon/0`, `pwa/icon/1`…
ICON_ROUTE = "pwa/icon/{index}"


@dataclass(frozen=True, slots=True)
class Icon:
    path: Path
    sizes: str
    purpose: str | None = None

    @property
    def media(self) -> str:
        return ICON_MEDIA[self.path.suffix.lower()]


@dataclass(frozen=True, slots=True)
class PwaSettings:
    name: str = "Desk"
    short_name: str = "Desk"
    description: str = "Le Desk : documents, listes et tableaux de bord de l'organisation."
    lang: str = "fr"
    display: str = "standalone"
    theme_color: str = "#1f3a5f"
    background_color: str = "#ffffff"
    icons: tuple[Icon, ...] = ()

    @classmethod
    def from_block(cls, block: Any, dist_dir: Path) -> "PwaSettings":
        """`block` : le bloc `pwa` du YAML (None : les défauts). Les icônes absentes des défauts sont celles du build."""
        if block is None:
            return cls.defaults(dist_dir)
        if not isinstance(block, Mapping):
            raise ConfigurationError("doctype.desk.pwa doit être un objet")
        unknown = sorted(set(block) - KEYS)
        if unknown:
            raise ConfigurationError(f"doctype.desk.pwa: clé(s) inconnue(s) {unknown}")
        out: dict[str, Any] = {}
        base = cls.defaults(dist_dir)
        for key in ("name", "short_name", "description"):
            if key in block:
                value = block[key]
                limit = {"name": 80, "short_name": 30, "description": 300}[key]
                if not isinstance(value, str) or not value.strip() or len(value) > limit:
                    raise ConfigurationError(f"doctype.desk.pwa.{key} doit être un texte non vide de {limit} caractères au plus")
                out[key] = value.strip()
        if "lang" in block:
            if not isinstance(block["lang"], str) or not LANG.fullmatch(block["lang"]):
                raise ConfigurationError("doctype.desk.pwa.lang doit être une langue (fr, en, fr-FR…)")
            out["lang"] = block["lang"]
        if "display" in block:
            if block["display"] not in DISPLAYS:
                raise ConfigurationError(f"doctype.desk.pwa.display doit être l'un de {list(DISPLAYS)}")
            out["display"] = block["display"]
        for key in ("theme_color", "background_color"):
            if key in block:
                if not isinstance(block[key], str) or not COLOR.fullmatch(block[key]):
                    raise ConfigurationError(f"doctype.desk.pwa.{key} doit être une couleur #rrggbb")
                out[key] = block[key]
        if "icons" in block:
            out["icons"] = _icons(block["icons"])
            # Une installation exige une icône d'au moins 192 px : sans elle, le navigateur n'offre pas d'installer le Desk.
            if out["icons"] and not any(_largest(i.sizes) >= 192 for i in out["icons"]):
                raise ConfigurationError("doctype.desk.pwa.icons : une icône d'au moins 192x192 est exigée pour installer le Desk")
        return replace(base, **out)

    @classmethod
    def defaults(cls, dist_dir: Path) -> "PwaSettings":
        """Les défauts, avec les icônes du build (`icons/icon-192.png`, `icons/icon-512.png`) s'il en a."""
        icons = tuple(
            Icon(path=p, sizes=f"{n}x{n}", purpose="any")
            for n in (192, 512)
            if (p := dist_dir / "icons" / f"icon-{n}.png").is_file()
        )
        return cls(icons=icons)

    def manifest(self) -> dict[str, Any]:
        """Le manifeste tel que le navigateur le lit. Les icônes passent par la route du Desk, relative au manifeste."""
        return {
            "name": self.name,
            "short_name": self.short_name,
            "description": self.description,
            "lang": self.lang,
            "start_url": "./",
            "scope": "./",
            "display": self.display,
            "background_color": self.background_color,
            "theme_color": self.theme_color,
            "icons": [
                {"src": ICON_ROUTE.format(index=n), "sizes": i.sizes, "type": i.media, "purpose": i.purpose or "any"}
                for n, i in enumerate(self.icons)
            ],
        }

    def page_head(self, page: str) -> str:
        """La page d'entrée avec ses balises de tête propres : titre, couleur de thème, icône — et le splash de
        démarrage (logo, nom, fond) : même source de réglages, le build reste identique pour tous les opérateurs.
        Le reste du document est inchangé (la CSP y voit toujours le même script en ligne, donc la même empreinte)."""
        page = re.sub(r"<title>[^<]*</title>", f"<title>{html.escape(self.name)}</title>", page, count=1)
        page = re.sub(r'<meta name="theme-color" content="[^"]*"', f'<meta name="theme-color" content="{self.theme_color}"', page, count=1)
        if self.icons:
            icon = ICON_ROUTE.format(index=0)
            page = re.sub(r'<link rel="icon"[^>]*/>', f'<link rel="icon" href="{icon}" />', page, count=1)
            page = re.sub(r'<link rel="apple-touch-icon"[^>]*/>', f'<link rel="apple-touch-icon" href="{icon}" />', page, count=1)
            # Le splash porte la MÊME icône que la fiche : une seule image de marque à régler.
            page = re.sub(
                r'(<img class="splash-logo"[^>]*?src=")[^"]*(")',
                lambda m: m.group(1) + icon + m.group(2),
                page,
                count=1,
            )
        page = re.sub(
            r'(<span class="splash-name"[^>]*>)[^<]*(</span>)',
            lambda m: m.group(1) + html.escape(self.name) + m.group(2),
            page,
            count=1,
        )
        # Le fond du splash = `background_color` de la fiche (la couleur est validée #rrggbb au chargement).
        # La valeur par défaut (`var(--desk-page-bg)`, le fond de l'app dans les deux thèmes) est remplacée aussi :
        # le fichier source la porte, la page servie porte la couleur de l'opérateur.
        page = re.sub(
            r'(<div id="desk-splash"[^>]*background:)(?:#[0-9a-fA-F]{6}|var\(--desk-page-bg,#ffffff\))',
            rf"\g<1>{self.background_color}",
            page,
            count=1,
        )
        return page


def _largest(sizes: str) -> int:
    if sizes == "any":
        return 10**6  # une icône vectorielle (svg) vaut toutes les tailles
    return max(int(part) for part in sizes.split("x"))


def _icons(raw: Any) -> tuple[Icon, ...]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 10:
        raise ConfigurationError("doctype.desk.pwa.icons doit être une liste de 1 à 10 icônes")
    icons: list[Icon] = []
    for n, entry in enumerate(raw):
        where = f"doctype.desk.pwa.icons[{n}]"
        if not isinstance(entry, Mapping) or set(entry) - ICON_KEYS or "src" not in entry or "sizes" not in entry:
            raise ConfigurationError(f"{where} : il faut « src » et « sizes » (et « purpose » en option)")
        src, sizes = entry["src"], entry["sizes"]
        if not isinstance(src, str) or not src:
            raise ConfigurationError(f"{where}.src doit être un chemin de fichier")
        path = Path(src).expanduser()
        if path.suffix.lower() not in ICON_MEDIA:
            raise ConfigurationError(f"{where}.src : format non accepté (png, jpg, webp, svg ou ico)")
        if not path.is_file():
            raise ConfigurationError(f"{where}.src : fichier introuvable : {src}")
        if not isinstance(sizes, str) or not SIZES.fullmatch(sizes):
            raise ConfigurationError(f"{where}.sizes doit être « 192x192 » ou « any »")
        purpose = entry.get("purpose")
        if purpose is not None and purpose not in PURPOSES:
            raise ConfigurationError(f"{where}.purpose doit être « any » ou « maskable »")
        icons.append(Icon(path=path.resolve(), sizes=sizes, purpose=purpose))
    return tuple(icons)

