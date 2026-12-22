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


@pytest.mark.parametrize("values, reason", [
    ({"due": "20260101"}, "date ISO attendue"), ({"due": "2026-W01-1"}, "date ISO attendue"), ({"due": "2026-02-30"}, "date ISO attendue"),
    ({"due": 20260101}, "valid string"), ({"seen": "2026-01-01"}, "date-heure ISO en UTC attendue"),
    ({"seen": "2026-01-01T00:00:00"}, "date-heure ISO en UTC attendue"), ({"seen": "2026-01-01T00:00:00+00:00"}, "date-heure ISO en UTC attendue"),
    ({"seen": None}, "valid string"),
], ids=str)
def test_a_date_no_write_would_accept_is_refused_at_load(values, reason):
    """Acceptée au chargement, une telle date faisait échouer l'automatisation à CHAQUE document, avec une ligne de journal pour seule trace."""
    with pytest.raises(InvalidDefinition, match=f"'{next(iter(values))}'.*{reason}"):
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


# Chaque type qu'une automatisation peut écrire : ce que l'écriture accepte, ce qu'elle refuse.
VALUES = {
    "Text": ({}, ["x", ""], [5, True]),
    "Text email": ({"format": "email"}, ["a@exemple.fr"], ["pas une adresse", "a@exemple.fr\n", ""]),
    "Text ean13": ({"format": "ean13"}, ["5901234123457"], ["5901234123458"]),
    "LongText": ({}, ["a\nb"], ["x" * 100_001, 5]),
    "Code": ({}, ["print()"], [5]),
    "Select": ({"options": ["Open", "Closed"]}, ["Open"], ["open", 1]),
    "Link": ({"options": "Client"}, ["C-1"], ["", "x" * 141, 5]),
    "DynamicLink": ({"options": "kind"}, ["C-1"], ["", "x" * 141]),
    "Color": ({}, ["#a1b2c3"], ["red", "#A1B2C3"]),
    "Time": ({}, ["08:30:00"], ["08:30", "25:00:00"]),
    "Duration": ({}, [0, 3600], ["3600", "1:00:00", -1, 1.5]),
    "Boolean": ({}, [True, False], [1, "true"]),
    "Int": ({}, [5, -5], [5.0, 2**53, "5", True]),
    "Number": ({}, [5, 1.5], [float("nan"), float("inf"), "5", True]),
    "Percent": ({}, [0, 12.5, 100], [101, -1, "5"]),
    "Rating": ({}, [0, 5], [6, 2.5, -1]),
    "Decimal": ({"decimals": 2}, ["1.50", 5, "5"], [1.5, "1.234", "abc"]),
    "Currency": ({}, ["1.50"], ["1.234", 1.5]),
    "Date": ({}, ["2026-01-01"], ["20260101"]),
    "Datetime": ({}, ["2026-01-01T00:00:00Z"], ["2026-01-01"]),
}


def one_field(extra, value, *, kind="Text", others=None):
    return {
        "schema_version": 1, "name": "Ticket", "module": "helpdesk",
        "fields": [
            {"fieldname": "title", "fieldtype": "Text"},
            {"fieldname": "kind", "fieldtype": "Text", "default": "Client"},
            {"fieldname": "it", "fieldtype": kind, **extra},
        ],
        "automations": [{"name": "stamp", "on": ["create"], "do": [{"type": "set", "values": {"it": value, **(others or {})}}]}],
    }


async def run_unchecked(documents, monkeypatch, raw, data=None):
    """Ce que l'automatisation FAIT de cette valeur quand le chargement ne la juge pas : le document après elle, et ce qu'elle a journalisé."""
    with monkeypatch.context() as m:
        m.setattr("xcore_doctype.core.schema.automations._check_set", lambda *args: None)
        defn = parse_definition(raw)
        registry = documents._registry
        registry.register(parse_definition({"schema_version": 1, "name": "Client", "module": "helpdesk", "naming": "prompt", "fields": [{"fieldname": "x", "fieldtype": "Text"}]}))
        registry.register(defn)
    failures = []

    class Journal(Log):
        def warning(self, *args, **kwargs):
            failures.append(kwargs.get("error"))

    automations = Automations(documents, Collaboration(), Notifier(), Directory(), logger=Journal())
    documents.automations = automations
    grants = [f"helpdesk:{t}:{a}" for t in ("ticket", "client") for a in ("read", "write")]
    actor = make_ctx("acme", "u-owner", permissions=grants)
    await documents.create(actor, "Client", {"x": "x"}, name="C-1")
    created = await documents.create(actor, "Ticket", {"title": "t", **(data or {})})
    await automations.settled()
    return (await documents.get(actor, "Ticket", created["name"]))["data"], failures


def load_refusal(raw):
    try:
        parse_definition(raw)
    except InvalidDefinition as error:
        return str(error)
    return None


@pytest.mark.parametrize("kind, value, accepted", [
    pytest.param(kind, value, accepted, id=f"{kind}-{value!r:.24}")
    for kind, (_, good, bad) in VALUES.items() for values, accepted in ((good, True), (bad, False)) for value in values
])
async def test_the_load_refuses_exactly_what_the_write_refuses(env, monkeypatch, kind, value, accepted):
    """Le verdict du chargement contre l'automatisation VRAIMENT lancée : une valeur acceptée ici et refusée là échouait à chaque document
    (« 3600 » en texte sur une durée passait, 3600 non) ; l'inverse interdirait une règle qui marche."""
    raw = one_field(VALUES[kind][0], value, kind=kind.split()[0])
    data, failures = await run_unchecked(env[0], monkeypatch, raw)
    assert (not failures) == accepted, failures
    if accepted:
        assert "it" in data
    refusal = load_refusal(raw)
    assert (refusal is None) == accepted, refusal


@pytest.mark.parametrize("kind, value, reason", [
    ("Text email", "x", "adresse e-mail attendue"), ("Color", "red", "#rrggbb"), ("Duration", "1h", "nombre entier de secondes"),
    ("Percent", 101, "pourcentage de 0 à 100"), ("Rating", 6, "note de 0 à 5"), ("Decimal", "1.234", "décimale"), ("Link", "", "at least 1 character"),
])
def test_the_refusal_of_a_value_gives_the_reason_of_its_field(kind, value, reason):
    refusal = load_refusal(one_field(VALUES[kind][0], value, kind=kind.split()[0]))
    assert refusal and "'it'" in refusal and reason in refusal and refusal.count("Value error") == 1  # celui de la définition, pas un second devant la raison


@pytest.mark.parametrize("kind, extra, value, works", [
    ("Text", {}, "x", False), ("Boolean", {}, True, False), ("Text", {"default": "y"}, "x", False), ("Decimal", {"decimals": 2, "default": "2"}, "1.00", False),
    # Déjà là : rien ne change, l'écriture passe et pose les AUTRES valeurs de l'action. Refuser casserait une règle qui marche.
    ("Boolean", {}, False, True), ("Text", {"default": "x"}, "x", True), ("Decimal", {"decimals": 2, "default": "1"}, "1.0", True),
], ids=str)
async def test_a_read_only_field_is_refused_when_the_rule_would_change_it(env, monkeypatch, kind, extra, value, works):
    """Une automatisation écrit par la porte des clients : elle ne CHANGE jamais un champ en lecture seule, et toute l'action échoue avec lui."""
    raw = one_field({"read_only": True, **extra}, value, kind=kind, others={"title": "posé"})
    data, failures = await run_unchecked(env[0], monkeypatch, raw)
    assert (not failures and data["title"] == "posé") == works
    refusal = load_refusal(raw)
    assert (refusal is None) == works
    assert works or "lecture seule" in refusal
