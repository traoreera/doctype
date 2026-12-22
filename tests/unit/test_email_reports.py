"""Rapports planifiés : grant email distinct, membres seulement et CSV joint à l'occurrence journalisée."""

from __future__ import annotations

import pytest
import yaml

from tests.conftest import make_ctx
from xcore_doctype import system_plugin_dir
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.directory import Directory as BaseDirectory, Person
from xcore_doctype.document import DocumentService
from xcore_doctype.features.email_reports import EmailReports, RULE_HOOK, make_email_report_hook
from xcore_doctype.core.errors import DoctypeError, DocumentValidationError
from xcore_doctype.document.hooks import HookRegistry
from xcore_doctype.features.recurring_documents import RULE_HOOK as RECURRENCE_HOOK, RUN_HOOK as RECURRENCE_RUN_HOOK, make_recurring_rule_hook, make_recurring_run_hook
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.features.reports import parse_report
from xcore_doctype.core.schema import parse_definition


class Log:
    def __init__(self):
        self.errors = []

    def info(self, *args, **kwargs): ...
    def warning(self, *args, **kwargs): ...
    def error(self, *args, **kwargs):
        self.errors.append((args, kwargs))


class Members(BaseDirectory):
    async def members(self, tenant_id):
        return [Person("u-rita", "rita@example.test")]


class Email:
    def __init__(self):
        self.sent = []

    async def send(self, **message):
        self.sent.append(message)
        return True


class Job:
    tenant_id = "acme"
    period = "2026-01-31"


REPORT = parse_report({
    "schema_version": 1,
    "name": "invoices",
    "label": "Invoices",
    "doctype": "Invoice",
    "columns": ["customer"],
}, owner="sales", source="tests/reports/invoices.yaml")
GRANTS = ["system:email_report:read", "system:email_report:write", "system:email_report:delete",
          "sales:invoice:read", "sales:invoice:write", "sales:invoice:email"]
ADMIN = make_ctx("acme", "u-admin", permissions=GRANTS)


@pytest.fixture
def env(db, tables):
    registry = DocTypeRegistry()
    for filename in ("email_report.yaml", "email_report_run.yaml"):
        path = system_plugin_dir() / "doctypes" / filename
        registry.register(parse_definition(yaml.safe_load(path.read_text(encoding="utf-8")), source=str(path)), owner="system")
    invoice = parse_definition({
        "schema_version": 1, "name": "Invoice", "module": "sales",
        "fields": [{"fieldname": "customer", "fieldtype": "Text", "required": True}],
    })
    registry.register(invoice, owner="sales")
    registry.validate_links()
    reports = registry.reports()
    reports.register(REPORT, source="tests/reports/invoices.yaml")
    hooks, log, mail = HookRegistry(), Log(), Email()
    documents = DocumentService(registry, db, tables, log, hooks=hooks)
    hooks.register(RULE_HOOK, make_email_report_hook(documents, reports, Members(), mail), owner="xcore-doctype")
    hooks.register(RECURRENCE_HOOK, make_recurring_rule_hook(documents), owner="xcore-doctype")
    hooks.register(RECURRENCE_RUN_HOOK, make_recurring_run_hook(documents), owner="xcore-doctype")
    email_reports = EmailReports(documents, reports, mail, Members(), logger=log)
    return documents, email_reports, mail, log


async def add_rule(documents, **overrides):
    return await documents.create(ADMIN, "Email Report", {
        "rule_name": "Envoi mensuel",
        "report": "sales.invoices",
        "recipients": "rita@example.test",
        "filters": {},
        "frequency": "monthly",
        "interval": 1,
        "start_date": "2026-01-31",
        "next_run": "2026-01-31",
        **overrides,
    })


async def test_report_csv_is_attached_to_a_member_and_retry_does_not_duplicate(env):
    documents, reports, mail, log = env
    await documents.create(ADMIN, "Invoice", {"customer": "Acme"})
    rule = await add_rule(documents)
    try:
        await reports.run(Job())
    except DoctypeError as error:
        raise AssertionError((error.code, log.errors)) from error
    assert len(mail.sent) == 1
    message = mail.sent[0]
    assert message["to"] == "rita@example.test" and message["attachments"][0]["filename"].endswith("2026-01-31.csv")
    assert b"Acme" in message["attachments"][0]["content"]

    system = RequestContext.system("acme", "test email report")
    saved = await documents.get(system, "Email Report", rule["name"])
    assert saved["data"]["next_run"] == "2026-02-28"
    run = await documents.list(system, "Email Report Run", limit=10)
    assert run["total"] == 1 and run["items"][0]["data"]["status"] == "sent"
    await reports.run(Job())
    assert len(mail.sent) == 1


async def test_a_recipient_must_be_a_member_and_the_author_needs_the_email_grant(env):
    documents, _, _, _ = env
    with pytest.raises(DocumentValidationError) as err:
        await add_rule(documents, recipients="other@example.test")
    assert err.value.code == "invalid_email_report"
    assert any(item["field"] == "recipients" for item in err.value.details)

    limited = make_ctx("acme", "u-limited", permissions=["system:email_report:write", "sales:invoice:read"])
    with pytest.raises(DocumentValidationError) as err:
        await documents.create(limited, "Email Report", {
            "rule_name": "Sans email",
            "report": "sales.invoices",
            "recipients": "rita@example.test",
            "filters": {},
            "frequency": "daily",
            "interval": 1,
            "start_date": "2026-01-31",
            "next_run": "2026-01-31",
        })
    assert err.value.code == "invalid_email_report"
    assert any(item["field"] == "report" for item in err.value.details)