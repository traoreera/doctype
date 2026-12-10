"""Le plafond des calculs d'archive, hors de la boucle d'événements.

Construire une archive, la sceller et la relire sont des calculs PURS et LONGS : zlib compresse tout ce que
l'organisation a écrit, `scrypt` est coûteux par construction (§7.1 de `process/sauvegarde.md` : « KDF lent, pas
rapide »), et AES-GCM traverse l'archive entière. Mesuré sur une organisation modeste — 20 000 documents et 157 Mo de
pièces jointes — le zip prend 4,4 s et le scellé 0,4 s : laissés dans la boucle, ils font attendre TOUTES les requêtes
des autres utilisateurs pendant près de cinq secondes. C'est exactement ce qui avait été constaté sur le rendu PDF, et
la réponse est la même porte (`core/offloop.py`, qui porte les deux règles d'annulation et de sémaphore par boucle).

Le plafond est SÉPARÉ de celui des impressions : une archive de plusieurs secondes ne doit pas occuper une des quatre
places de rendu, et réciproquement une rafale d'impressions ne doit pas retarder la sauvegarde de la nuit.

Il vaut 1, et la raison est la MÉMOIRE, pas le processeur : une archive tient en même temps le JSONL, le dictionnaire
des blobs, le zip et le scellé — environ 500 Mo pour l'organisation mesurée, donc plusieurs gigaoctets pour une grosse.
Deux archives simultanées doubleraient ce pic sans rien accélérer, puisqu'un seul fil compresse de toute façon. Les
sauvegardes sont rares : faire la queue est le bon comportement, pas une limitation.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from xcore_doctype.core.offloop import Offloader

T = TypeVar("T")

MAX_PARALLEL_ARCHIVES = 1

_ARCHIVES = Offloader(lambda: MAX_PARALLEL_ARCHIVES)


async def in_thread(work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """`work` (un calcul pur) exécuté dans un fil, sous le plafond des archives. La SEULE porte de cette feature."""
    return await _ARCHIVES.run(work, *args, **kwargs)


def archive_slot() -> Any:
    """Le sémaphore de la boucle courante — exposé pour qu'un test puisse constater le plafond, comme `pdf.render_slot`."""
    return _ARCHIVES.slot()
