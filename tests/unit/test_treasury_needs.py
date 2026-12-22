"""Ce qu'un suivi de dépenses et une prévision de trésorerie demandent au moteur (traoreera/doctype#103, `process/tresorerie.md`).

Rien n'est écrit ici pour la comptabilité : un type en YAML seul suffit. Chaque capacité a ses propres tests ailleurs ; celui-ci tient leur
COMBINAISON, sans hook ni extension : justificatif joint, approbation par quelqu'un d'autre, somme exacte des échéances d'une période.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.conftest import make_ctx
from tests.unit.test_files import MemoryStore, _Log
from xcore_doctype.core.errors import DoctypeError
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.features.files import files as F
from xcore_doctype.features.files.file_service import FileService

EXPENSE = {
    "schema_version": 1, "name": "Expense", "module": "spend", "submittable": True,
    "fields": [
        {"fieldname": "due_date", "fieldtype": "Date", "required": True},
        {"fieldname": "direction", "fieldtype": "Select", "options": ["in", "out"], "required": True},
        {"fieldname": "amount", "fieldtype": "Currency", "options": "XOF", "decimals": 2, "required": True},
        {"fieldname": "bank_account", "fieldtype": "Text", "permissions": {"read": ["spend:expense:bank"]}},
    ],
    "workflow": {
        "states": [{"name": "Draft", "docstatus": "draft"}, {"name": "Approved", "docstatus": "submitted"}],
        "transitions": [{"action": "Approve", "from": "Draft", "to": "Approved", "not_owner": True}],
    },
}
RIGHTS = ["spend:expense:read", "spend:expense:write", "spend:expense:workflow_approve"]
AWA = make_ctx("acme", "awa", permissions=RIGHTS)
BEN = make_ctx("acme", "ben", permissions=[*RIGHTS, "spend:expense:bank"])


@pytest.fixture
def env(db, tables):
    registry = DocTypeRegistry()
    registry.register(parse_definition(EXPENSE))
    docs = DocumentService(registry, db, tables, _Log())
    docs.files = FileService(docs, MemoryStore(), F.UrlSigner("s" * 32))
    return docs, CollaborationService(docs, docs.files)


async def expense(docs, day, amount, direction="out", ctx=AWA, **more):
    return await docs.create(ctx, "Expense", {"due_date": day, "amount": amount, "direction": direction, **more})


async def test_an_expense_with_its_receipt_is_approved_by_someone_else(env):
    docs, collab = env
    doc = await expense(docs, "2026-01-10", "12500.00", ctx=BEN, bank_account="BF-001")
    await collab.attach(BEN, "Expense", doc["name"], content=b"x", filename="recu.txt", content_type="text/plain")
    assert "bank_account" not in (await docs.get(AWA, "Expense", doc["name"]))["data"]  # le compte bancaire est un champ réservé
    with pytest.raises(DoctypeError) as refused:
        await docs.workflow_transition(BEN, "Expense", doc["name"], "Approve", doc["version"])
    assert refused.value.code == "not_owner"
    done = await docs.workflow_transition(AWA, "Expense", doc["name"], "Approve", doc["version"])
    assert (done["workflow_state"], done["docstatus"]) == ("Approved", 1)
    assert [a["filename"] for a in (await collab.get(AWA, "Expense", doc["name"]))["attachments"]] == ["recu.txt"]


async def test_the_forecast_of_a_period_is_one_filter_and_exact(env):
    docs, _ = env
    for day, amount, way in (("2025-12-31", "9.99", "out"), ("2026-01-01", "0.10", "out"), ("2026-01-31", "0.20", "out"), ("2026-01-15", "5.00", "in"), ("2026-02-01", "7.00", "in")):
        await expense(docs, day, amount, way)
    january = {"due_date": ["between", ["2026-01-01", "2026-01-31"]]}
    assert await docs.sum(AWA, "Expense", "amount", january, by="direction") == {"in": Decimal("5.00"), "out": Decimal("0.30")}
    assert len(await docs.find(AWA, "Expense", january)) == 3
    grid = await docs.aggregate(AWA, "Expense", group_by="due_date", bucket="month", group_by2="direction", metrics=["sum:amount"], filters=january, limit=100)
    assert {tuple(r["key"]): Decimal(r["values"][0]) for r in grid["rows"]} == {("2026-01", "in"): Decimal("5.00"), ("2026-01", "out"): Decimal("0.30")}
