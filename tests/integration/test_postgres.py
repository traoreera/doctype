"""D3 / D14 sur PostgreSQL réel : ce que fait `tenancy.isolate_db: true` avec nos tables.

SKIPPED sans `XCORE_DOCTYPE_TEST_PG_URL`. Chaque test recrée un état propre (schémas et table).
"""

from __future__ import annotations

import os

import asyncpg
import pytest

from tests.integration.conftest import boot_host
from xcore_doctype.store.tables import DOCUMENT_TABLE

PG_URL = os.environ.get("XCORE_DOCTYPE_TEST_PG_URL")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not PG_URL, reason="XCORE_DOCTYPE_TEST_PG_URL non défini"),
]


@pytest.fixture
async def pg():
    dsn = PG_URL.replace("postgresql+asyncpg", "postgresql")
    conn = await asyncpg.connect(dsn)

    async def clean():
        await conn.execute(f"DROP TABLE IF EXISTS public.{DOCUMENT_TABLE}")
        for schema in ("default", "acme", "globex"):
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')

    await clean()
    yield conn
    await clean()
    await conn.close()


async def tables_in(conn) -> list[str]:
    rows = await conn.fetch("SELECT table_schema FROM information_schema.tables WHERE table_name = $1", DOCUMENT_TABLE)
    return sorted(r["table_schema"] for r in rows)


async def roundtrip(h):
    for tenant in ("acme", "globex"):
        t = h.token(sub=f"user-{tenant}", tenant=tenant)
        r = await h.http("POST", "/doc/Customer", token=t, tenant=tenant, json={"data": {"customer_name": f"{tenant} SA"}})
        assert r.status_code == 201, r.text
    a = (await h.http("GET", "/list/Customer", token=h.token(tenant="acme"), tenant="acme")).json()
    g = (await h.http("GET", "/list/Customer", token=h.token(sub="b", tenant="globex"), tenant="globex")).json()
    assert [d["data"]["customer_name"] for d in a["items"]] == ["acme SA"]
    assert [d["data"]["customer_name"] for d in g["items"]] == ["globex SA"]


async def test_pg_end_to_end_with_isolate_db_false(tmp_path, pg):
    """Configuration recommandée (D3) : isolation par colonne, pas de search_path."""
    async with boot_host(tmp_path, db_type="postgresql+aio", db_url=PG_URL, isolate_db=False) as h:
        await roundtrip(h)
    assert await tables_in(pg) == ["public"]


@pytest.mark.parametrize("schemas", [(), ("default", "acme", "globex")])
async def test_pg_with_isolate_db_true_is_refused_at_startup(tmp_path, pg, caplog, schemas):
    """D3 : avec ou sans schémas de tenant, le moteur refuse de démarrer, dit quoi changer, et ne crée de table nulle part.

    Jusqu'à xcore 2.10 il démarrait, et HTTP et IPC ne lisaient pas le même schéma (process/spike-phase0.md). Depuis 2.11 la session isolée
    n'expose plus la connexion : le message d'alors conseillait à tort de changer d'adaptateur.
    """
    for schema in schemas:
        await pg.execute(f'CREATE SCHEMA "{schema}"')
    async with boot_host(tmp_path, db_type="postgresql+aio", db_url=PG_URL, isolate_db=True) as h:
        assert (await h.http("GET", "/meta", token=h.token(tenant="acme"), tenant="acme")).status_code == 404  # le plugin n'est pas monté
    assert "tenancy.isolate_db est actif : mettez-le à false" in caplog.text
    assert await tables_in(pg) == []


async def test_pg_isolate_db_false_gives_no_warning(tmp_path, pg, caplog):
    async with boot_host(tmp_path, db_type="postgresql+aio", db_url=PG_URL, isolate_db=False):
        pass
    assert "tenancy.isolate_db est actif" not in caplog.text
