"""Clés d'API (apikeys.py) : création, liste, révocation, et la résolution d'un `Bearer xdtk_…` en principal.

Le secret n'est jamais stocké (empreinte SHA-256) ; les droits sont ceux du propriétaire, redemandés au moment de l'appel.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from tests.conftest import make_ctx
from xcore_doctype.features.apikeys import GRANTS_RETRY, GRANTS_TTL, LAST_USED_EVERY, ApiKeyService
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


# ── Ce que coûte l'identité d'un appel, et ce qu'une panne lui fait ──────────────────────────────────────────────────────
class _Time:
    """L'horloge monotone du module, qu'un test avance à la main."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clockwork(monkeypatch):
    fake = _Time()
    monkeypatch.setattr("xcore_doctype.features.apikeys.time", fake)
    return fake


class _Watched:
    """La base du test, qui COMPTE les `UPDATE` (la seule écriture d'un appel par clé) et peut les refuser comme une base occupée."""

    def __init__(self, db, *, busy: bool = False) -> None:
        self._db, self.busy, self.updates = db, busy, 0

    def session(self):
        return _WatchedSession(self, self._db.session())


class _WatchedSession:
    def __init__(self, watch: _Watched, inner) -> None:
        self._watch, self._inner, self._session = watch, inner, None

    async def __aenter__(self):
        self._session = await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._inner.__aexit__(*exc)

    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_update", False):
            self._watch.updates += 1
            if self._watch.busy:
                raise OperationalError("UPDATE xdt_api_key", {}, Exception("database is locked"))
        return await self._session.execute(statement, *args, **kwargs)

    async def commit(self):
        return await self._session.commit()


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, dict]] = []

    def warning(self, message: str, **fields) -> None:
        self.lines.append((message, fields))


async def _one_request(service: ApiKeyService, secret: str):
    """Les DEUX portes d'une requête d'xcore 2.11 : le middleware (le jeton seul), puis la route (la requête et son tenant)."""
    await service.principal_by_token(secret)
    return await service.principal(_Req(secret))


class TestTheLastUseIsAnIndicationNotALog:
    async def test_the_two_doors_of_a_request_write_it_once(self, db, tables, grants_calls, clockwork):
        watched = _Watched(db)
        service = ApiKeyService(watched, tables, grants=grants_calls[0])
        made = await service.create(CTX, "job")
        await _one_request(service, made["key"])
        assert watched.updates == 1
        assert (await service.list(CTX))[0]["last_used"] is not None

    async def test_it_is_not_written_again_within_the_period_and_is_once_it_has_passed(self, db, tables, grants_calls, clockwork):
        stamps = iter(datetime(2026, 12, 23, 8, minute, tzinfo=UTC) for minute in range(10))
        watched = _Watched(db)
        service = ApiKeyService(watched, tables, grants=grants_calls[0], clock=lambda: next(stamps))
        made = await service.create(CTX, "job")  # 08:00, la création
        await _one_request(service, made["key"])  # 08:01
        clockwork.now += LAST_USED_EVERY - 1
        await _one_request(service, made["key"])
        assert watched.updates == 1
        assert (await service.list(CTX))[0]["last_used"].startswith("2026-12-23T08:01")
        clockwork.now += 1
        await _one_request(service, made["key"])  # 08:02
        assert watched.updates == 2
        assert (await service.list(CTX))[0]["last_used"].startswith("2026-12-23T08:02")

    async def test_each_key_has_its_own(self, db, tables, grants_calls, clockwork):
        watched = _Watched(db)
        service = ApiKeyService(watched, tables, grants=grants_calls[0])
        first, second = await service.create(CTX, "une"), await service.create(CTX, "autre")
        await _one_request(service, first["key"])
        by_label = {i["label"]: i["last_used"] for i in await service.list(CTX)}
        assert by_label["une"] is not None and by_label["autre"] is None
        await _one_request(service, second["key"])  # dans la même minute : la clé voisine n'a rien retenu pour elle
        assert watched.updates == 2
        assert all(i["last_used"] is not None for i in await service.list(CTX))

    async def test_two_organisations_never_share_what_is_remembered(self, db, tables, grants_calls, clockwork):
        """La mémoire est par (organisation, clé) : deux clés de même identifiant chez deux organisations s'écrivent chacune."""
        watched = _Watched(db)
        service = ApiKeyService(watched, tables, grants=grants_calls[0])
        ours = await service.create(CTX, "job")
        theirs = await service.create(make_ctx("globex", "alice"), "job")
        async with db.session() as session:  # le même identifiant des deux côtés : la clé primaire est (organisation, id)
            await session.execute(tables.api_keys.update().where(tables.api_keys.c.tenant_id == "globex").values(id=ours["id"]))
            await session.commit()
        await _one_request(service, ours["key"])
        assert (await service.list(make_ctx("globex", "alice")))[0]["last_used"] is None  # notre appel n'écrit pas chez eux
        await service.principal_by_token(theirs["key"])
        await service.principal(_Req(theirs["key"], tenant="globex"))
        assert watched.updates == 2
        assert (await service.list(make_ctx("globex", "alice")))[0]["last_used"] is not None

    async def test_simultaneous_calls_of_one_key_write_it_once(self, db, tables, grants_calls, clockwork):
        watched = _Watched(db)
        service = ApiKeyService(watched, tables, grants=grants_calls[0])
        made = await service.create(CTX, "job")
        principals = await asyncio.gather(*(service.principal_by_token(made["key"]) for _ in range(8)))
        assert {p["sub"] for p in principals} == {"alice"}
        assert watched.updates == 1

    async def test_a_key_used_then_revoked_is_refused_at_the_very_next_call(self, db, tables, grants_calls, clockwork):
        """Rien n'est retenu de la VALIDITÉ d'une clé : seule l'heure de la dernière écriture l'est."""
        service = ApiKeyService(db, tables, grants=grants_calls[0])
        made = await service.create(CTX, "job")
        await _one_request(service, made["key"])
        await service.revoke(CTX, made["id"])
        with pytest.raises(ContextError) as refused:
            await service.principal_by_token(made["key"])  # la porte du middleware
        assert refused.value.status == 401
        with pytest.raises(ContextError):
            await service.principal(_Req(made["key"]))  # celle de la route


class TestABusyDatabaseDoesNotRefuseAValidKey:
    async def test_the_call_passes_with_the_owner_s_rights_and_says_so_in_the_log(self, db, tables, grants_calls, clockwork):
        made = await ApiKeyService(db, tables).create(CTX, "job")
        watched, log = _Watched(db, busy=True), _Log()
        service = ApiKeyService(watched, tables, grants=grants_calls[0], logger=log)
        principal = await _one_request(service, made["key"])
        assert principal["sub"] == "alice" and principal["permissions"] == ["sales:customer:read"]
        assert [line[0] for line in log.lines] == ["api key last use not recorded"]
        assert log.lines[0][1]["key_id"] == made["id"] and "plugin" not in log.lines[0][1] and "msg" not in log.lines[0][1]
        assert (await ApiKeyService(db, tables).list(CTX))[0]["last_used"] is None

    async def test_a_busy_database_is_not_asked_again_at_every_call(self, db, tables, grants_calls, clockwork):
        made = await ApiKeyService(db, tables).create(CTX, "job")
        watched = _Watched(db, busy=True)
        service = ApiKeyService(watched, tables, grants=grants_calls[0])
        for _ in range(5):
            await _one_request(service, made["key"])
        assert watched.updates == 1  # une tentative par période, pas une par appel
        watched.busy = False
        clockwork.now += LAST_USED_EVERY
        await _one_request(service, made["key"])
        assert watched.updates == 2
        assert (await service.list(CTX))[0]["last_used"] is not None

    async def test_a_revoked_key_stays_refused_while_the_database_is_busy(self, db, tables, grants_calls, clockwork):
        plain = ApiKeyService(db, tables)
        made = await plain.create(CTX, "job")
        await plain.revoke(CTX, made["id"])
        service = ApiKeyService(_Watched(db, busy=True), tables, grants=grants_calls[0])
        with pytest.raises(ContextError):
            await service.principal_by_token(made["key"])


class _Xauth:
    """`ctx.caller` vers xauth : une suite de réponses (une exception est LEVÉE), la dernière répétée."""

    def __init__(self, *answers) -> None:
        self.answers, self.calls = list(answers), 0

    async def __call__(self, plugin, action, payload, **kwargs):
        self.calls += 1
        answer = self.answers[0] if len(self.answers) == 1 else self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


GRANTED = {"status": "ok", "permissions": ["sales:customer:read"]}


class TestWithoutAnAnswerFromXauth:
    @pytest.mark.parametrize(
        "silence",
        [
            RuntimeError("xauth n'est pas chargé"),
            {"status": "error", "code": "error", "msg": "Erreur interne d'xauth"},
            {"status": "error", "code": "error", "permissions": ["sales:customer:read"]},  # une erreur ne donne jamais de droit
            None,
            {"status": "ok", "permissions": "sales:customer:read"},  # pas une liste
        ],
    )
    async def test_the_key_has_no_right_and_xauth_is_asked_again_soon(self, db, tables, clockwork, silence):
        xauth, log = _Xauth(silence, GRANTED), _Log()
        service = ApiKeyService(db, tables, caller=xauth, plugin_name="xcore-doctype", logger=log)
        made = await service.create(CTX, "job")
        assert (await _one_request(service, made["key"]))["permissions"] == []  # échec fermé
        assert xauth.calls == 1  # … et les deux portes n'ont demandé qu'une fois
        assert len(log.lines) == 1 and log.lines[0][0].startswith("api key rights")
        clockwork.now += GRANTS_RETRY - 0.5
        assert (await _one_request(service, made["key"]))["permissions"] == []
        assert xauth.calls == 1  # xauth n'est pas martelé
        clockwork.now += 0.5
        assert (await _one_request(service, made["key"]))["permissions"] == ["sales:customer:read"]
        assert xauth.calls == 2

    async def test_an_answer_is_kept_for_the_whole_period_even_an_empty_one(self, db, tables, clockwork):
        """Un membre SANS droit est une réponse : elle vaut `GRANTS_TTL`, pas le délai d'une panne."""
        xauth = _Xauth({"status": "ok", "permissions": []}, GRANTED)
        service = ApiKeyService(db, tables, caller=xauth, plugin_name="xcore-doctype")
        made = await service.create(CTX, "job")
        assert (await _one_request(service, made["key"]))["permissions"] == []
        clockwork.now += GRANTS_TTL - 1
        assert (await _one_request(service, made["key"]))["permissions"] == []
        assert xauth.calls == 1
        clockwork.now += 1
        assert (await _one_request(service, made["key"]))["permissions"] == ["sales:customer:read"]

    async def test_rights_given_are_kept_for_the_period_then_asked_again(self, db, tables, clockwork):
        xauth = _Xauth(GRANTED, {"status": "ok", "permissions": []})
        service = ApiKeyService(db, tables, caller=xauth, plugin_name="xcore-doctype")
        made = await service.create(CTX, "job")
        assert (await _one_request(service, made["key"]))["permissions"] == ["sales:customer:read"]
        clockwork.now += GRANTS_TTL - 1
        assert (await _one_request(service, made["key"]))["permissions"] == ["sales:customer:read"]
        clockwork.now += 1
        assert (await _one_request(service, made["key"]))["permissions"] == []  # le rôle retiré ferme la clé
        assert xauth.calls == 2

    async def test_xauth_is_asked_for_the_owner_in_the_key_s_organisation_as_this_plugin(self, db, tables, clockwork):
        asked: list[tuple] = []

        async def caller(plugin, action, payload, **kwargs):
            asked.append((plugin, action, payload, kwargs))
            return GRANTED

        service = ApiKeyService(db, tables, caller=caller, plugin_name="xcore-doctype")
        made = await service.create(CTX, "job")
        await _one_request(service, made["key"])
        assert asked == [("auth", "xauth.user.permissions", {"user_id": "alice", "tenant_id": "acme"}, {"caller": "xcore-doctype", "tenant_id": "acme", "principal": None})]
