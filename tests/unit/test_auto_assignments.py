"""Les assignations automatiques se déclenchent après commit et réutilisent l'annuaire et la collaboration."""

from __future__ import annotations

import pytest
import yaml

from tests.conftest import make_ctx
from xcore_doctype.features.auto_assignments import AutoAssignments, RULE_HOOK, make_assignment_rule_hook
from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.security.directory import Directory as BaseDirectory, Person
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DocumentValidationError
from xcore_doctype.document.hooks import HookRegistry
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


class Members(BaseDirectory):
    async def members(self, tenant_id):
        return [Person("u-rita", "rita@example.test"), Person("u-bob", "bob@example.test")]


class Bell:
    def __init__(self):
        self.sent = []

    async def notify(self, tenant, users, *, title, message=None, link=None, kind="NOTIFICATION"):
        self.sent.append((tenant, list(users), title, message, link, kind))


TICKET = {
    "schema_version": 1,
    "name": "Ticket",
    "module": "helpdesk",
    "fields": [
        {"fieldname": "title", "fieldtype": "Text", "required": True},
        {"fieldname": "status", "fieldtype": "Select", "options": ["Open", "Closed"]},
    ],
}
RULE_GRANTS = ["system:assignment_rule:read", "system:assignment_rule:write", "system:assignment_rule:delete"]
TICKET_GRANTS = ["helpdesk:ticket:read", "helpdesk:ticket:write"]
ADMIN = make_ctx("acme", "u-admin", permissions=RULE_GRANTS + TICKET_GRANTS)
AGENT = make_ctx("acme", "u-bob", permissions=TICKET_GRANTS)


@pytest.fixture
def env(db, tables):
    registry = DocTypeRegistry()
    path = system_plugin_dir() / "doctypes" / "assignment_rule.yaml"
    registry.register(parse_definition(yaml.safe_load(path.read_text(encoding="utf-8")), source=str(path)), owner="system")
    registry.register(parse_definition(TICKET), owner="helpdesk")
    hooks, log, bell = HookRegistry(), Log(), Bell()
    documents = DocumentService(registry, db, tables, log, hooks=hooks)
    collaboration = CollaborationService(documents, None, Members(), bell)
    assignments = AutoAssignments(documents, collaboration, logger=log)
    documents.assignments = assignments
    hooks.register(RULE_HOOK, make_assignment_rule_hook(documents, collaboration), owner="xcore-doctype")
    return documents, collaboration, assignments, bell, log


async def test_a_committed_creation_matching_a_rule_is_assigned_once(env):
    documents, collaboration, assignments, bell, _ = env
    await documents.create(ADMIN, "Assignment Rule", {
        "rule_name": "Tickets ouverts",
        "document_type": "Ticket",
        "event": "Création",
        "condition": "status == 'Open'",
        "assignee": "rita@example.test",
        "description": "À traiter",
    })

    created = await documents.create(AGENT, "Ticket", {"title": "Imprimante", "status": "Open"})
    await assignments.settled()
    result = await collaboration.get(AGENT, "Ticket", created["name"])
    assert [(item["assignee"], item["description"], item["status"]) for item in result["assignments"]] == [("u-rita", "À traiter", "open")]
    assert bell.sent and bell.sent[0][1] == ["u-rita"]

    closed = await documents.create(AGENT, "Ticket", {"title": "Clavier", "status": "Closed"})
    await assignments.settled()
    assert (await collaboration.get(AGENT, "Ticket", closed["name"]))["assignments"] == []


async def test_a_rule_author_must_have_a_total_target_scope(env):
    documents, _, _, _, _ = env
    bounded = make_ctx("acme", "u-bounded", permissions=RULE_GRANTS + TICKET_GRANTS)
    target = parse_definition({
        **TICKET,
        "name": "Ticket Bounded",
        "permissions": {
            "read": [{"grant": "helpdesk:ticket:read", "if_owner": True}],
            "write": ["helpdesk:ticket:write"],
        },
    })
    documents._registry.register(target, owner="helpdesk")
    with pytest.raises(DocumentValidationError) as err:
        await documents.create(bounded, "Assignment Rule", {
            "rule_name": "Pas tout le monde",
            "document_type": "Ticket Bounded",
            "event": "Création",
            "assignee": "u-rita",
        })
    assert err.value.code == "invalid_assignment_rule"
    assert any(item["field"] == "document_type" for item in err.value.details)


async def test_a_fixed_assignee_must_be_an_organisation_member(env):
    documents, _, _, _, _ = env
    with pytest.raises(DocumentValidationError) as err:
        await documents.create(ADMIN, "Assignment Rule", {
            "rule_name": "Membre étranger",
            "document_type": "Ticket",
            "event": "Création",
            "assignee": "external@example.test",
        })
    assert err.value.code == "invalid_assignment_rule"
    assert any(item["field"] == "assignee" for item in err.value.details)


async def test_a_rule_reads_the_fields_the_organisation_added(env):
    """Le formulaire propose les champs ajoutés à l'écran, puisque `/meta` les rend : la règle doit les accepter ET s'en servir."""
    documents, collaboration, assignments, _, _ = env
    added = [{"fieldname": "custom_floor", "fieldtype": "Text", "label": "Étage"}, {"fieldname": "custom_who", "fieldtype": "Text", "label": "Suivi par"}]
    await documents.save_form_override(ADMIN, "Ticket", {"added": added})
    rule = {"rule_name": "Troisième étage", "document_type": "Ticket", "event": "Création", "condition": "custom_floor == '3'", "assignee_field": "custom_who"}
    await documents.create(ADMIN, "Assignment Rule", rule)
    for floor, assigned in (("3", ["u-rita"]), ("2", [])):
        made = await documents.create(AGENT, "Ticket", {"title": "x", "custom_floor": floor, "custom_who": "rita@example.test"})
        await assignments.settled()
        assert [a["assignee"] for a in (await collaboration.get(AGENT, "Ticket", made["name"]))["assignments"]] == assigned
    elsewhere = make_ctx("globex", "u-gus", permissions=RULE_GRANTS + TICKET_GRANTS)
    with pytest.raises(DocumentValidationError) as err:  # une autre organisation n'a pas ces champs
        await documents.create(elsewhere, "Assignment Rule", rule)
    assert {d["field"] for d in err.value.details} == {"condition", "assignee_field"}


async def test_a_condition_on_an_amount_is_refused_with_the_name_seen_on_the_screen(env):
    documents, *_ = env
    documents._registry.register(parse_definition({
        **TICKET, "name": "Order", "fields": [{"fieldname": "grand_total", "fieldtype": "Currency", "decimals": 2, "label": "Montant"}]}), owner="helpdesk")
    with pytest.raises(DocumentValidationError) as err:
        await documents.create(ADMIN, "Assignment Rule", {"rule_name": "x", "document_type": "Order", "event": "Création", "condition": "grand_total > 1000",
                                                          "assignee": "u-rita"})
    [said] = [d["msg"] for d in err.value.details if d["field"] == "condition"]
    assert said.startswith("« Montant »") and "grand_total" not in said
