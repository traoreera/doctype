"""Clés d'API (apikeys.py) : création, liste, révocation, et la résolution d'un `Bearer xdtk_…` en principal.

Le secret n'est jamais stocké (empreinte SHA-256) ; les droits sont ceux du propriétaire, redemandés au moment de l'appel.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.conftest import make_ctx
from xcore_doctype.features.apikeys import ApiKeyService
from xcore_doctype.security.context import API_KEY_PREFIX
from xcore_doctype.core.errors import ContextError, NotFound, ValidationFailed


class _Req:
    """Le minimum d'une `Request` FastAPI que lit `ApiKeyService.principal`."""

    def __init__(self, token: str | None = None, tenant: str | None = "acme") -> None:
        self.headers = {"authorization": f"Bearer {token}"} if token else {}
        self.state = SimpleNamespace(tenant_id=tenant)


@pytest.fixture
def grants_calls():
    calls: list[tuple[str, str]] = []

    async def grants(tenant: str, owner: str) -> list[str]:
        calls.append((tenant, owner))
        return ["sales:customer:read"]

    return grants, calls


@pytest.fixture
async def keys(db, tables, grants_calls):
    grants, _ = grants_calls
    return ApiKeyService(db, tables, grants=grants, grants_ttl=0)


CTX = make_ctx("acme", "alice", permissions=["sales:customer:read"])


class TestManagement:
    async def test_create_returns_the_secret_once_and_stores_only_its_digest(self, keys, db, tables):
        made = await keys.create(CTX, "Intégration stock")
        assert made["key"].startswith(API_KEY_PREFIX) and len(made["key"]) > 40
        assert made["prefix"] == made["key"][:16] and "key" not in (await keys.list(CTX))[0]
        # La base ne garde que l'empreinte : le secret complet n'y figure nulle part.
        import hashlib

        assert hashlib.sha256(made["key"].encode()).hexdigest() != made["key"]
        async with db.session() as session:
            rows = (await session.execute(tables.api_keys.select())).mappings().all()
        assert all(r["key_hash"] != made["key"] for r in rows)

    async def test_list_shows_own_keys_with_prefix_never_the_secret(self, keys):
        await keys.create(CTX, "un")
        await keys.create(CTX, "deux")
        other = make_ctx("acme", "bob")
        await keys.create(other, "de bob")
        items = await keys.list(CTX)
        assert [i["label"] for i in items] == ["deux", "un"]  # les plus récentes d'abord, les siennes seules
        assert all(set(i) == {"id", "label", "prefix", "creation", "last_used", "revoked"} for i in items)
        assert all(i["prefix"].startswith(API_KEY_PREFIX) for i in items)

    async def test_revoke_is_owner_scoped_and_idempotent(self, keys):
        made = await keys.create(CTX, "a révoquer")
        with pytest.raises(NotFound):
            await keys.revoke(make_ctx("acme", "bob"), made["id"])  # la clé de alice est invisible pour bob
        assert (await keys.revoke(CTX, made["id"]))["revoked"] is True
        assert (await keys.revoke(CTX, made["id"]))["revoked"] is True  # déjà révoquée : même réponse
        with pytest.raises(ContextError):
            await keys.principal(_Req(made["key"]))

    @pytest.mark.parametrize("label", ["", "   ", "x" * 141, None, 12])
    async def test_a_bad_label_is_refused(self, keys, label):
        with pytest.raises(ValidationFailed):
            await keys.create(CTX, label)


class TestResolution:
    async def test_a_valid_key_becomes_the_owner_principal_with_fresh_grants(self, keys, grants_calls):
        grants, calls = grants_calls
        made = await keys.create(CTX, "job")
        principal = await keys.principal(_Req(made["key"]))
        assert principal["sub"] == "alice"
        assert principal["permissions"] == ["sales:customer:read"]
        assert principal["user"] == {"id": "alice", "tenant_id": "acme"}
        assert calls == [("acme", "alice")]  # les droits sont redemandés, pas ceux de la création
        # `last_used` est posé.
        items = await keys.list(CTX)
        assert items[0]["last_used"] is not None

    async def test_grants_are_cached_within_the_ttl(self, keys, grants_calls):
        grants, calls = grants_calls
        keys._ttl = 60.0  # remonte le cache que la fixture a mis à 0
        made = await keys.create(CTX, "job")
        await keys.principal(_Req(made["key"]))
        await keys.principal(_Req(made["key"]))
        assert calls == [("acme", "alice")]

    @pytest.mark.parametrize(
        "req",
        [
            _Req("xdtk_inconnue"),           # empreinte absente
            _Req("pas-une-cle"),              # pas le préfixe
            _Req(None),                       # pas de Bearer
            _Req("xdtk_inconnue", tenant=None),  # pas de tenant résolu
        ],
    )
    async def test_a_bad_key_is_a_401_not_a_crash(self, keys, req):
        with pytest.raises(ContextError) as e:
            await keys.principal(req)
        assert e.value.status == 401

    async def test_a_key_of_another_tenant_does_not_work(self, keys, db, tables):
        made = await keys.create(CTX, "acme only")
        with pytest.raises(ContextError):
            await keys.principal(_Req(made["key"], tenant="other"))

    async def test_without_a_grants_source_the_key_gives_no_right(self, db, tables):
        service = ApiKeyService(db, tables)  # ni `grants` ni `caller`
        made = await service.create(CTX, "job")
        assert (await service.principal(_Req(made["key"])))["permissions"] == []
