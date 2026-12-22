"""Mesure des lectures d'une prévision de trésorerie sur un grand volume (traoreera/doctype#103).

    poetry run python -m scripts.bench_treasury --rows 100000 [--url postgresql+asyncpg://user@host:port/base_jetable]

Sans `--url`, une base SQLite temporaire. La base donnée doit être VIDE et jetable : le script refuse une base qui a déjà des tables du
moteur. Le type mesuré n'a rien de métier : un montant exact, une échéance, un sens, un compte. Chaque lecture passe par
`DocumentService`, comme une requête d'utilisateur, et son résultat est comparé à un oracle calculé à l'insertion.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import statistics
import tempfile
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import inspect, insert, text
from xcore.configurations.sections import DatabaseConfig
from xcore.services.database.adapters.async_sql import AsyncSQLAdapter

from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.security.context import RequestContext
from xcore_doctype.store.tables import build_system_tables

FLOW = {
    "schema_version": 1, "name": "Flow", "module": "bench",
    "fields": [
        {"fieldname": "due_date", "fieldtype": "Date", "required": True},
        {"fieldname": "direction", "fieldtype": "Select", "options": ["in", "out"], "required": True},
        {"fieldname": "account", "fieldtype": "Text"},
        {"fieldname": "amount", "fieldtype": "Currency", "options": "XOF", "decimals": 2, "required": True},
    ],
}
START = date(2025, 1, 1)
CTX = RequestContext("acme", {"sub": "alice", "permissions": ["bench:flow:read"]}, "http")


class Quiet:
    def __getattr__(self, _):
        return lambda *a, **k: None


async def fill(db, tables, rows: int):
    rng, now = random.Random(103), datetime.now(UTC)
    months, accounts = defaultdict(Decimal), defaultdict(Decimal)
    async with db.session() as s:
        for tenant, count in (("other", rows // 10), ("acme", rows)):  # une autre organisation, que rien ne doit compter
            batch = []
            for i in range(count):
                due = (START + timedelta(days=rng.randrange(730))).isoformat()
                way, account = rng.choice(("in", "out")), f"A{rng.randrange(200):03d}"
                amount = Decimal(rng.randrange(1, 10**9)) / 100
                if tenant == "acme":
                    months[due[:7], way] += amount
                    accounts[account] += amount
                batch.append({
                    "tenant_id": tenant, "doctype": "Flow", "name": f"F{i:07d}", "owner": "alice", "creation": now, "modified": now, "version": 1,
                    "docstatus": 0, "data": {"due_date": due, "direction": way, "account": account, "amount": f"{amount:.2f}"},
                })
                if len(batch) == 2000:
                    await s.execute(insert(tables.documents), batch)
                    batch = []
            if batch:
                await s.execute(insert(tables.documents), batch)
        await s.commit()
    async with db.session() as s:
        await s.execute(text("ANALYZE"))
        await s.commit()
    return months, accounts


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=100_000)
    ap.add_argument("--url")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        url = a.url or f"sqlite+aiosqlite:///{tmp}/bench.db"
        db = AsyncSQLAdapter("bench", DatabaseConfig(name="bench", type="postgresql+aio" if a.url else "sqlite+aio", url=url))
        await db.connect()
        tables = build_system_tables()
        async with db.session() as s:
            conn = await s.connection()
            if any(t.startswith("xdt_") for t in await conn.run_sync(lambda c: inspect(c).get_table_names())):
                raise SystemExit("cette base a déjà des tables xdt_* : donnez une base vide et jetable")
            await conn.run_sync(tables.metadata.create_all)
            await s.commit()
        registry = DocTypeRegistry()
        registry.register(parse_definition(FLOW))
        svc = DocumentService(registry, db, tables, Quiet())
        t = time.perf_counter()
        months, accounts = await fill(db, tables, a.rows)
        print(f"{'PostgreSQL' if a.url else 'SQLite'}, {a.rows} documents (remplis en {time.perf_counter() - t:.0f} s)")
        month = {"due_date": ["between", ["2025-06-01", "2025-06-30"]]}

        cases = {
            "matrice mois × sens (aggregate)": lambda: svc.aggregate(CTX, "Flow", group_by="due_date", group_by2="direction", bucket="month", metrics=["sum:amount"], limit=5000),
            "sens, sur un mois (aggregate)": lambda: svc.aggregate(CTX, "Flow", group_by="direction", metrics=["sum:amount"], filters=month),
            "somme exacte (sum)": lambda: svc.sum(CTX, "Flow", "amount"),
            "somme exacte par compte (sum by)": lambda: svc.sum(CTX, "Flow", "amount", by="account"),
            "somme exacte d'un mois (sum)": lambda: svc.sum(CTX, "Flow", "amount", month),
            "documents d'un mois (find)": lambda: svc.find(CTX, "Flow", month),
            "page de 50 par échéance (list)": lambda: svc.list(CTX, "Flow", order_by="due_date", limit=50),
        }
        got = {}
        for label, run in cases.items():
            times = []
            for _ in range(3):
                t = time.perf_counter()
                got[label] = await run()
                times.append(time.perf_counter() - t)
            print(f"  {label:<36} {statistics.median(times) * 1000:7.0f} ms")
        assert got["somme exacte (sum)"] == sum(accounts.values()), "somme fausse"
        assert got["somme exacte par compte (sum by)"] == dict(accounts), "somme par compte fausse"
        june = sum(v for (m, _), v in months.items() if m == "2025-06")
        assert got["somme exacte d'un mois (sum)"] == june, "somme du mois fausse"
        # L'agrégat additionne en SQL : exact sur PostgreSQL (NUMERIC), en double sur SQLite. Seul `sum` est exact partout.
        cells = {tuple(r["key"]): Decimal(r["values"][0]) for r in got["matrice mois × sens (aggregate)"]["rows"]}
        assert cells.keys() == months.keys(), "cases manquantes"
        off = max(abs(cells[k] - months[k]) for k in months)
        assert off <= (Decimal(0) if a.url else Decimal("0.01")), f"matrice fausse de {off}"
        print(f"  {len(cells)} cases, écart le plus grand avec l'oracle : {off}")
        await db.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
