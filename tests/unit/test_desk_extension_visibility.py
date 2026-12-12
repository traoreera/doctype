"""Visibilité des extensions JavaScript du Desk (D28) : `GET /extensions` et `DocumentService.desk_extensions_visible`.

Une extension appartient à un plugin : elle n'est montrée qu'à qui peut ÉCRIRE au moins un DocType que ce plugin possède.
Un rôle qui ne donne que la lecture ne voit rien du module — les écrans de l'extension lisent les données du module.
Un plugin sans DocType n'a pas de module à juger : son extension reste visible (ses routes jugent leurs droits).
"""

from __future__ import annotations

import pytest

from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition


class _Log:
    def info(self, *a, **k): ...
    def error(self, *a, **k): ...


def _doctype(name: str, module: str) -> object:
    """Un DocType sans bloc `permissions` : les grants conventionnels `<module>:<doctype>:<action>` s'appliquent."""
    return parse_definition(
        {"schema_version": 1, "name": name, "module": module, "fields": [{"fieldname": "title", "fieldtype": "Text"}]}
    )


@pytest.fixture
def service(db, tables):
    reg = DocTypeRegistry()
    reg.register(_doctype("Invoice", "sales"), owner="sales")
    reg.register(_doctype("Credit Note", "sales"), owner="sales")
    reg.register(_doctype("Employee", "hr"), owner="hr")
    return DocumentService(reg, db, tables, logger=_Log())


def ctx_of(permissions: list[str], user: str = "u") -> RequestContext:
    return RequestContext("acme", {"sub": user, "permissions": permissions}, "http")


SERVED = ["sales", "hr", "mail"]  # `mail` : un plugin sans DocType, rien à juger


async def test_read_only_hides_the_extension(service):
    """La lecture seule ne suffit pas : les données du module se lisent dans ses écrans, pas dans l'extension."""
    ctx = ctx_of(["sales:invoice:read", "sales:credit_note:read", "hr:employee:read"])
    assert service.desk_extensions_visible(ctx, SERVED) == ["mail"]


async def test_write_on_any_doctype_of_the_plugin_shows_it(service):
    ctx = ctx_of(["sales:invoice:write", "hr:employee:read"])
    assert service.desk_extensions_visible(ctx, SERVED) == ["sales", "mail"]


async def test_no_grant_hides_it(service):
    assert service.desk_extensions_visible(ctx_of([]), SERVED) == ["mail"]


async def test_system_sees_everything(service):
    assert service.desk_extensions_visible(RequestContext.system("acme", "test"), SERVED) == SERVED


async def test_a_grant_of_another_module_does_not_count(service):
    """Écrire dans `hr` n'ouvre pas l'extension de `sales`."""
    ctx = ctx_of(["hr:employee:write"])
    assert service.desk_extensions_visible(ctx, SERVED) == ["hr", "mail"]


async def test_order_follows_the_served_list(service):
    ctx = ctx_of(["hr:employee:write", "sales:invoice:write"])
    assert service.desk_extensions_visible(ctx, ["mail", "hr", "sales"]) == ["mail", "hr", "sales"]
