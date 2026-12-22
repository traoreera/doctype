"""Définitions propres à un tenant : registre isolé, mêmes portes du moteur."""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from xcore_doctype.document import DocumentService, TenantDocumentProxy
from xcore_doctype.core.errors import DoctypeError, NotFound, PermissionDenied, ValidationFailed
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.features.tenant_doctypes import TenantDocTypeDefinitions


class Log:
    def info(self, *args, **kwargs): ...
    def error(self, *args, **kwargs): ...


NOTE = {
    "schema_version": 1,
    "name": "Tenant Note",
    "module": "custom",
    "fields": [{"fieldname": "title", "fieldtype": "Text", "required": True}],
}


@pytest.fixture
def documents(db, tables):
    return DocumentService(DocTypeRegistry(), db, tables, Log())


async def test_custom_doctypes_are_loaded_only_into_their_tenants_registry(documents):
    grants = ["system:system_settings:write"]
    acme = make_ctx("acme", "admin", permissions=grants)
    globex = make_ctx("globex", "admin", permissions=grants)
    definitions = TenantDocTypeDefinitions(documents)
    checked = await definitions.check(acme, NOTE)
    assert checked["name"] == NOTE["name"]
    saved = await definitions.save(acme, NOTE)
    assert saved["definition"]["module"] == "custom"

    desk = TenantDocumentProxy(documents)
    assert any(item["name"] == NOTE["name"] for item in await desk.list_meta(acme))
    assert all(item["name"] != NOTE["name"] for item in await desk.list_meta(globex))

    made = await desk.create(acme, NOTE["name"], {"title": "Acme"})
    assert (await desk.get(acme, NOTE["name"], made["name"]))["data"] == {"title": "Acme"}
    with pytest.raises(NotFound) as err:
        await desk.get(globex, NOTE["name"], made["name"])
    assert err.value.code == "doctype_not_found"
    assert not documents._registry.has(NOTE["name"])

    with pytest.raises(DoctypeError) as err:
        await definitions.save(make_ctx("acme", "reader", permissions=[]), {**NOTE, "name": "Private Note"})
    assert err.value.code == "permission_denied"
    renamed_label = await definitions.save(acme, {**NOTE, "label": "Note privée"})
    assert renamed_label["definition"]["label"] == "Note privée"
    changed_schema = {**NOTE, "fields": [*NOTE["fields"], {"fieldname": "status", "fieldtype": "Text"}]}
    with pytest.raises(DoctypeError) as err:
        await definitions.save(acme, changed_schema)
    assert err.value.code == "doctype_in_use"
    with pytest.raises(DoctypeError) as err:
        await definitions.delete(acme, NOTE["name"])
    assert err.value.code == "doctype_in_use"

    # Les droits ne figent pas la structure : ils se rouvrent après la première fiche, et s'appliquent tout de suite.
    reader = make_ctx("acme", "reader", permissions=[])
    with pytest.raises(NotFound):  # avant : invisible pour tout non-administrateur (lecture d'un document nommé → 404)
        await desk.get(reader, NOTE["name"], made["name"])
    reopened = await definitions.save(acme, {**NOTE, "permissions": {"read": ["@authenticated"]}})
    assert reopened["definition"]["permissions"]["read"] == ["@authenticated"]
    assert (await desk.get(reader, NOTE["name"], made["name"]))["data"]["title"] == "Acme"
    with pytest.raises(PermissionDenied):  # écrire reste réservé aux administrateurs (actions non déclarées)
        await desk.create(reader, NOTE["name"], {"title": "no"})


FAULTY_RULES = {
    "lecture seule": {"state": "Vu"}, "couleur": {"colour": "red"}, "durée": {"spent": "3600"}, "pourcentage": {"done": 101},
}


async def test_an_organisation_declares_no_index_and_a_new_type_asks_for_a_pass(documents):
    """La table est commune à toutes les organisations ; et un plugin parti a pu laisser des index sous le nom du nouveau type."""
    admin = make_ctx("acme", "admin", permissions=["system:system_settings:write"])
    definitions, asked = TenantDocTypeDefinitions(documents), []
    documents.on_types = lambda: asked.append(1)
    note = {**NOTE, "fields": [*NOTE["fields"], {"fieldname": "day", "fieldtype": "Date"}]}
    for door in (definitions.check, definitions.save):
        with pytest.raises(ValidationFailed, match="ne déclare pas d'index"):
            await door(admin, {**note, "indexes": [["day"]]})
    assert not asked
    await definitions.save(admin, note)
    assert asked == [1]


@pytest.mark.parametrize("values", FAULTY_RULES.values(), ids=FAULTY_RULES)
async def test_a_rule_accepted_before_never_closes_the_organisations_documents(documents, values):
    """Une valeur de `set` que les versions d'avant acceptaient : la refuser à la RELECTURE rendait 503 tous les types de l'organisation,
    ceux des plugins compris, sans moyen de réparer depuis l'application."""
    from xcore_doctype.features.overrides import KIND_TENANT_DOCTYPE

    def note(*rules):
        return {
            **NOTE,
            "fields": [
                *NOTE["fields"], {"fieldname": "state", "fieldtype": "Text", "read_only": True}, {"fieldname": "colour", "fieldtype": "Color"},
                {"fieldname": "spent", "fieldtype": "Duration"}, {"fieldname": "done", "fieldtype": "Percent"},
            ],
            "automations": [{"name": "mark", "on": ["create"], "do": [{"type": "set", "values": v}]} for v in rules],
        }

    acme = make_ctx("acme", "admin", permissions=["system:system_settings:write"])
    definitions, desk = TenantDocTypeDefinitions(documents), TenantDocumentProxy(documents)
    for door in (definitions.check, definitions.save):  # une définition qu'on propose reste jugée en entier
        with pytest.raises(ValidationFailed, match="automations.mark.set"):
            await door(acme, note(values))
    sound = (await definitions.save(acme, note()))["definition"]
    async with documents._query(acme) as q:  # telle qu'une version d'avant l'a enregistrée
        await q.put_override(KIND_TENANT_DOCTYPE, NOTE["name"], owner="org", config={"definition": {**sound, "automations": note(values)["automations"]}})

    made = await desk.create(acme, NOTE["name"], {"title": "Acme"})
    assert (await desk.get(acme, NOTE["name"], made["name"]))["data"]["title"] == "Acme"
    await definitions.save(acme, {**NOTE, "name": "Other Note"})  # les autres types s'enregistrent toujours
    # La règle se corrige même quand le type a des documents : elle ne change pas leur lecture.
    fixed = await definitions.save(acme, note({"title": "Vu"}))
    assert fixed["definition"]["automations"][0]["do"][0]["values"] == {"title": "Vu"}


async def test_an_unused_custom_doctype_is_deleted(documents):
    acme = make_ctx("acme", "admin", permissions=["system:system_settings:write"])
    definitions = TenantDocTypeDefinitions(documents)
    await definitions.save(acme, NOTE)
    assert await definitions.delete(acme, NOTE["name"]) == {"deleted": True}
    assert (await definitions.list(acme))["items"] == []
    with pytest.raises(DoctypeError) as err:
        await definitions.delete(acme, NOTE["name"])
    assert err.value.code == "doctype_not_found"
