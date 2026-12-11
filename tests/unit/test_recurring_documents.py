"""Documents récurrents : dates ancrées, occurrence transactionnelle et reprise sans doublon."""

from __future__ import annotations

from datetime import date

import pytest
import yaml

from tests.conftest import make_ctx
from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DocumentValidationError, DoctypeError
from xcore_doctype.document.hooks import HookRegistry
from xcore_doctype.features.recurring_documents import (
    RULE_HOOK, RUN_HOOK, RULE_DOCTYPE, RUN_DOCTYPE, RecurringDocuments, _next_date,
    make_recurring_rule_hook, make_recurring_run_hook,
)
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype import system_plugin_dir


class Log:
    def __init__(self):
        self.errors = []

    def info(self, *args, **kwargs): ...
    def warning(self, *args, **kwargs): ...
    def error(self, *args, **kwargs):
        self.errors.append((args, kwargs))


INVOICE = {
    "schema_version": 1,
    "name": "Invoice",
    "module": "sales",
    "fields": [{"fieldname": "customer", "fieldtype": "Text", "required": True}],
}
ADMIN = make_ctx(
    "acme", "u-admin",
    permissions=["system:recurring_document:read", "system:recurring_document:write", "system:recurring_document:delete",
                 "sales:invoice:read", "sales:invoice:write"],
)


@pytest.fixture
def env(db, tables):
    system = system_plugin_dir() / "doctypes"
    registry = DocTypeRegistry()
    for filename in ("recurring_document.yaml", "recurring_run.yaml"):
        path = system / filename
        registry.register(parse_definition(yaml.safe_load(path.read_text(encoding="utf-8")), source=str(path)), owner="system")
    registry.register(parse_definition(INVOICE), owner="sales")
    registry.validate_links()
    hooks = HookRegistry()
    log = Log()
    documents = DocumentService(registry, db, tables, log, hooks=hooks)
    hooks.register(RULE_HOOK, make_recurring_rule_hook(documents), owner="xcore-doctype")
    hooks.register(RUN_HOOK, make_recurring_run_hook(documents), owner="xcore-doctype")
    return documents, RecurringDocuments(documents, logger=log), log


async def add_rule(documents, *, start="2026-01-31", next_run="2026-01-31"):
    return await documents.create(ADMIN, RULE_DOCTYPE, {
        "rule_name": "Facture mensuelle",
        "document_type": "Invoice",
        "frequency": "monthly",
        "interval": 1,
        "start_date": start,
        "next_run": next_run,
        "data": {"customer": "Acme"},
    })


class Job:
    tenant_id = "acme"
    period = "2026-01-31"


async def test_monthly_occurrences_keep_the_start_day_when_short_months_roll_over():
    assert _next_date(date(2026, 1, 31), date(2026, 1, 31), "monthly", 1) == date(2026, 2, 28)
    assert _next_date(date(2026, 2, 28), date(2026, 1, 31), "monthly", 1) == date(2026, 3, 31)
    assert _next_date(date(2026, 1, 31), date(2026, 1, 31), "monthly", 2) == date(2026, 3, 31)


async def test_a_run_and_its_created_document_commit_together_and_resume_without_a_duplicate(env, monkeypatch):
    documents, recurring, log = env
    try:
        rule = await add_rule(documents)
    except DoctypeError as error:
        raise AssertionError(log.errors) from error
    base_update = documents.update
    fail_once = True

    async def crash_after_occurrence(ctx, doctype, name, data, version):
        nonlocal fail_once
        if fail_once and doctype == RULE_DOCTYPE:
            fail_once = False
            raise DoctypeError("simulated_crash", "simulation", status=500)
        return await base_update(ctx, doctype, name, data, version)

    monkeypatch.setattr(documents, "update", crash_after_occurrence)
    await recurring.run(Job())
    system = RequestContext.system("acme", "test recurrence")
    runs = await documents.list(system, RUN_DOCTYPE, limit=10)
    invoices = await documents.list(system, "Invoice", limit=10)
    assert runs["total"] == invoices["total"] == 1, (runs, invoices, log.errors)
    assert runs["items"][0]["data"]["target_name"] == invoices["items"][0]["name"]

    await recurring.run(Job())
    invoices = await documents.list(system, "Invoice", limit=10)
    current = await documents.get(system, RULE_DOCTYPE, rule["name"])
    assert invoices["total"] == 1
    assert current["data"]["next_run"] == "2026-02-28"
    assert current["data"]["last_run"] == "2026-01-31"


async def test_a_rule_cannot_write_a_target_the_creator_cannot_create(env):
    documents, _, _ = env
    denied = make_ctx("acme", "u-limited", permissions=["system:recurring_document:write"])
    with pytest.raises(DocumentValidationError) as err:
        await documents.create(denied, RULE_DOCTYPE, {
            "rule_name": "Sans droit",
            "document_type": "Invoice",
            "frequency": "monthly",
            "interval": 1,
            "start_date": "2026-01-31",
            "next_run": "2026-01-31",
            "data": {"customer": "Acme"},
        })
    assert err.value.code == "invalid_recurrence"