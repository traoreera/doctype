"""L'aide à la saisie d'un champ texte (`picker`, `picker_from`, `picker_types`) : ce que la définition refuse au chargement, ce que `/meta`
en dit, et qu'elle ne change rien d'autre — la valeur reste un texte, jugé comme avant."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.conftest import make_ctx
from xcore_doctype import system_plugin_dir
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.features.devtools import definition as origin_of
from xcore_doctype.features.tenant_doctypes import TenantDocTypeDefinitions

TYPE = {"fieldname": "kind", "fieldtype": "Text", "picker": "doctype"}


class Log:
    def info(self, *a, **k): ...
    def warning(self, *a, **k): ...
    def error(self, *a, **k): ...


def rule(*fields, **kw):
    return {"schema_version": 1, "name": "Regle", "module": "helpdesk", "fields": [TYPE, *fields], **kw}


GOOD = [
    {"fieldname": "watched", "fieldtype": "Text", "picker": "field", "picker_from": "kind", "picker_types": ["Text", "Link"]},
    {"fieldname": "only_if", "fieldtype": "Text", "picker": "condition", "picker_from": "kind"},
    {"fieldname": "title", "fieldtype": "Text", "picker": "template", "picker_from": "kind"},
    {"fieldname": "body", "fieldtype": "LongText", "picker": "template", "picker_from": "kind"},
    {"fieldname": "who", "fieldtype": "Text", "picker": "member", "format": "email"},
    {"fieldname": "way", "fieldtype": "Text", "picker": "channel"},
    {"fieldname": "report", "fieldtype": "Text", "picker": "report"},
    {"fieldname": "plain", "fieldtype": "Text"},
]


def test_meta_says_the_picker_and_says_nothing_where_there_is_none(db, tables):
    reg = DocTypeRegistry()
    reg.register(parse_definition({"schema_version": 1, "name": "Ligne", "istable": True, "fields": [{"fieldname": "who", "fieldtype": "Text", "picker": "member"}]}))
    reg.register(parse_definition(rule(*GOOD, {"fieldname": "rows", "fieldtype": "Table", "options": "Ligne"})))
    svc = DocumentService(reg, db, tables, Log())
    ctx = make_ctx("acme", "u", permissions=["helpdesk:regle:read"])
    meta = svc.get_meta(ctx, "Regle")
    said = {f["fieldname"]: {k: v for k, v in f.items() if k.startswith("picker")} for f in meta["fields"]}
    assert said["kind"] == {"picker": "doctype"}
    assert said["watched"] == {"picker": "field", "picker_from": "kind", "picker_types": ["Text", "Link"]}
    assert said["body"] == {"picker": "template", "picker_from": "kind"} and said["way"] == {"picker": "channel"}
    assert said["plain"] == {} and said["rows"] == {}  # la clé est ABSENTE, pas nulle
    [row] = meta["children"]["Ligne"]["fields"]
    assert row["picker"] == "member" and "picker_from" not in row
    # Le constructeur de DocTypes rend la définition d'origine : le YAML qu'on télécharge garde l'aide.
    made = origin_of(svc, ctx, "Regle", enabled=True)
    text = made["yaml"] if "yaml" in made else yaml.safe_dump(made)
    assert "picker_from: kind" in text and "picker: doctype" in text


@pytest.mark.parametrize("field, why", [
    ({"fieldtype": "Text", "picker": "liste"}, "picker"),
    ({"fieldtype": "Int", "picker": "doctype"}, "n'a de sens que pour un Text"),
    ({"fieldtype": "LongText", "picker": "condition", "picker_from": "kind"}, "n'a de sens que pour un Text"),
    ({"fieldtype": "TextEditor", "picker": "template", "picker_from": "kind"}, "un Text ou un LongText"),
    ({"fieldtype": "Text", "picker": "doctype", "format": "email"}, "ne vont pas ensemble"),
    ({"fieldtype": "Text", "picker": "member", "format": "phone"}, "ne vont pas ensemble"),
    ({"fieldtype": "Text", "picker": "field"}, "exige `picker_from`"),
    ({"fieldtype": "Text", "picker": "condition"}, "exige `picker_from`"),
    ({"fieldtype": "Text", "picker": "template"}, "exige `picker_from`"),
    ({"fieldtype": "Text", "picker": "member", "picker_from": "kind"}, "`picker_from` n'a de sens que pour"),
    ({"fieldtype": "Text", "picker_from": "kind"}, "qu'avec `picker`"),
    ({"fieldtype": "Text", "picker_types": ["Text"]}, "qu'avec `picker`"),
    ({"fieldtype": "Text", "picker": "condition", "picker_from": "kind", "picker_types": ["Text"]}, "que pour `picker: field`"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "kind", "picker_types": []}, "picker_types"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "kind", "picker_types": ["Texte"]}, "picker_types"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "kind", "picker_types": ["Text", "Text"]}, "répète un type"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "nulle_part"}, "ne nomme aucun champ"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "plain"}, "avec `picker: doctype`"),
    ({"fieldtype": "Text", "picker": "field", "picker_from": "x"}, "avec `picker: doctype`"),  # lui-même
])
def test_a_faulty_picker_is_a_load_error(field, why):
    with pytest.raises(InvalidDefinition) as err:
        parse_definition(rule({"fieldname": "plain", "fieldtype": "Text"}, {"fieldname": "x", **field}))
    assert why in str(err.value)


@pytest.mark.parametrize("picker", ["field", "condition", "template", "channel", "report"])
def test_a_row_only_picks_a_type_or_a_member(picker):
    extra = {"picker_from": "kind"} if picker in ("field", "condition", "template") else {}
    with pytest.raises(InvalidDefinition) as err:
        parse_definition({"schema_version": 1, "name": "Ligne", "istable": True, "fields": [TYPE, {"fieldname": "x", "fieldtype": "Text", "picker": picker, **extra}]})
    assert "n'est pas pris en charge dans les lignes" in str(err.value)


def test_nothing_visible_reads_a_reserved_field_through_a_picker():
    """`picker_from` fait lire le nom du type : le champ qui s'en sert doit être au moins aussi réservé que lui (droits par champ)."""
    reserved = {"read": ["helpdesk:regle:secret"]}
    seen = {"fieldname": "watched", "fieldtype": "Text", "picker": "field", "picker_from": "kind"}
    closed = {**rule(seen), "fields": [{**TYPE, "permissions": reserved}, seen]}
    with pytest.raises(InvalidDefinition) as err:
        parse_definition(closed)
    assert "picker_from" in str(err.value)
    parse_definition({**closed, "fields": [{**TYPE, "permissions": reserved}, {**seen, "permissions": reserved}]})


def test_adding_a_picker_is_not_a_change_of_the_stored_schema():
    """Un DocType d'organisation qui a des documents refuse qu'on change ses champs : une aide à la saisie n'en change aucun."""
    bare = [{k: v for k, v in f.items() if not k.startswith("picker")} for f in (TYPE, *GOOD)]
    before = parse_definition({**rule(), "fields": bare})
    assert TenantDocTypeDefinitions._schema_signature(before) == TenantDocTypeDefinitions._schema_signature(parse_definition(rule(*GOOD)))


def test_the_system_doctypes_offer_a_choice_wherever_a_name_was_to_be_typed():
    reg = DocTypeRegistry()
    reg.load_dir(system_plugin_dir() / "doctypes", owner="system")
    said = {(n, f.fieldname): f.picker for n in reg.names() for f in reg.get(n).definition.fields if f.picker}
    assert said == {
        ("Notification Rule", "document_type"): "doctype", ("Notification Rule", "value_field"): "field",
        ("Notification Rule", "recipient_field"): "field", ("Notification Rule", "condition"): "condition",
        ("Notification Rule", "subject"): "template", ("Notification Rule", "message"): "template",
        ("Notification Rule", "plugin_channel"): "channel", ("Notification Rule Recipient", "email"): "member",
        ("Assignment Rule", "document_type"): "doctype", ("Assignment Rule", "condition"): "condition",
        ("Assignment Rule", "assignee"): "member", ("Assignment Rule", "assignee_field"): "field",
        ("Recurring Document", "document_type"): "doctype", ("User Permission", "member"): "member",
        ("User Permission", "allow"): "doctype", ("User Permission", "applies_to"): "doctype", ("Email Report", "report"): "report",
    }


@pytest.mark.parametrize("name", ["notification_rule", "notification_rule_recipient", "assignment_rule", "recurring_document", "user_permission", "email_report"])
def test_every_word_of_these_forms_exists_in_english(name):
    root = Path(system_plugin_dir())
    words = yaml.safe_load((root / "translations" / "en.yaml").read_text(encoding="utf-8"))["messages"]
    d = yaml.safe_load((root / "doctypes" / f"{name}.yaml").read_text(encoding="utf-8"))
    shown = [d["label"], *(s.get("section") for s in d.get("layout", []))]
    for f in d["fields"]:
        shown += [f.get("label"), f.get("description"), *(f["options"] if f["fieldtype"] == "Select" else [])]
    assert [w for w in shown if w and w not in words] == []
