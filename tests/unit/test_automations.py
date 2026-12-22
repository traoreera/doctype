"""Automatisations YAML fermées : conditions, mutations système bornées, assignation et notification après commit."""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from xcore_doctype.features.automations import Automations
from xcore_doctype.security.directory import Person
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition


class Log:
    def info(self, *args, **kwargs): ...
    def warning(self, *args, **kwargs): ...
    def error(self, *args, **kwargs): ...


class Directory:
    async def members(self, tenant_id):
        return [Person("u-rita", "rita@example.test"), Person("u-owner", "owner@example.test")]


class Notifier:
    def __init__(self):
        self.sent = []

    async def notify(self, tenant_id, user_ids, **data):
        self.sent.append((tenant_id, list(user_ids), data))


class Collaboration:
    def __init__(self):
        self.assigned = []

    async def assign(self, ctx, doctype, name, **data):
        self.assigned.append((ctx.tenant_id, doctype, name, data))


def definition(automations):
    return parse_definition({
        "schema_version": 1,
        "name": "Ticket",
        "module": "helpdesk",
        "fields": [
            {"fieldname": "title", "fieldtype": "Text", "required": True},
            {"fieldname": "status", "fieldtype": "Select", "options": ["Open", "Closed"]},
            {"fieldname": "assignee_email", "fieldtype": "Text"},
            {"fieldname": "private_note", "fieldtype": "Text", "permissions": {"read": ["helpdesk:ticket:private"]}},
        ],
        "automations": automations,
    })


@pytest.fixture
def env(db, tables):
    registry = DocTypeRegistry()
    hooks = []
    documents = DocumentService(registry, db, tables, Log())
    return documents, hooks


async def test_set_action_runs_after_commit_and_does_not_retrigger_itself(env):
    documents, _ = env
    registry = documents._registry
    registry.register(definition([
        {"name": "set_priority", "on": ["create"], "when": "status == 'Open'", "do": [{"type": "set", "values": {"status": "Closed"}}]},
        {"name": "would_reopen", "on": ["update"], "do": [{"type": "set", "values": {"status": "Open"}}]},
    ]))
    automations = Automations(documents, Collaboration(), Notifier(), Directory(), logger=Log())
    documents.automations = automations
    actor = make_ctx("acme", "u-owner", permissions=["helpdesk:ticket:read", "helpdesk:ticket:write"])

    created = await documents.create(actor, "Ticket", {"title": "Imprimante", "status": "Open"})
    await automations.settled()
    stored = await documents.get(actor, "Ticket", created["name"])
    assert stored["data"]["status"] == "Closed"
    assert stored["version"] == 2  # l'événement `system:automation:*` n'a pas rejoué les automatismes


async def test_assign_and_notify_resolve_only_members_and_render_closed_placeholders(env):
    documents, _ = env
    registry = documents._registry
    registry.register(definition([{
        "name": "route_ticket",
        "on": ["create"],
        "do": [
            {"type": "assign", "assignee": "owner", "description": "À traiter : {{ doc.title }}", "notify": False},
            {"type": "notify", "recipient_field": "assignee_email", "title": "Ticket {{ name }}", "message": "{{ doc.title }} / {{ owner }}"},
        ],
    }]))
    collaboration, notifier = Collaboration(), Notifier()
    automations = Automations(documents, collaboration, notifier, Directory(), logger=Log())
    documents.automations = automations
    actor = make_ctx("acme", "u-owner", permissions=["helpdesk:ticket:read", "helpdesk:ticket:write"])
    created = await documents.create(actor, "Ticket", {"title": "Imprimante", "status": "Open", "assignee_email": "rita@example.test"})
    await automations.settled()

    assert collaboration.assigned[0][3] == {"assignee": "u-owner", "description": "À traiter : Imprimante", "notify": False}
    assert notifier.sent[0][1] == ["u-rita"]
    assert notifier.sent[0][2]["title"] == f"Ticket {created['name']}"
    assert notifier.sent[0][2]["message"] == "Imprimante / u-owner"
    assert notifier.sent[0][2]["link"].startswith("#/app/Ticket/")


@pytest.mark.parametrize(
    "rule",
    [
        [{"name": "reserved", "on": ["create"], "when": "private_note == 'x'", "do": [{"type": "notify", "recipient": "owner@example.test", "title": "T"}]}],
        [{"name": "bad_set", "on": ["create"], "do": [{"type": "set", "values": {"status": "Unknown"}}]}],
        [{"name": "bad_cancel", "on": ["cancel"], "do": [{"type": "set", "values": {"status": "Closed"}}]}],
        [{"name": "code", "on": ["create"], "do": [{"type": "set", "values": {"status": "x"}, "python": "open('/tmp/pwn')"}]}],
    ],
)
def test_unsafe_or_incompatible_automations_are_refused_at_load(rule):
    with pytest.raises(InvalidDefinition):
        definition(rule)


def test_the_refusal_of_a_placeholder_shows_what_to_write():
    """Le modèle ne connaît que `{{ name }}` : le refus montrait `{name}`, qui s'imprimerait tel quel si on le recopiait."""
    with pytest.raises(InvalidDefinition) as e:
        definition([{"name": "hello", "on": ["create"], "do": [{"type": "notify", "recipient": "owner", "title": "Bonjour {{ nom }}"}]}])
    for shown in ("{{ name }}", "{{ doctype }}", "{{ owner }}", "{{ doc.champ }}"):
        assert shown in str(e.value)


_FORBIDDEN = [f"champ_{letter}" for letter in "hgfedcba"]


@pytest.mark.parametrize("rule", [
    {"do": [{"type": "notify", "recipient": "owner", "title": " ".join(f"{{{{ doc.{name} }}}}" for name in _FORBIDDEN)}]},
    {"when": " and ".join(f"{name} == 'x'" for name in _FORBIDDEN), "do": [{"type": "notify", "recipient": "owner", "title": "T"}]},
], ids=["texte", "when"])
def test_the_refused_field_is_always_the_first_written(rule):
    """Parcourir un ensemble nommait un champ différent d'un démarrage à l'autre, pour la même définition."""
    with pytest.raises(InvalidDefinition, match="'champ_h'"):
        parse_definition({
            "schema_version": 1, "name": "Ticket", "module": "helpdesk",
            "fields": [{"fieldname": name, "fieldtype": "Text", "hidden": True} for name in _FORBIDDEN],
            "automations": [{"name": "rule", "on": ["create"], **rule}],
        })


DATED = {
    "schema_version": 1, "name": "Ticket", "module": "helpdesk",
    "fields": [{"fieldname": "title", "fieldtype": "Text"}, {"fieldname": "due", "fieldtype": "Date"}, {"fieldname": "seen", "fieldtype": "Datetime"}],
}


@pytest.mark.parametrize("values", [
    {"due": "20260101"}, {"due": "2026-W01-1"}, {"due": "2026-02-30"}, {"due": 20260101},
    {"seen": "2026-01-01"}, {"seen": "2026-01-01T00:00:00"}, {"seen": "2026-01-01T00:00:00+00:00"}, {"seen": None},
], ids=str)
def test_a_date_no_write_would_accept_is_refused_at_load(values):
    """Acceptée au chargement, une telle date faisait échouer l'automatisation à CHAQUE document, avec une ligne de journal pour seule trace."""
    with pytest.raises(InvalidDefinition, match="valeur de type invalide pour"):
        parse_definition({**DATED, "automations": [{"name": "stamp", "on": ["create"], "do": [{"type": "set", "values": values}]}]})


async def test_a_canonical_date_is_set(env):
    documents, _ = env
    values = {"due": "2026-01-01", "seen": "2026-01-01T00:00:00Z"}
    documents._registry.register(parse_definition({**DATED, "automations": [{"name": "stamp", "on": ["create"], "do": [{"type": "set", "values": values}]}]}))
    automations = Automations(documents, Collaboration(), Notifier(), Directory(), logger=Log())
    documents.automations = automations
    actor = make_ctx("acme", "u-owner", permissions=["helpdesk:ticket:read", "helpdesk:ticket:write"])
    created = await documents.create(actor, "Ticket", {"title": "Imprimante"})
    await automations.settled()
    assert (await documents.get(actor, "Ticket", created["name"]))["data"] == {"title": "Imprimante", **values}
