"""Le moteur PDF : la couche MINCE au-dessus de PlutoPrint et de pypdf (process/impression.md §1, §3).

Tout ce qui décide est dans `printing.py`, qui est pur. Ici il n'y a que deux gestes — rendre une chaîne HTML en
PDF, et superposer un fond — et un refus : **le rendu n'accède pas au réseau**.

Les deux paquets sont OPTIONNELS. Absents, l'aperçu HTML continue de fonctionner et seule la route PDF répond
`503 pdf_engine_missing` en nommant le paquet qui manque. C'est ce qui rend l'engagement réversible : rien
d'autre dans le moteur ne dépend de PlutoPrint.

Mesuré le 28 oct. 2026 sur plutoprint 0.23.0 / pypdf 6.21.3, et deux de ces faits comptent pour la conception :

- `@page{size:…;margin:…}` de notre feuille de style **est** suivi (format de page et marges) : `Book()` n'a
  donc aucun réglage de géométrie, et `printing.py` reste la SEULE source de la mise en page. Attention,
  `Book.get_page_size()` rend le défaut du livre et non la taille résolue — c'est `get_page_size_at(0)` et la
  `mediabox` du PDF qui disent vrai, et c'est sur elles que la mesure a été faite.
- une URL `data:` **ne passe pas** par le récupérateur de ressources : refuser TOUT dans `fetch_url` n'empêche
  donc pas une image incorporée de s'imprimer. Le verrou et l'image cohabitent, ce qui n'était pas acquis.
"""

from __future__ import annotations

import asyncio
import io
import weakref
from typing import Any, Callable

from xcore_doctype.core.errors import DoctypeError

MISSING = "pdf_engine_missing"


class PdfEngineMissing(DoctypeError):
    """Le paquet optionnel n'est pas installé : 503, et on NOMME ce qu'il faut installer."""

    def __init__(self, package: str) -> None:
        super().__init__(MISSING, f"L'impression PDF demande le paquet « {package} » (pip install {package})", status=503)


def engine_available() -> bool:
    """PlutoPrint est-il installé ? (L'aperçu HTML ne le demande pas.)"""
    return _module("plutoprint") is not None


def overlay_available() -> bool:
    """pypdf est-il installé ? Il ne sert QU'au fond PDF d'un papier à en-tête : son absence n'empêche pas les autres gabarits d'imprimer."""
    return _module("pypdf") is not None


def _module(name: str) -> Any:
    try:
        return __import__(name)
    except ImportError:  # pragma: no cover - dépend de l'environnement
        return None


def to_pdf(html: str) -> bytes:
    """Le HTML en PDF. Aucun accès réseau : notre récupérateur de ressources refuse TOUT (process/impression.md §6).

    C'est la ceinture en plus de la bretelle — les URL externes sont déjà refusées au chargement du gabarit. Un
    refus ici n'interrompt pas le rendu : PlutoPrint avertit et rend le document sans la ressource (mesuré), ce
    qui est le bon comportement pour une facture : elle sort, même amputée d'une image.
    """
    plutoprint = _module("plutoprint")
    if plutoprint is None:
        raise PdfEngineMissing("plutoprint")

    class _NoNetwork(plutoprint.ResourceFetcher):
        def fetch_url(self, url: str) -> Any:
            raise RuntimeError(f"ressource externe refusée à l'impression : {url[:200]}")

    book = plutoprint.Book()  # la géométrie vient du `@page` de notre feuille de style, mesuré
    book.custom_resource_fetcher = _NoNetwork()
    book.load_html(html)
    out = io.BytesIO()
    book.write_to_pdf_stream(out)
    return out.getvalue()


MAX_PARALLEL_RENDERS = 4
# Un sémaphore PAR BOUCLE : `asyncio.Semaphore` se lie à la boucle qui l'attend, et un seul objet de processus levait
# `RuntimeError` dès qu'une seconde boucle s'en servait (un test par fonction, un worker qui redémarre sa boucle, un outil qui
# appelle `asyncio.run` deux fois). Une boucle qui s'arrête libère son sémaphore avec elle (clés faibles).
_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def render_slot() -> asyncio.Semaphore:
    """Le plafond de rendus SIMULTANÉS, partagé par toute impression de CETTE boucle (celle du moteur comme celle d'un plugin).

    Sans lui, une rafale d'impressions lance un thread et un moteur de rendu par requête, et sature la machine au lieu de faire
    la queue. Le plafond est par boucle, donc par processus en service (uvicorn n'en tient qu'une) ; plusieurs boucles dans un même
    processus sont le fait des tests et des outils, où le cumul n'a pas d'importance.
    """
    loop = asyncio.get_running_loop()
    slot = _slots.get(loop)
    if slot is None:
        slot = _slots[loop] = asyncio.Semaphore(MAX_PARALLEL_RENDERS)
    return slot


async def to_pdf_async(html: str) -> bytes:
    """Le même rendu que `to_pdf`, hors de la boucle d'événements et sous le plafond de `render_slot`.

    `to_pdf` calcule en C pendant des dizaines de millisecondes (une demi-seconde au premier appel, le temps de charger les
    polices), et plusieurs SECONDES sur un document long : appelé tel quel dans une route `async`, il fait attendre toutes les
    requêtes des autres utilisateurs. C'est par ici que passe toute impression d'une route — moteur ou plugin ; `to_pdf` reste
    pour les outils synchrones (CLI, tests).

    La place est rendue quand le FIL a fini, pas quand l'attente est abandonnée (`off_loop`).
    """
    return await off_loop(to_pdf, html)


async def off_loop(render: Callable[..., bytes], *args: Any, **kwargs: Any) -> bytes:
    """`render` exécuté dans un fil, sous le plafond de `render_slot` : c'est par ici que passe TOUT rendu, celui du moteur comme
    celui d'un plugin, pour que le plafond soit le même.

    La place est rendue quand le FIL a fini, pas quand l'attente est abandonnée : annuler un `asyncio.to_thread` n'arrête pas le
    fil, et rendre la place tout de suite laisserait le rendu continuer HORS du plafond — une requête interrompue (un onglet fermé,
    un délai d'attente dépassé) suffisait alors à le dépasser, et une rafale d'abandons à saturer le processus. L'appelant qui
    abandonne reçoit bien son `CancelledError` ; c'est seulement la PLACE qui reste prise jusqu'au bout du rendu.
    """
    slot = render_slot()
    await slot.acquire()
    rendering = asyncio.ensure_future(asyncio.to_thread(render, *args, **kwargs))
    rendering.add_done_callback(lambda _: slot.release())
    return await asyncio.shield(rendering)


def overlay(content: bytes, background: bytes, *, every_page: bool) -> bytes:
    """Superpose `content` SUR `background` (le fond préimprimé de §5), page à page.

    `every_page` : le fond sur toutes les pages ou sur la première seulement. Un fond de plusieurs pages
    s'aligne page à page tant qu'il en reste, puis sa DERNIÈRE page se répète — le cas réel est une page unique,
    et cette règle la couvre sans cas particulier.

    Un fond ILLISIBLE (vide, tronqué, pas un PDF) rend le contenu INCHANGÉ : c'est la règle du papier à en-tête
    absent (`print_service._letterhead`), et pour la même raison — une facture ne devient pas inimprimable parce
    que le fichier de fond est abîmé. Le contenu, lui, vient de notre moteur : son illisibilité serait un défaut
    et doit remonter, donc elle n'est pas rattrapée.
    """
    pypdf = _module("pypdf")
    if pypdf is None:
        raise PdfEngineMissing("pypdf")
    front = pypdf.PdfReader(io.BytesIO(content))
    try:
        back = pypdf.PdfReader(io.BytesIO(background))
        pages_behind = len(back.pages)
    except Exception:  # noqa: BLE001 - pypdf lève des types variés selon l'abîmure ; aucune ne doit empêcher d'imprimer
        return content
    if not pages_behind:
        return content
    writer = pypdf.PdfWriter()
    for i, page in enumerate(front.pages):
        if i and not every_page:
            writer.add_page(page)
            continue
        under = back.pages[min(i, pages_behind - 1)]
        merged = pypdf.PageObject.create_blank_page(width=under.mediabox.width, height=under.mediabox.height)
        merged.merge_page(under)  # le fond dessous...
        merged.merge_page(page)  # ...notre contenu dessus
        writer.add_page(merged).compress_content_streams()  # la fusion DÉCOMPRESSE les flux : on les recompresse
    # Le fond, ses polices et ses images étaient recopiés à CHAQUE page : une facture de 3 pages pesait 121 Ko pour
    # 24 Ko de contenu et 6 Ko de fond (mesuré). Les objets identiques ne sont plus écrits qu'une fois.
    writer.compress_identical_objects()  # doublons ET objets orphelins (les défauts)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
