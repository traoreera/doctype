"""Les index déclarés par un DocType (`indexes:`) : ce que le chargement refuse, ce que la base reçoit, et la preuve qu'elle s'en SERT.

Les preuves portent sur les instructions que `Query` émet vraiment, rejouées sous EXPLAIN : un index que personne ne lit ne se voit
nulle part ailleurs, tout répond juste et reste lent.
"""

import asyncio
import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import event, inspect, text

from tests.conftest import make_ctx
from xcore_doctype.core.builder import CompiledDocType
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.core.schema.index_def import _entry_bytes
from xcore_doctype.security.permissions import Scope
from xcore_doctype.store.indexes import LINKS_INDEX, IndexKeeper, document_indexes, owner_prefix
from xcore_doctype.store.query import Query
from xcore_doctype.store.tables import DOCUMENT_TABLE, LIST_INDEX, TENANT_DOCTYPE

EVERYTHING = Scope.everything("read")
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def entry(name="Ledger-Entry 2", *, indexes=(("account", "posting_date"), ("voucher_no",)), **extra):
    return {
        "schema_version": 1, "name": name, "module": "sales",
        "fields": [
            {"fieldname": "account", "fieldtype": "Link", "options": "Compte"},
            {"fieldname": "posting_date", "fieldtype": "Date"},
            {"fieldname": "voucher_type", "fieldtype": "Text"},
            {"fieldname": "party", "fieldtype": "Link", "options": "Tiers"},
            {"fieldname": "voucher_no", "fieldtype": "DynamicLink", "options": "voucher_type"},
            {"fieldname": "debit", "fieldtype": "Decimal", "decimals": 2},
            {"fieldname": "rank", "fieldtype": "Int"},
            {"fieldname": "status", "fieldtype": "Select", "options": ["Ouvert", "Clos"]},
            {"fieldname": "email", "fieldtype": "Text", "format": "email"},
            {"fieldname": "url", "fieldtype": "Text", "format": "url"},
            {"fieldname": "label", "fieldtype": "Text"},
            {"fieldname": "secret", "fieldtype": "Password"},
            {"fieldname": "closed", "fieldtype": "Boolean"},
        ],
        "indexes": [list(i) for i in indexes], **extra,
    }


def compiled(*args, **kwargs):
    return CompiledDocType.compile(parse_definition(entry(*args, **kwargs)))


# ── La déclaration ────────────────────────────────────────────
@pytest.mark.parametrize("indexes, reason", [
    ([["absent"]], "champ inconnu"),
    ([["label"]], "texte libre"),
    ([["url"]], "texte libre"),
    ([["debit"]], "Decimal ne s'indexe pas"),
    ([["secret"]], "Password ne s'indexe pas"),
    ([["closed"]], "Boolean ne s'indexe pas"),
    ([["account", "account"]], "deux fois"),
    ([["account"], ["account", "posting_date"]], "déjà servi"),
    ([["account"], ["account"]], "déjà servi"),
    ([["account", "voucher_no", "party", "email"]], "taille"),
    ([[]], "at least 1 item"),
    ([["status"], ["voucher_no"], ["party"], ["posting_date"], ["account"], ["email"], ["creation"]], "at most 6 items"),
])
def test_a_useless_or_dangerous_index_is_refused_at_load(indexes, reason):
    with pytest.raises(InvalidDefinition) as refused:
        parse_definition(entry(indexes=indexes))
    assert reason in str(refused.value)


@pytest.mark.parametrize("change", [
    {"istable": True, "module": None}, {"single": True}, {"source": "ailleurs.liste"},
], ids=["istable", "single", "source"])
def test_a_type_without_a_list_of_documents_has_no_index(change):
    raw = {k: v for k, v in (entry(indexes=[["posting_date"]]) | change).items() if v is not None}
    raw["fields"] = [f for f in raw["fields"] if f["fieldname"] == "posting_date"]
    with pytest.raises(InvalidDefinition, match="indexes: réservé"):
        parse_definition(raw)


def test_system_columns_and_bounded_texts_are_accepted():
    parse_definition(entry(indexes=[["status", "modified"], ["docstatus", "posting_date"], ["email"], ["owner"]]))


def test_an_index_has_four_fields_at_most_and_a_type_six_indexes():
    many = ["account", "posting_date", "party", "status", "email"]
    parse_definition(entry(indexes=[many[1:]]))
    with pytest.raises(InvalidDefinition):
        parse_definition(entry(indexes=[many]))
    six = [[f] for f in (*many, "voucher_no")]
    parse_definition(entry(indexes=six))
    with pytest.raises(InvalidDefinition):
        parse_definition(entry(indexes=[*six, ["owner"]]))


def test_the_place_of_each_field_is_counted_at_its_worst():
    """Compter trop court laisserait PostgreSQL refuser un enregistrement : une lettre prend jusqu'à 4 octets, une organisation ajoute ses valeurs."""
    long = "é" * 200
    fields = [
        {"fieldname": "lien", "fieldtype": "Link", "options": "Compte"}, {"fieldname": "jour", "fieldtype": "Date"},
        {"fieldname": "heure", "fieldtype": "Time"}, {"fieldname": "teinte", "fieldtype": "Color"},
        {"fieldname": "court", "fieldtype": "Select", "options": ["A"]}, {"fieldname": "large", "fieldtype": "Select", "options": [long]},
        {"fieldname": "mail", "fieldtype": "Text", "format": "email"},
    ]
    defn = parse_definition({"schema_version": 1, "name": "T", "module": "sales", "fields": fields})
    place = {f["fieldname"]: _entry_bytes(defn, f["fieldname"]) for f in fields} | {n: _entry_bytes(defn, n) for n in ("owner", "workflow_state")}
    worst = {"lien": 4 * 140, "jour": 10, "heure": 8, "teinte": 7, "court": 4 * 80, "large": 400, "mail": 4 * 254, "owner": 4 * 255, "workflow_state": 4 * 60}
    assert {n: size for n, size in place.items() if size < worst[n]} == {}


# ── La base ───────────────────────────────────────────────────
class Log:
    def __init__(self):
        self.warnings = []

    def info(self, message, **fields): ...

    def warning(self, message, **fields):
        self.warnings.append((message, fields))


def keeper(db, *types, log=None):
    return IndexKeeper(db, db.engine.dialect.name, lambda: [t.definition for t in types], log, delay=0)


async def names(db):
    async with db.session() as session:
        rows = await session.execute(text(
            f"SELECT indexname FROM pg_indexes WHERE tablename = '{DOCUMENT_TABLE}'" if db.engine.dialect.name == "postgresql"
            else f"SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = '{DOCUMENT_TABLE}'"))
        return set(rows.scalars())


def mine(found, t):
    return sorted(n for n in found if n.startswith(owner_prefix(t.definition.name)))


async def test_the_declared_indexes_are_created_once(db, tables):
    t = compiled()
    created, dropped = await keeper(db, t).apply()
    assert len(mine(created, t)) == 2 and not dropped
    assert set(created) <= await names(db) and all(len(n) <= 63 for n in created)
    assert await keeper(db, t).apply() == ([], [])


async def test_a_changed_declaration_replaces_the_index_and_an_absent_type_keeps_its_own(db, tables):
    one, other = compiled("Un"), compiled("Autre")
    await keeper(db, one, other).apply()
    before = await names(db)
    changed = compiled("Un", indexes=[["account", "posting_date"], ["status"]])
    created, dropped = await keeper(db, changed).apply()  # « Autre » n'est pas chargé : ses documents, eux, sont toujours là
    assert len(created) == 1 and "status" in created[0]
    assert len(dropped) == 1 and "voucher_no" in dropped[0]
    assert mine(await names(db), other) == mine(before, other) != []
    left = mine(await names(db), one)
    created, dropped = await keeper(db, compiled("Un", indexes=[])).apply()
    assert not created and sorted(dropped) == left and len(left) == 2


async def test_an_older_database_gets_the_engine_s_indexes_and_loses_the_retired_ones(db, tables):
    async with db.session() as session:
        await session.execute(text(f"DROP INDEX {LIST_INDEX}"))
        await session.execute(text(f"CREATE INDEX ix_xdt_document_list ON {DOCUMENT_TABLE} (tenant_id, doctype, modified)"))
        if db.engine.dialect.name == "postgresql":
            await session.execute(text(f"CREATE INDEX ix_xdt_document_data_gin ON {DOCUMENT_TABLE} USING gin (data)"))
    await keeper(db).apply()
    found = await names(db)
    assert LIST_INDEX in found and not found & {"ix_xdt_document_list", "ix_xdt_document_data_gin"}
    assert (LINKS_INDEX in found) == (db.engine.dialect.name == "postgresql")


async def test_a_refused_index_is_logged_and_stops_nothing(db, tables, monkeypatch):
    t, log = compiled(), Log()
    k = keeper(db, t, log=log)
    execute = k._execute

    async def broken(name, *ddl):
        return await execute(name, *(["CREATE INDEX nulle part"] if "voucher_no" in name else ddl))

    monkeypatch.setattr(k, "_execute", broken)
    created, _ = await k.apply()
    assert len(mine(created, t)) == 1
    assert [m for m, _ in log.warnings] == ["document index not updated"] and "voucher_no" in log.warnings[0][1]["index"]


async def test_close_requests_make_one_pass_and_a_late_one_is_not_lost(db, tables, monkeypatch):
    types = [compiled("Un")]
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [t.definition for t in types], delay=0.05)
    passes, apply = [], k.apply

    async def counted():
        passes.append(1)
        result = await apply()
        if len(passes) == 1:  # un plugin se charge PENDANT la première passe
            types.append(compiled("Deux"))
            k.request()
        return result

    monkeypatch.setattr(k, "apply", counted)
    for _ in range(5):
        k.request()
    await k.settled()
    assert len(passes) == 2 and mine(await names(db), types[1])


async def test_an_index_that_could_not_be_dropped_is_tried_again_and_a_refused_creation_is_not(db, tables, monkeypatch):
    """Un index à retirer qui reste fait refuser, sous PostgreSQL, une longue valeur que le type chargé permet désormais."""
    await keeper(db, compiled("Un")).apply()
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [compiled("Un", indexes=[]).definition], delay=0.01, retry=0.01)
    execute, tries = k._execute, []

    async def busy(name, *ddl):
        if ddl[0].startswith("DROP") and tries.append(name) is None and len(tries) <= 3:
            return await execute(name, "DROP INDEX nulle part")
        return await execute(name, *ddl)

    monkeypatch.setattr(k, "_execute", busy)
    k.request()
    await k.settled()
    assert len(tries) == 5 and not mine(await names(db), compiled("Un"))

    tries.clear()
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [compiled("Un").definition], delay=0.01, retry=0.01)
    execute = k._execute

    async def refused(name, *ddl):
        if "voucher_no" not in name:
            return await execute(name, *ddl)
        tries.append(name)
        return await execute(name, "CREATE INDEX nulle part")

    monkeypatch.setattr(k, "_execute", refused)
    k.request()
    await k.settled()
    assert len(tries) == 1


async def test_a_new_request_does_not_wait_for_the_next_try_and_a_closed_keeper_starts_nothing(db, tables, monkeypatch):
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [], delay=0.01, retry=3600)
    passes = []

    async def apply():
        passes.append(1)
        if len(passes) > 1:
            k._unfinished = False

    monkeypatch.setattr(k, "apply", apply)
    k.request()
    while not passes:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    k.request()
    await asyncio.wait_for(k.settled(), 5)
    assert len(passes) == 2
    await k.close()
    k.request()
    assert k._task.done()


async def test_a_pass_that_fails_whole_is_logged_and_done_again(db, tables, monkeypatch):
    log = Log()
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [compiled().definition], log, delay=0.01, retry=0.01)
    existing, calls = k._existing, []

    async def down():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("base injoignable")
        return await existing()

    monkeypatch.setattr(k, "_existing", down)
    k.request()
    await k.settled()
    assert [m for m, _ in log.warnings] == ["document indexes not checked"] and len(mine(await names(db), compiled())) == 2


async def test_nothing_is_created_while_the_host_is_still_loading_its_plugins(db, tables):
    """Vu sur une vraie base : la pose tenait SQLite pendant la migration d'un autre plugin, qui ne se chargeait pas."""
    t = compiled()
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [t.definition], delay=0, hold=60)
    for _ in range(3):  # trois plugins apportent leurs types
        k.request()
        await asyncio.sleep(0.05)
    assert not mine(await names(db), t)
    await k.booted()
    await asyncio.wait_for(k.settled(), 10)
    assert len(mine(await names(db), t)) == 2
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [compiled(indexes=[]).definition], delay=0, hold=0.1)
    k.request()  # le moteur seul se recharge : rien n'annoncera la fin, le calme suffit
    await asyncio.wait_for(k.settled(), 10)
    assert not mine(await names(db), t)


async def test_closing_stops_the_pass_and_waits_for_its_end(db, tables, monkeypatch):
    k = IndexKeeper(db, db.engine.dialect.name, lambda: [], delay=0)
    started, ended = asyncio.Event(), []

    async def apply():
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.02)
            ended.append(1)

    monkeypatch.setattr(k, "apply", apply)
    k.request()
    await asyncio.wait_for(started.wait(), 5)
    await k.close()
    assert ended == [1]


async def test_the_former_list_index_stays_until_the_new_one_is_there(db, tables, monkeypatch):
    async with db.session() as session:
        await session.execute(text(f"DROP INDEX {LIST_INDEX}"))
        await session.execute(text(f"CREATE INDEX ix_xdt_document_list ON {DOCUMENT_TABLE} (tenant_id, doctype)"))
    k = keeper(db)
    execute = k._execute

    async def refused(name, *ddl):
        return await execute(name, *(["CREATE INDEX nulle part"] if name == LIST_INDEX else ddl))

    monkeypatch.setattr(k, "_execute", refused)
    await k.apply()
    assert "ix_xdt_document_list" in await names(db)
    await keeper(db).apply()
    assert "ix_xdt_document_list" not in await names(db)


async def test_sqlite_gets_fresh_statistics_at_every_pass(db, tables):
    if db.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL refait ses statistiques de lui-même (autovacuum)")
    t = compiled()
    await keeper(db, t).apply()
    await fill(db, tables, t, more=1500)
    assert await keeper(db, t).apply() == ([], [])
    async with db.session() as session:
        rows = (await session.execute(text("SELECT stat FROM sqlite_stat1 WHERE idx LIKE 'xdx%'"))).scalars().all()
    assert rows and all(int(r.split()[0]) > 1000 for r in rows)


async def test_a_new_base_that_fills_gets_its_statistics_without_a_restart(db, tables, monkeypatch):
    if db.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL refait ses statistiques de lui-même (autovacuum)")
    monkeypatch.setattr("xcore_doctype.store.indexes.STATISTICS_EVERY", 0.05)
    t = compiled()
    k = IndexKeeper(db, "sqlite", lambda: [t.definition], delay=0)
    k.request()
    await k.settled()
    await fill(db, tables, t, more=1500)
    for _ in range(100):
        await asyncio.sleep(0.05)
        async with db.session() as session:
            rows = (await session.execute(text("SELECT stat FROM sqlite_stat1 WHERE idx LIKE 'xdx%'"))).scalars().all()
        if rows and all(int(r.split()[0]) > 1000 for r in rows):
            break
    else:
        pytest.fail("les statistiques ne se refont pas")
    await k.close()
    assert k._statistics.done()


async def test_the_indexes_of_a_plugin_that_left_do_not_bind_an_organisation_s_type_of_the_same_name(db, tables):
    left, other = compiled("Contrat"), compiled("Autre")
    await keeper(db, left, other).apply()
    await keeper(db).apply()
    assert len(mine(await names(db), left)) == 2
    async with db.session() as session:
        await Query(session, make_ctx("acme"), tables).put_override(TENANT_DOCTYPE, "Contrat", owner="org", config={"definition": {}})
    await keeper(db).apply()
    assert not mine(await names(db), left) and len(mine(await names(db), other)) == 2


async def test_a_restore_is_not_refused_by_an_index_declared_since(db, tables):
    """L'archive garde les valeurs d'avant la définition actuelle : ici un texte autrefois libre, devenu un lien indexé."""
    t = compiled()
    await fill(db, tables, t)
    async with db.session() as session:
        q = Query(session, make_ctx("acme"), tables)
        rows = await q.dump_table("documents")
    odd = "".join(chr(0x4E00 + (i * 7919) % 20000) for i in range(4000))
    rows[0]["data"] = {**rows[0]["data"], "account": odd}
    await keeper(db, t, compiled("Autre")).apply()
    async with db.session() as session:
        q = Query(session, make_ctx("reprise"), tables)
        assert await q.restore_table("documents", rows) == len(rows)
    async with db.session() as session:
        assert (await Query(session, make_ctx("reprise"), tables).get(t.definition.name, rows[0]["name"], scope=EVERYTHING)).data["account"] == odd
    found = await names(db)
    assert len(mine(found, compiled("Autre"))) == 2
    assert len(mine(found, t)) == (0 if db.engine.dialect.name == "postgresql" else 2)
    log = Log()
    await keeper(db, t, log=log).apply()  # la base refuse celui que la vieille valeur dépasse, et repose l'autre
    assert db.engine.dialect.name == "sqlite" or (len(log.warnings) == 1 and len(mine(await names(db), t)) == 1)


async def test_dropping_an_index_behind_a_long_reading_does_not_freeze_the_others(db, tables):
    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite n'a pas de file d'attente de verrous")
    await keeper(db, compiled("Un")).apply()
    log = Log()
    async with db.session() as reading:
        await reading.execute(text(f"SELECT count(*) FROM {DOCUMENT_TABLE}"))
        started = time.perf_counter()
        _, dropped = await keeper(db, compiled("Un", indexes=[]), log=log).apply()
        assert not dropped and len(log.warnings) == 2 and time.perf_counter() - started < 3
    assert len((await keeper(db, compiled("Un", indexes=[])).apply())[1]) == 2


async def test_the_indexes_are_found_when_the_tables_are_not_in_the_first_schema(db, tables):
    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite n'a pas de schémas")
    await keeper(db, compiled("Un")).apply()
    async with db.session() as session:
        await session.execute(text("CREATE SCHEMA IF NOT EXISTS devant"))
        await session.execute(text("SET LOCAL search_path = devant, public"))
        assert LIST_INDEX in await document_indexes(session)
        await session.execute(text("DROP SCHEMA devant"))


async def test_a_writer_gets_its_turn_between_two_indexes(db, tables, monkeypatch):
    if db.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL met les écrivains en file")
    pauses, real = [], asyncio.sleep

    async def sleep(seconds):
        pauses.append(seconds)
        await real(0)

    monkeypatch.setattr("xcore_doctype.store.indexes.asyncio.sleep", sleep)
    created, _ = await keeper(db, compiled()).apply()
    assert len([p for p in pauses if p >= 0.2]) == len(created) == 2


async def test_under_row_security_only_the_list_s_index_is_kept(db, tables):
    """PostgreSQL ne se sert d'aucun index sur du JSON sous une politique de sécurité : ils ne feraient que ralentir les écritures."""
    t = compiled()
    await keeper(db, t).apply()
    await IndexKeeper(db, db.engine.dialect.name, lambda: [t.definition], rls=db.engine.dialect.name == "postgresql").apply()
    found = await names(db)
    assert LIST_INDEX in found
    assert db.engine.dialect.name == "sqlite" or (not mine(found, t) and LINKS_INDEX not in found)


async def test_the_query_layer_leaves_the_engine_s_metadata_alone(db, tables):
    await keeper(db, compiled()).apply()
    assert {i.name for i in tables.documents.indexes} == {LIST_INDEX}
    async with db.engine.connect() as connection:
        assert DOCUMENT_TABLE in await connection.run_sync(lambda c: inspect(c).get_table_names())


# ── L'usage ───────────────────────────────────────────────────
ROWS = [
    {"account": f"C{i % 7}", "posting_date": f"2026-0{1 + i % 9}-15", "voucher_type": "Facture", "voucher_no": f"F-{i // 3}", "debit": f"{i}.50",
     "rank": 2**40 + i, "status": "Ouvert" if i % 2 else "Clos"}
    for i in range(120)
] + [{"account": "C1"}, {"posting_date": "2026-03-01"}, {}]


async def fill(db, tables, t, tenant="acme", more=0):
    async with db.session() as session:
        q = Query(session, make_ctx(tenant), tables)
        if more:  # de quoi rendre un parcours complet coûteux, pour les preuves d'usage
            await q.insert(t.definition.name, "Z", {})
            filler = [{"tenant_id": tenant, "doctype": t.definition.name, "name": f"Z-{i}", "data": {"account": f"A{i}", "posting_date": "2024-01-01",
                       "voucher_type": "Facture", "voucher_no": f"Z-{i}", "debit": "1.00"}, "owner": "u", "creation": NOW, "modified": NOW,
                       "version": 1} for i in range(more)]
            await session.execute(tables.documents.insert(), filler)
        for i, data in enumerate(ROWS):
            await q.insert(t.definition.name, f"E-{i:03}", data)


async def plans(db, tables, read):
    """Ce que la base prévoit pour chaque instruction que `read(q)` émet."""
    seen = []

    def remember(connection, cursor, statement, parameters, context, many):
        seen.append((statement, parameters))

    postgres = db.engine.dialect.name == "postgresql"
    async with db.session() as session:
        event.listen(db.engine.sync_engine, "before_cursor_execute", remember)
        try:
            await read(Query(session, make_ctx(), tables))
        finally:
            event.remove(db.engine.sync_engine, "before_cursor_execute", remember)
        connection = await session.connection()
        out = []
        if postgres:
            await connection.exec_driver_sql("SET LOCAL enable_seqscan = off")  # si peu de lignes : tout lire serait le bon choix
        for statement, parameters in seen:
            rows = await connection.exec_driver_sql(("EXPLAIN " if postgres else "EXPLAIN QUERY PLAN ") + statement, tuple(parameters))
            out.append("\n".join(str(r[0] if postgres else r[3]) for r in rows))
        return out


def reading(t, filters, **options):
    options = {"order_by": "name", "descending": False, "limit": 50, "scope": EVERYTHING, **options}
    return {"filters": {k: t.coerce_filter(k, v) for k, v in filters.items()}, **options}


@pytest.mark.parametrize("filters, wanted", [
    ({"account": "C3"}, "account_posting_date"),
    ({"account": "C3", "posting_date": ["between", ["2026-02-01", "2026-04-30"]]}, "account_posting_date"),
    ({"account": ["in", ["C3", "C4"]], "posting_date": [">=", "2026-02-01"]}, "account_posting_date"),
    ({"voucher_no": "F-9", "status": "Clos"}, "voucher_no"),
], ids=["égalité", "période", "plusieurs", "pièce"])
@pytest.mark.parametrize("known", [True, False], ids=["connus", "neufs"])
@pytest.mark.parametrize("order, limit", [("name", 500), ("posting_date", 500)])
async def test_a_read_goes_through_the_declared_index(db, tables, filters, wanted, order, limit, known):
    """`known` : les statistiques de la base voient les documents, ou datent d'une table vide (une installation neuve qui se remplit)."""
    if not known and db.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL refait ses statistiques de lui-même (autovacuum)")
    if not known and order != "name":
        pytest.skip("selon sa version, SQLite trie ici tout le type : ses statistiques se refont chaque heure (test suivant)")
    t = compiled()
    if known:
        await fill(db, tables, t, more=1500)
    created, _ = await keeper(db, t).apply()
    index = next(n for n in created if n.endswith(wanted))
    if not known:
        await fill(db, tables, t, more=1500)

    async def read(q):
        assert await q.find(t.definition, **reading(t, filters, order_by=order, limit=limit))
        assert await q.field_values(t.definition, "debit", filters=reading(t, filters)["filters"], scope=EVERYTHING)

    found = await plans(db, tables, read)
    assert len(found) == 2 and all(index in plan for plan in found), found


async def test_the_first_page_of_a_list_sorts_nothing(db, tables):
    t = compiled(indexes=[])
    await fill(db, tables, t)
    await keeper(db, t).apply()

    async def read(q):
        await q.find(t.definition, **reading(t, {}, order_by="modified", descending=True))

    (plan,) = await plans(db, tables, read)
    assert LIST_INDEX in plan and "Sort" not in plan and "TEMP B-TREE" not in plan, plan


async def test_who_cites_a_document_is_found_by_an_index(db, tables):
    t = compiled()
    await fill(db, tables, t, more=1500)
    created, _ = await keeper(db, t).apply()
    postgres = db.engine.dialect.name == "postgresql"
    index = LINKS_INDEX if postgres else next(n for n in created if n.endswith("voucher_no"))
    link = (t.definition.name, "voucher_no", None, "voucher_type")

    async def read(q):
        assert await q.references_to("Facture", "F-9", [link]) == [link]
        assert await q.references_to("Avoir", "F-9", [link]) == []  # le même nom, dans un autre type
        assert await q.connections("Facture", "F-9", [link], {t.definition.name: EVERYTHING}) == [(t.definition.name, "voucher_no", None, 3)]
        assert len(await q.referrers_of("Facture", "F-9", [link])) == 3

    found = [plan for plan in await plans(db, tables, read) if "CTE" not in plan and "RECURSIVE" not in plan]  # sauf « quels types ont des documents ? »
    assert len(found) == 4 and all(index in plan for plan in found), found


async def test_a_citation_inside_a_row_is_found_by_an_index_on_postgresql(db, tables):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("SQLite n'indexe pas l'intérieur d'un tableau JSON")
    async with db.session() as session:
        q = Query(session, make_ctx(), tables)
        await q.insert("Paiement", "P-1", {"refs": [{"kind": "Avoir", "ref": "F-9"}, {"kind": "Facture", "ref": "F-8"}]})
        await q.insert("Paiement", "P-2", {"refs": [{"kind": "Facture", "ref": "F-9"}]})
        for i in range(300):
            await q.insert("Paiement", f"X-{i}", {"refs": [{"kind": "Facture", "ref": f"X-{i}"}]})
    await keeper(db).apply()
    row = ("Paiement", "ref", "refs", "kind")

    async def read(q):
        assert [d.name for d in await q.referrers_of("Facture", "F-9", [row])] == ["P-2"]  # le type et le nom de la MÊME ligne

    *_, plan = await plans(db, tables, read)
    assert LINKS_INDEX in plan, plan


# ── Les réponses ──────────────────────────────────────────────
READS = [
    ({}, "account", False), ({}, "account", True), ({}, "posting_date", True), ({"account": "C1"}, "posting_date", False),
    ({"account": ["!=", "C1"]}, "name", False), ({"voucher_no": ["like", "f-1"]}, "modified", True), ({"status": "Clos"}, "workflow_state", True),
    ({"rank": [">", 2**40 + 100]}, "rank", True), ({"debit": ["<", "9.00"]}, "debit", False),
]


async def test_a_number_that_became_a_link_still_cites_its_target(db, tables):
    """`item` était un entier dans une version passée du type : le document garde 5, la cible s'appelle « 5 ». La supprimer est refusé."""
    t = compiled()
    async with db.session() as session:
        q = Query(session, make_ctx("acme"), tables)
        for name, value in (("nombre", 5), ("texte", "5"), ("autre", 50), ("zero", "05")):
            await q.insert(t.definition.name, name, {"account": value})
        refs = [(t.definition.name, "account", None)]
        assert sorted(d.name for d in await q.referrers_of("Compte", "5", refs)) == ["nombre", "texte"]
        assert await q.references_to("Compte", "5", refs) and not await q.references_to("Compte", "500", refs)


async def test_an_index_never_changes_an_answer(db, tables):
    plain, indexed = compiled(indexes=[]), compiled(indexes=[["account", "posting_date"], ["voucher_no"], ["status"], ["posting_date"]])
    await fill(db, tables, plain)
    await fill(db, tables, plain, tenant="globex")

    async def answers(t):
        async with db.session() as session:
            q = Query(session, make_ctx(), tables)
            out = [[d.name for d in await q.find(t.definition, **reading(t, f, order_by=o, descending=d, limit=500))] for f, o, d in READS]
            out.append(sorted(await q.grouped_values(t.definition, "debit", "account", filters={}, scope=EVERYTHING), key=str))
            return out

    before = await answers(plain)
    await keeper(db, indexed).apply()
    assert await answers(indexed) == await answers(plain) == before
    assert len(before[0]) == len(ROWS)
    assert sum(Decimal(v) for _, v in before[-1] if v) == sum(Decimal(r["debit"]) for r in ROWS if "debit" in r)


async def test_a_long_or_odd_value_is_still_written(db, tables):
    """L'index n'a pas le droit de refuser une écriture que le moteur accepte."""
    t = compiled(indexes=[["account", "voucher_no", "party"], ["status", "email"]])
    await keeper(db, t).apply()
    wide = [chr(0x10000 + 137 * i) for i in range(420)]  # quatre octets chacun, sans répétition à compresser
    data = {"account": "".join(wide[:140]), "voucher_no": "".join(wide[140:280]), "party": "".join(wide[280:]), "status": 12, "email": None}
    async with db.session() as session:
        await Query(session, make_ctx("t" * 63), tables).insert(t.definition.name, "large", data)
