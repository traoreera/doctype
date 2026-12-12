"""Dump/restauration bruts de `Query` (features/backups) : aller-retour d'une organisation à une autre, sur SQLite et PostgreSQL.

On n'y teste PAS le chiffrement ni le format d'archive (voir `test_backup_crypto.py` et, plus tard, le service) : seulement que
les lignes ressortent identiques, que `tenant_id` est réécrit avec le tenant de l'appelant, que les dates repartent en ISO et
reviennent en `datetime`, et que `xdt_version.id` — la seule clé que la base se réattribue — n'est pas rejoué tel quel.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from tests.conftest import make_ctx
from xcore_doctype.store.q_backup import BACKUP_TABLES
from xcore_doctype.store.query import Query, StoredDoc

SOURCE, DEST = "acme", "globex"


async def _seed(q: Query) -> None:
    await q.insert("Customer", "alice", {"customer_name": "Alice", "since": "2026-01-02"})
    await q.insert("Customer", "bob", {"customer_name": "Bob", "vip": True})
    await q.insert("Order", "o-1", {"lines": [{"item": "X", "qty": "1.5"}]})
    await q.next_number("Customer", "C-{####}")
    await q.next_number("Customer", "C-{####}")
    await q.put_saved_view(
        "Customer", "vue", owner="alice", label="Vues", kind="list", config={"columns": ["customer_name"]}, is_default=True
    )
    await q.put_override("form", "Customer", owner="alice", config={"label": "Client"})
    await q.add_version(
        "Customer", "alice", version=1, action="create", user="alice", doc_owner="alice",
        changes={"customer_name": {"old": None, "new": "Alice"}},
    )
    await q.add_comment("Customer", "alice", "bonjour")
    await q.add_assignment("Customer", "alice", assignee="bob", description="relancer", due_date="2026-12-01")
    await q.add_file(
        "f" * 32, doctype="Customer", fieldname="_attachment", filename="a.pdf", content_type="application/pdf", size=3,
        namespace="n", blob_id="blob", stored_name="stored",
    )
    await q.add_attachment("Customer", "alice", "f" * 32)
    await q.add_tag("Customer", "alice", "Urgent")
    await q.put_share("Customer", "alice", "bob", write=True)
    now = datetime.now(UTC)
    stored = StoredDoc("Customer", "gone", {"customer_name": "Disparu"}, "alice", now, now, 1)
    await q.put_trash(stored, deleted_by="alice", files=["a" * 32])


async def _dump_all(q: Query) -> dict[str, Any]:
    data: dict[str, Any] = {"documents": await q.dump_documents_by_doctype()}
    for name in BACKUP_TABLES:
        data[name] = await q.dump_table(name)
    return data


async def _restore_all(q: Query, data: dict[str, Any]) -> None:
    for rows in data["documents"].values():
        await q.restore_table("documents", rows)
    for name in BACKUP_TABLES:
        await q.restore_table(name, data[name])


def _normalise(data: dict[str, Any], tenant: str) -> dict[str, Any]:
    """Retire ce qui DOIT différer entre deux organisations : `tenant_id`, et l'`id` d'historique réattribué par la base."""
    out: dict[str, Any] = {"documents": {}}
    for doctype, rows in data["documents"].items():
        out["documents"][doctype] = [{k: v for k, v in row.items() if k != "tenant_id"} for row in rows]
    for name in BACKUP_TABLES:
        out[name] = [
            {k: v for k, v in row.items() if k != "tenant_id" and not (name == "versions" and k == "id")}
            for row in data[name]
        ]
    return out


@pytest.fixture
async def store(db, tables):
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        await _seed(q)
        await session.commit()
    yield db, tables


async def test_round_trip_between_two_organisations(store):
    db, tables = store
    async with db.session() as session:
        source = Query(session, make_ctx(SOURCE, user="alice"), tables)
        dumped = await _dump_all(source)
    assert set(dumped["documents"]) == {"Customer", "Order"}
    assert len(dumped["documents"]["Customer"]) == 2
    for name in BACKUP_TABLES:
        assert all(row["tenant_id"] == SOURCE for row in dumped[name]), name

    async with db.session() as session:
        dest = Query(session, make_ctx(DEST, user="bob"), tables)
        await _restore_all(dest, dumped)
        await session.commit()

    async with db.session() as session:
        dest = Query(session, make_ctx(DEST, user="bob"), tables)
        back = await _dump_all(dest)
    for name in BACKUP_TABLES:
        assert all(row["tenant_id"] == DEST for row in back[name]), name
    assert _normalise(back, DEST) == _normalise(dumped, SOURCE)


async def test_a_dump_serialises_dates_as_iso_and_keeps_text_dates(store):
    db, tables = store
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        docs = await q.dump_table("documents")
        assignments = await q.dump_table("assignments")
    created = {row["name"]: row for row in docs}["alice"]
    assert isinstance(created["creation"], str) and "T" in created["creation"]
    # `due_date` est une colonne TEXTE « AAAA-MM-JJ » : elle ne doit pas être relue comme un datetime.
    assert assignments[0]["due_date"] == "2026-12-01"


async def test_restore_into_a_used_tenant_does_not_touch_the_source(store):
    db, tables = store
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        before = await _dump_all(q)

    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        await q.insert("Customer", "existing", {"customer_name": "Déjà là"})
        await q.restore_table("documents", before["documents"]["Customer"])
        await session.commit()

    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        assert await _dump_all(q) == before


async def test_unknown_table_is_refused(store):
    db, tables = store
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        with pytest.raises(KeyError):
            await q.dump_table("nope")
        with pytest.raises(KeyError):
            await q.restore_table("nope", [])
        with pytest.raises(KeyError):
            await q.table_count("nope")
