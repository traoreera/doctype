"""Les périmètres fournis par un plugin (traoreera/doctype#96) : `match: {field, provider}`.

Ce que ces tests défendent : un utilisateur voit les documents de SA liste et eux seuls, en SQL comme en Python ; une liste vide, une
fonction absente, cassée ou trop lente n'accorde rien ; rien n'est demandé pour le système.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from tests.conftest import make_ctx
from xcore_doctype.core.errors import NotFound, PermissionDenied
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.scopes import MAX_SCOPE_VALUES, ScopeProviders

RULE = {"field": "mailbox", "provider": "mail.mailboxes"}
EMAIL = {
    "schema_version": 1, "name": "Email", "module": "mail",
    "fields": [{"fieldname": "mailbox", "fieldtype": "Text"}],
    "permissions": {a: [{"grant": f"mail:email:{a}", "match": RULE}] for a in ("read", "write", "create", "delete")},
}
GRANTS = [f"mail:email:{a}" for a in ("read", "write", "create", "delete")]
USER = make_ctx("acme", "ada", permissions=GRANTS)


class Log:
    def __init__(self):
        self.errors = []

    def info(self, *a, **k): ...
    def warning(self, *a, **k): ...
    def error(self, *a, **k):
        self.errors.append(k)


def providers(answer, log=None, **kw):
    out = ScopeProviders(log or Log(), **kw)

    async def fn(ctx):
        return await answer(ctx) if callable(answer) else answer

    out.register("mail", "mail.mailboxes", fn)
    return out


@pytest.fixture
async def svc(db, tables):
    reg = DocTypeRegistry()
    reg.register(parse_definition(EMAIL))
    docs = DocumentService(reg, db, tables, Log())
    for name in ("compta", "atelier", "contact", ""):
        await docs.create(RequestContext.system("acme", "imap"), "Email", {"mailbox": name} if name else {})
    return docs


async def test_the_list_holds_the_documents_of_every_value_and_no_other(svc):
    ctx = await providers(["compta", "atelier"]).resolve(USER)
    found = (await svc.list(ctx, "Email"))["items"]
    assert sorted(d["data"]["mailbox"] for d in found) == ["atelier", "compta"]  # ni « contact », ni le courriel sans boîte


async def test_writing_outside_the_list_is_refused(svc):
    ctx = await providers(["compta"]).resolve(USER)
    doc = await svc.create(ctx, "Email", {"mailbox": "compta"})
    with pytest.raises(PermissionDenied):
        await svc.create(ctx, "Email", {"mailbox": "atelier"})
    with pytest.raises(PermissionDenied):
        await svc.update(ctx, "Email", doc["name"], {"mailbox": "atelier"}, doc["version"])
    other = (await svc.list(RequestContext.system("acme", "t"), "Email", filters={"mailbox": "atelier"}))["items"][0]
    with pytest.raises(NotFound):
        await svc.get(ctx, "Email", other["name"])


async def boom(ctx):
    raise RuntimeError("panne")


async def slow(ctx):
    await asyncio.sleep(1)
    return ["compta"]


async def stubborn(ctx):
    """Avale son annulation, puis répond quand même."""
    try:
        await asyncio.sleep(1)
    except asyncio.CancelledError:
        await asyncio.sleep(0.3)
    return ["compta"]


async def blocking(ctx):
    time.sleep(0.1)  # bloque la boucle : aucun délai d'asyncio ne peut l'interrompre
    return ["compta"]


async def test_a_provider_that_swallows_its_cancellation_does_not_hold_the_request():
    started = time.monotonic()
    ctx = await providers(stubborn, timeout=0.05).resolve(USER)
    assert ctx.scopes == {"mail.mailboxes": frozenset()} and time.monotonic() - started < 0.25


@pytest.mark.parametrize("answer", [[], None, "compta", ["compta", ""], ["compta", 7], boom, slow, stubborn, blocking, [str(i) for i in range(MAX_SCOPE_VALUES + 1)]])
async def test_anything_but_a_usable_list_grants_nothing(svc, answer):
    ctx = await providers(answer, timeout=0.05).resolve(USER)
    with pytest.raises(PermissionDenied):
        await svc.list(ctx, "Email")


async def test_without_the_provider_or_before_resolution_nothing_is_granted(svc):
    with pytest.raises(PermissionDenied):
        await svc.list(USER, "Email")
    with pytest.raises(PermissionDenied):
        await svc.list(await ScopeProviders(Log()).resolve(USER), "Email")


async def test_the_system_is_never_asked():
    async def never(ctx):
        raise AssertionError("appelé")

    system = RequestContext.system("acme", "t")
    assert await providers(never).resolve(system) is system


def test_a_provider_belongs_to_its_plugin():
    registry = providers([])

    async def fn(ctx):
        return []

    for owner, name in (("crm", "mail.other"), ("mail", "mailboxes"), ("mail", "mail.mailboxes")):
        with pytest.raises(ValueError):
            registry.register(owner, name, fn)
    registry.unregister_owner("mail")
    registry.register("mail", "mail.mailboxes", fn)


@pytest.mark.parametrize("rule", [{"field": "mailbox"}, {"field": "mailbox", "provider": "mail.x", "principal_attr": "x"}])
def test_a_match_names_exactly_one_source(rule):
    definition = {**EMAIL, "permissions": {"read": [{"grant": "mail:email:read", "match": rule}]}}
    with pytest.raises(Exception, match="provider"):
        parse_definition(definition)
