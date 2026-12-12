"""Définitions propres à un tenant : registre isolé, mêmes portes du moteur."""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from xcore_doctype.document import DocumentService, TenantDocumentProxy
from xcore_doctype.core.errors import DoctypeError, NotFound, PermissionDenied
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