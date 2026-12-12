"""Exécuter un calcul HORS de la boucle d'événements, sous un plafond de travaux simultanés.

Le moteur est une application `async` : un calcul qui tient la boucle fait attendre TOUTES les requêtes des autres
utilisateurs, pas seulement celle qui l'a demandé. Deux endroits en ont besoin pour de vrai, et pour la même raison —
ils calculent en C ou en zlib pendant des secondes : le rendu PDF (`features/printing/pdf.py`) et les archives de
sauvegarde (`features/backups/`).

Ce module ne porte QUE le mécanisme, parce qu'il a deux règles qu'on ne devine pas et qu'on ne veut pas réécrire deux
fois (les deux ont coûté une revue, cf. `process/impression.md` et le commentaire de `pdf.off_loop`) :

1. **un sémaphore PAR BOUCLE** : `asyncio.Semaphore` se lie à la boucle qui l'attend, et un seul objet de processus
   lève `RuntimeError` dès qu'une seconde boucle s'en sert (un test par fonction, un worker qui redémarre sa boucle,
   un outil qui appelle `asyncio.run` deux fois). Les clés sont faibles : une boucle qui s'arrête emporte son
   sémaphore ;
2. **la place est rendue quand le FIL a fini**, pas quand l'attente est abandonnée : annuler un `asyncio.to_thread`
   n'arrête pas le fil, et rendre la place tout de suite laisserait le calcul continuer HORS du plafond — une rafale
   de requêtes abandonnées (onglets fermés, délais dépassés) suffisait à dépasser le plafond. L'appelant qui abandonne
   reçoit bien son `CancelledError` ; c'est seulement la PLACE qui reste prise jusqu'au bout du calcul.

Le plafond est par boucle, donc par processus en service (uvicorn n'en tient qu'une) ; plusieurs boucles dans un même
processus sont le fait des tests et des outils, où le cumul n'a pas d'importance.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import Any, Callable, TypeVar

T = TypeVar("T")


class Offloader:
    """Un plafond de calculs SIMULTANÉS hors de la boucle, et la seule porte pour y passer.

    `limit` est un entier, ou une fonction qui le rend : la seconde forme lit la valeur au moment où le sémaphore de la
    boucle est créé, ce qui laisse un test la changer avant le premier calcul (c'est ce que faisait `pdf.render_slot`,
    qui lisait sa constante de module à cet instant précis).
    """

    __slots__ = ("_limit", "_slots")

    def __init__(self, limit: int | Callable[[], int]) -> None:
        self._limit = limit
        self._slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()

    def slot(self) -> asyncio.Semaphore:
        """Le sémaphore de la boucle courante (créé au premier appel) — partagé par tous ses appelants."""
        loop = asyncio.get_running_loop()
        slot = self._slots.get(loop)
        if slot is None:
            limit = self._limit() if callable(self._limit) else self._limit
            slot = self._slots[loop] = asyncio.Semaphore(limit)
        return slot

    async def run(self, work: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """`work` exécuté dans un fil, sous le plafond. Voir la règle 2 du docstring du module pour l'annulation."""
        slot = self.slot()
        await slot.acquire()
        running = asyncio.ensure_future(asyncio.to_thread(work, *args, **kwargs))
        running.add_done_callback(lambda _: slot.release())
        return await asyncio.shield(running)
