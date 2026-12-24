"""La migration de xflows au démarrage, sur une base SQLite qu'un AUTRE écrivain tient.

Le lanceur de migrations ouvre sa propre connexion : elle n'hérite pas de l'attente que l'hôte s'est réglée (`connect_args.timeout`)
et n'attendait le verrou que les 5 s par défaut de sqlite3. Mesuré sur une vraie installation de 30 modules passée de 0.6.2 à 0.8.0 :
au premier démarrage, xauth réconciliait les droits de tous les modules dans la même vague de chargement, la migration échouait sur
« database is locked » et xflow manquait jusqu'au redémarrage suivant. Ici la vraie chaîne Alembic, un vrai verrou, sans réseau."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from types import SimpleNamespace

from sqlalchemy import inspect
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from xcore_doctype.features.instance.manifests import SQLITE_WAIT as ATTENTE_DE_L_HOTE
from xcore_doctype.platform.xflow.src import main as xflows_main
from xcore_doctype.platform.xflow.src.main import Plugin, _migration_url

SQLITE3_PAR_DEFAUT = 5.0  # secondes : `sqlite3.connect(timeout=5.0)`, ce que la connexion du lanceur attendait


def _ce_que_sqlite3_recoit(url: str) -> dict:
    """Les arguments que SQLAlchemy passe à `sqlite3.connect` pour cette URL : c'est là que l'attente doit arriver."""
    parsed = make_url(url)
    return parsed.get_dialect()().create_connect_args(parsed)[1]


def test_la_connexion_du_lanceur_attend_le_verrou_autant_que_l_hote():
    url = _migration_url(make_url("sqlite+aiosqlite:///db.sqlite3"))
    assert make_url(url).database == "db.sqlite3"
    assert _ce_que_sqlite3_recoit(url)["timeout"] == xflows_main.SQLITE_WAIT == ATTENTE_DE_L_HOTE
    # sans elle, sqlite3 garde ses 5 s : rien n'est passé
    assert "timeout" not in _ce_que_sqlite3_recoit("sqlite+aiosqlite:///db.sqlite3")


def test_une_attente_deja_ecrite_dans_l_url_est_respectee_et_postgresql_n_est_pas_touche():
    assert _ce_que_sqlite3_recoit(_migration_url(make_url("sqlite+aiosqlite:///db.sqlite3?timeout=90")))["timeout"] == 90
    pg = make_url("postgresql+asyncpg://erp:secret@127.0.0.1:5432/erp")
    assert _migration_url(pg) == "postgresql+asyncpg://erp:secret@127.0.0.1:5432/erp"


async def test_la_migration_attend_l_ecrivain_qui_tient_la_base_au_lieu_d_echouer(tmp_path, monkeypatch):
    monkeypatch.setenv("MODE", "production")  # un échec de migration y refuse le démarrage : il lèverait ici
    monkeypatch.setattr(xflows_main, "LOCK_RETRIES", 0)  # un seul essai : c'est l'ATTENTE qu'on mesure, pas le nouvel essai
    path = tmp_path / "instance.db"
    tenue = SQLITE3_PAR_DEFAUT + 1.0
    prise = threading.Event()

    def autre_ecrivain():
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("create table droits (n integer)")
        conn.execute("begin immediate")  # le verrou d'écriture, comme une réconciliation de droits en cours
        conn.execute("insert into droits values (1)")
        prise.set()
        time.sleep(tenue)
        conn.execute("commit")
        conn.close()

    ecrivain = threading.Thread(target=autre_ecrivain)
    ecrivain.start()
    await asyncio.to_thread(prise.wait)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    debut = time.monotonic()
    try:
        await Plugin._initialize_tables(SimpleNamespace(), SimpleNamespace(engine=engine))
        attendu = time.monotonic() - debut
        async with engine.connect() as conn:
            tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    finally:
        ecrivain.join()
        await engine.dispose()
    assert attendu >= SQLITE3_PAR_DEFAUT  # elle a attendu plus longtemps que sqlite3 ne l'aurait fait seul
    assert {"alembic_version_xflows", "xflow_webhook_secrets"} <= tables  # ce que la chaîne crée sur une base neuve
