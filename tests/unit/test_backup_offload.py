"""Les calculs d'archive quittent la boucle d'événements (features/backups/offload.py).

Pourquoi ce fichier existe : construire une archive et la sceller sont des calculs PURS et LONGS. Mesuré sur une
organisation modeste — 20 000 documents et 157 Mo de pièces jointes — le zip prend 4,4 s et le scellé 0,4 s. Laissés
dans la boucle, ils font attendre TOUTES les requêtes des autres utilisateurs pendant près de cinq secondes, et le
délai d'un appel IPC (`resources.timeout_seconds: 30` du manifeste) finit par tomber. C'est le défaut que le moteur
avait déjà rencontré sur le rendu PDF, et la porte est la même (`core/offloop.py`).

Les trois règles du MÉCANISME (sémaphore par boucle, place rendue quand le fil a fini, file d'attente au plafond) sont
tenues par les tests du rendu PDF, qui passent par le même `Offloader` : ici on vérifie ce qui est propre aux
sauvegardes — que le chemin réel y passe VRAIMENT, et que leur plafond n'est pas celui des impressions.
"""

from __future__ import annotations

import asyncio
import threading
import time

from xcore_doctype.features.backups import crypto, offload
from xcore_doctype.features.printing import pdf

PHRASE = "une phrase secrète assez longue"


async def test_la_porte_calcule_dans_un_autre_fil_que_la_boucle():
    """Le constat le plus direct : ce qui passe par la porte ne tourne pas dans le fil de la boucle."""
    assert await offload.in_thread(threading.get_ident) != threading.get_ident()


async def test_sceller_laisse_la_boucle_repondre_aux_autres():
    """`scrypt` coûte ~75 ms par construction (§7.1 : « KDF lent, pas rapide »). Pendant ce temps, la boucle doit vivre.

    Mesuré par le COMPORTEMENT : un compteur qui s'incrémente à chaque tour de boucle pendant le scellé. S'il reste à
    zéro, c'est que le scellé a tenu la boucle — exactement ce qu'on corrige.
    """
    ticks = 0
    running = True

    async def ticker() -> None:
        nonlocal ticks
        while running:
            ticks += 1
            await asyncio.sleep(0.001)

    beat = asyncio.create_task(ticker())
    await asyncio.sleep(0)  # le ticker démarre avant le scellé, sinon on mesurerait son propre démarrage
    sealed = await crypto.seal_async(b"contenu", PHRASE)
    running = False
    await beat

    assert crypto.is_archive(sealed)
    assert ticks >= 2, f"la boucle n'a tourné que {ticks} fois pendant le scellé : il la tient encore"


async def test_ouvrir_laisse_aussi_la_boucle_repondre():
    """L'ouverture paie la MÊME dérivation que le scellé : une restauration ne doit pas geler le serveur non plus."""
    sealed = crypto.seal(b"contenu", PHRASE)
    ticks = 0
    running = True

    async def ticker() -> None:
        nonlocal ticks
        while running:
            ticks += 1
            await asyncio.sleep(0.001)

    beat = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    assert await crypto.open_async(sealed, PHRASE) == b"contenu"
    running = False
    await beat
    assert ticks >= 2, f"la boucle n'a tourné que {ticks} fois pendant l'ouverture"


async def test_une_rafale_d_archives_ne_depasse_jamais_le_plafond():
    """Le plafond vaut 1 et la raison est la MÉMOIRE : une archive tient le JSONL, les blobs, le zip et le scellé ensemble.

    Mesuré par le comportement, pas en lisant le sémaphore : chaque travail note combien d'autres sont entrés en même
    temps que lui.
    """
    entered = 0
    peak = 0
    lock = threading.Lock()

    def work() -> None:
        nonlocal entered, peak
        with lock:
            entered += 1
            peak = max(peak, entered)
        time.sleep(0.02)
        with lock:
            entered -= 1

    await asyncio.gather(*(offload.in_thread(work) for _ in range(4)))
    assert peak == offload.MAX_PARALLEL_ARCHIVES == 1


async def test_le_plafond_des_archives_est_separe_de_celui_des_impressions():
    """Une archive de plusieurs secondes ne doit pas prendre une place de rendu, ni attendre qu'une rafale d'impressions finisse.

    On prend TOUTES les places d'impression, puis on demande un calcul d'archive : il doit passer. Partager un seul
    plafond ferait attendre la sauvegarde de la nuit derrière les impressions de la journée.
    """
    renders = pdf.render_slot()
    for _ in range(pdf.MAX_PARALLEL_RENDERS):
        await renders.acquire()
    try:
        assert await asyncio.wait_for(offload.in_thread(lambda: "fait"), timeout=5) == "fait"
    finally:
        for _ in range(pdf.MAX_PARALLEL_RENDERS):
            renders.release()
