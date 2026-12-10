"""La lecture EN UNE PASSE d'une route de plugin : `DocumentService.find` / `.sum`, servis par `doctype_writer` et `doctype_documents`.

`list` est la page d'un écran : elle recompte tout ce qui répond et relit ce qui précède (OFFSET). Relire un type page après page coûte
donc le carré de sa taille — le compte de caisse d'un grand livre de 100 000 écritures (13 458 lignes) : 16 s sous SQLite, 4 s sous
PostgreSQL ; `find` le lit en 0,8 s et 0,28 s, `sum` l'additionne en 0,16 s et 0,05 s (traoreera/erp, point 1.7 « le volume »). `find` lit TOUT ce qui répond en
UNE instruction, sans compte ni décalage, et refuse plutôt que de tronquer ; `sum` additionne exactement en une passe. Les deux avec
les droits de l'appelant, comme la liste : son périmètre, ses champs réservés, et le même interprète pour un type virtuel.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import event

from tests.conftest import make_ctx
from tests.unit.test_virtual_doctypes import ALICE, BOB_OWN, NOBODY, SYSTEM, _Log, both, source, strip, svc, twin  # noqa: F401 (fixtures)
from xcore_doctype.document.service import MAX_SCAN, DocumentService, SystemReaders, _Readings
from xcore_doctype.core.errors import DoctypeError, PermissionDenied, ValidationFailed
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document.writer import DocumentWriter


class Capture:
    def __init__(self, db) -> None:
        self.db, self.statements, self.params = db, [], []

    def _on(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(statement.lower())
        self.params.append(list(parameters.values()) if isinstance(parameters, dict) else list(parameters or ()))

    def __enter__(self):
        event.listen(self.db.engine.sync_engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *exc):
        event.remove(self.db.engine.sync_engine, "before_cursor_execute", self._on)


class TestFind:
    @pytest.mark.parametrize(
        "filters",
        [{}, {"status": "Payée"}, {"status": ["!=", "Payée"]}, {"amount": [">=", "10.50"]}, {"due": ["in", ["2026-01-05", "2026-02-01"]]}, {"paid": False}],
    )
    @pytest.mark.parametrize("order_by, descending", [("name", False), ("amount", True), ("due", False), ("modified", True), ("note", False)])
    async def test_it_answers_like_the_list_and_like_its_virtual_twin(self, twin, filters, order_by, descending):
        found = await twin.find(ALICE, "Sale", filters, order_by=order_by, descending=descending)
        assert found == (await twin.list(ALICE, "Sale", filters=filters, order_by=order_by, descending=descending, limit=200))["items"]
        real, virtual = await both(twin, "find", ALICE, filters, order_by=order_by, descending=descending)
        assert strip(virtual) == strip(real)

    async def test_it_reads_with_the_caller_s_rights(self, twin):
        assert sorted(d["owner"] for d in await twin.find(BOB_OWN, "Sale")) == ["bob"] * 3  # `if_owner` : les siennes seulement
        assert sorted(d["owner"] for d in await twin.find(BOB_OWN, "SaleV")) == ["bob"] * 3
        with pytest.raises(PermissionDenied):
            await twin.find(NOBODY, "Sale")
        assert len(await twin.find(SYSTEM, "Sale")) == 7

    @pytest.mark.parametrize("doctype", ["Sale", "SaleV"])
    async def test_it_refuses_rather_than_truncates(self, twin, doctype):
        assert len(await twin.find(ALICE, doctype, limit=7)) == 7
        with pytest.raises(ValidationFailed) as refused:
            await twin.find(ALICE, doctype, limit=6)
        assert refused.value.code == "too_many_documents"
        assert len(await twin.find(ALICE, doctype, {"status": "Payée"}, limit=2)) == 2  # resserrer les filtres suffit

    @pytest.mark.parametrize("limit", [0, -1, MAX_SCAN + 1, True, "10", 1.0])
    async def test_its_limit_is_bounded(self, twin, limit):
        with pytest.raises(ValidationFailed):
            await twin.find(ALICE, "Sale", limit=limit)

    @pytest.mark.parametrize("order_by", ["nowhere", "items"])
    async def test_it_sorts_on_a_known_field_only(self, twin, order_by):
        with pytest.raises(ValidationFailed):
            await twin.find(ALICE, "Sale", order_by=order_by)

    async def test_it_is_one_statement_without_count_nor_offset(self, twin, db):
        with Capture(db) as seen:
            assert len(await twin.find(ALICE, "Sale")) == 7
        reads = [(s, p) for s, p in zip(seen.statements, seen.params) if "order by" in s]
        assert len(reads) == 1, seen.statements
        assert not any("count(" in s for s in seen.statements), seen.statements
        statement, params = reads[0]
        # SQLite écrit toujours « OFFSET ? » après une limite : il vaut 0, rien n'est relu. PostgreSQL ne l'écrit pas.
        assert "offset" not in statement or params[-1] == 0, (statement, params)

    async def test_a_hook_s_find_counts_nothing_either(self, twin, db):
        """`tx.find` lit au plus 500 documents : sans compte, comme la lecture d'une route."""
        async with twin._query(SYSTEM) as q:
            with Capture(db) as seen:
                assert len(await _Readings(twin, SYSTEM, q, "before_save").find("Sale")) == 7
        assert not any("count(" in s for s in seen.statements), seen.statements


class TestSum:
    async def test_it_is_exact_and_grouped_with_the_caller_s_rights(self, twin):
        assert await twin.sum(ALICE, "Sale", "amount") == Decimal("249.44")
        assert await twin.sum(ALICE, "Sale", "amount", {"status": "Ouverte"}) == Decimal("144.45")
        assert await twin.sum(ALICE, "Sale", "amount", by="status") == {
            "Ouverte": Decimal("144.45"), "Payée": Decimal("104.99"), "Perdue": Decimal("0.00"), None: Decimal("0.00"),
        }
        assert await twin.sum(BOB_OWN, "Sale", "amount") == Decimal("128.45")  # `if_owner` : ses ventes seulement
        assert await twin.sum(BOB_OWN, "Sale", "amount", by="status") == {"Payée": Decimal("5.00"), "Perdue": Decimal("0.00"), "Ouverte": Decimal("123.45")}
        assert await twin.sum(ALICE, "Sale", "amount", {"status": "Perdue", "paid": True}) == Decimal("0.00")  # rien ne répond : zéro
        with pytest.raises(PermissionDenied):
            await twin.sum(NOBODY, "Sale", "amount")

    @pytest.mark.parametrize("field, by, code", [("qty", None, "not_summable"), ("note", None, "not_summable"), ("amount", "amount", "not_groupable"), ("amount", "paid", "not_groupable")])
    async def test_it_refuses_what_tx_sum_refuses(self, twin, field, by, code):
        with pytest.raises(ValidationFailed) as refused:
            await twin.sum(ALICE, "Sale", field, by=by)
        assert refused.value.code == code

    async def test_a_virtual_type_is_not_summed_here(self, twin):
        with pytest.raises(ValidationFailed) as refused:
            await twin.sum(ALICE, "SaleV", "amount")
        assert refused.value.code == "not_summable"


# ── Les champs réservés (droits par champ) ──────────────────────────────────────────────────────────────────────────────
SAL = "hr:pay:salary_read"
PAY = {
    "schema_version": 1, "name": "Pay", "module": "hr",
    "fields": [
        {"fieldname": "who", "fieldtype": "Text"},
        {"fieldname": "bonus", "fieldtype": "Currency"},
        {"fieldname": "salary", "fieldtype": "Currency", "permissions": {"read": [SAL]}},
        {"fieldname": "grade", "fieldtype": "Text", "permissions": {"read": [SAL]}},
    ],
}
CLERK = make_ctx("acme", "clerk", permissions=["hr:pay:read", "hr:pay:write"])
HR = make_ctx("acme", "hr", permissions=["hr:pay:read", "hr:pay:write", SAL])


@pytest.fixture
async def pay(db, tables):
    reg = DocTypeRegistry()
    reg.register(parse_definition(PAY))
    service = DocumentService(reg, db, tables, _Log())
    for who, bonus, salary, grade in (("a", "10.00", "1000.00", "A1"), ("b", "5.00", "2000.00", "B2")):
        await service.create(HR, "Pay", {"who": who, "bonus": bonus, "salary": salary, "grade": grade})
    return service


class TestReservedFields:
    async def test_a_reserved_value_never_comes_out(self, pay):
        assert all("salary" not in d["data"] and "grade" not in d["data"] for d in await pay.find(CLERK, "Pay"))
        assert sorted(d["data"]["salary"] for d in await pay.find(HR, "Pay")) == ["1000.00", "2000.00"]

    @pytest.mark.parametrize("call", [
        lambda s: s.find(CLERK, "Pay", {"salary": [">", "1500.00"]}),
        lambda s: s.find(CLERK, "Pay", order_by="salary"),
        lambda s: s.sum(CLERK, "Pay", "salary"),
        lambda s: s.sum(CLERK, "Pay", "bonus", by="grade"),
        lambda s: s.sum(CLERK, "Pay", "bonus", {"grade": "A1"}),
    ])
    async def test_nor_is_it_filtered_sorted_or_summed(self, pay, call):
        with pytest.raises(DoctypeError) as refused:
            await call(pay)
        assert refused.value.code == "field_not_readable"

    async def test_who_reads_it_sums_it(self, pay):
        assert await pay.sum(HR, "Pay", "salary") == Decimal("3000.00")
        assert await pay.sum(HR, "Pay", "bonus", by="grade") == {"A1": Decimal("10.00"), "B2": Decimal("5.00")}
        assert await pay.sum(CLERK, "Pay", "bonus") == Decimal("15.00")


async def test_the_writer_and_the_system_reader_serve_it(twin):
    bob = DocumentWriter(twin, BOB_OWN)
    assert sorted(d["owner"] for d in await bob.find("Sale", {"status": ["!=", "Perdue"]}, order_by="amount")) == ["bob", "bob"]
    assert await bob.sum("Sale", "amount") == Decimal("128.45")
    assert await bob.sum("Sale", "amount", by="status") == {"Payée": Decimal("5.00"), "Perdue": Decimal("0.00"), "Ouverte": Decimal("123.45")}
    reader = SystemReaders(twin).system("acme", "contrôle")
    assert len(await reader.find("Sale")) == 7
    assert await reader.sum("Sale", "amount", {"paid": True}) == Decimal("104.99")
