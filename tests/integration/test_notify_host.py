"""« Prévenir quelqu'un » sur un vrai hôte : `POST /notify`, `doc.notify`, le service `doctype_notifier`, et la route d'organisation d'xpulse.

Les deux derniers tests vont jusqu'au bout avec le VRAI xauth et le VRAI xpulse : la notification est dans la cloche du destinataire, et le
signal arrive dans SON flux SSE, ouvert par HTTP comme le fait le Desk.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
import yaml

from tests.integration.conftest import XAUTH_ADMIN, boot_host
from tests.integration.test_h2_api import ADA, GRANTS, MEMBERS, RITA, make, plugins, sent
from tests.integration.test_notification_rules_api import RULES, with_system
from tests.integration.test_platform import PLATFORM, keys
from tests.integration.test_xauth_real import PLUGINS, RITA as RITA_ACCOUNT, add_member, admin, login
from tests.support import XAUTH_DIR

XPULSE = {"xpulse": PLATFORM["xpulse"]}
needs_xauth = pytest.mark.skipif(not XAUTH_DIR.is_dir(), reason="le vrai xauth (app/auth, ou le sous-module vendor/auth) est absent de ce poste")


def system_plugin() -> dict:
    return {"system": with_system()["system"]}


async def test_a_reader_writes_about_a_document_and_only_who_manages_rules_writes_without_one(tmp_path):
    async with boot_host(tmp_path, inline_plugins=with_system(), auth_members=MEMBERS) as h:
        reader, manager = h.token(sub=ADA, permissions=GRANTS), h.token(sub=ADA, permissions=RULES)
        name = (await make(h, reader, "Place", {"label": "Paris"}))["name"]
        r = await h.http("POST", "/notify", token=reader, json={"users": ["rita@acme.test"], "message": "Regarde", "doctype": "Place", "name": name})
        assert r.status_code == 200 and r.json() == {"sent": 1}, r.text
        assert sent(h)[-1] == {"tenant_id": "acme", "user_ids": [RITA], "title": "Message de ada@acme.test", "message": "Regarde", "type": "MESSAGE",
                               "link": f"#/app/Place/{name}"}
        plain = {"users": [RITA], "message": "Réunion à 14 h", "title": "Ce soir"}
        r = await h.http("POST", "/notify", token=reader, json=plain)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "notify_reserved"
        out = await h.action("doc.notify", plain, token=manager)
        assert out["status"] == "ok" and out["sent"] == 1, out
        assert sent(h)[-1]["title"] == "Ce soir" and sent(h)[-1]["message"] == "Réunion à 14 h\n— ada@acme.test"
        # La provenance ne se demande pas : aucun champ ne la porte.
        r = await h.http("POST", "/notify", token=manager, json={**plain, "sender": "rita@acme.test"})
        assert r.status_code == 422
        assert (await h.action("doc.notify", {**plain, "sender": "rita@acme.test"}, token=manager))["status"] == "error"
        r = await h.http("POST", "/notify", token=manager, json={**plain, "users": ["bob@ailleurs.test"]})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_user"
        assert (await h.http("POST", "/notify", token=None, json=plain)).status_code == 401
        assert len(sent(h)) == 2


async def test_a_bell_that_refuses_answers_502_never_a_false_success(tmp_path):
    async with boot_host(tmp_path, inline_plugins=plugins(), auth_members=MEMBERS, auth_callers=["un-autre-plugin"]) as h:
        ada = h.token(sub=ADA, permissions=GRANTS)
        name = (await make(h, ada, "Place", {"label": "Paris"}))["name"]
        body = {"users": [RITA], "message": "?", "doctype": "Place", "name": name}
        r = await h.http("POST", "/notify", token=ada, json=body)
        assert r.status_code == 502 and r.json()["detail"]["code"] == "notification_not_sent", r.text
        assert (await h.action("doc.notify", body, token=ada))["code"] == "notification_not_sent"


MODULE = '''
from xcore.sdk import TrustedBase, error


class Plugin(TrustedBase):
    async def on_load(self):
        self.notifier = self.get_service("doctype_notifier")

    async def handle(self, action, payload):
        return error("no actions", "unknown_action")
'''


async def test_a_plugin_rings_the_bell_through_the_exported_service(tmp_path):
    async with boot_host(tmp_path, inline_plugins={"export": (MODULE, {})}, auth_members=MEMBERS) as h:
        notifier = h.xcore.plugins._loader.get("export")._instance.notifier
        assert await notifier.notify("acme", ["rita@acme.test", "bob@ailleurs.test"], title="Export prêt", link="#/app/Export/E-1") == 1
        assert sent(h) == [{"tenant_id": "acme", "user_ids": [RITA], "title": "Export prêt", "type": "MESSAGE", "link": "#/app/Export/E-1"}]


# ── xpulse : écrire en direct à un membre de son organisation ───────────────────────────────────


async def _publish(h, token, **body):
    return await h.client.post(f"{h.prefix}/xpulse/tenant/publish", json={"user_id": RITA, "text": "coucou", **body}, headers=h.headers(token, "acme"))


async def _listen(pubsub, channel: str, user_id: str):
    """Le premier message que CET utilisateur reçoit sur ce canal (ce que la route `/stream` relaie)."""
    async for chunk in pubsub.stream([channel], user_id=user_id, unfiltered_channels={channel} if channel.startswith("tenant-") else set()):
        return json.loads(chunk.split("data: ", 1)[1])


async def test_xpulse_publishes_to_a_member_and_never_outside_the_organisation(tmp_path, monkeypatch):
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, link_plugins=XPULSE, auth_members=MEMBERS, auth_callers=["xcore-doctype", "xpulse"]) as h:
        boss, pubsub = h.token(sub=ADA, permissions=["xpulse:tenant:publish"]), h.xcore.services.get("ext.pubsub")
        mine, theirs = asyncio.create_task(_listen(pubsub, "notification", RITA)), asyncio.create_task(_listen(pubsub, "tenant-globex", "-"))
        await asyncio.sleep(0.05)
        r = await _publish(h, boss)
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(mine, 5) == {"user_id": RITA, "text": "coucou"}
        assert (await _publish(h, boss, user_id="un-inconnu")).status_code == 403
        # Un canal de diffusion n'est pas filtré par destinataire : il porterait le texte à toute une AUTRE organisation.
        for channel in ("tenant-globex", "tenant-acme", "system"):
            assert (await _publish(h, boss, channels=[channel])).status_code == 403
        assert (await _publish(h, h.token(sub=ADA))).status_code == 403  # sans le grant
        await asyncio.sleep(0.1)
        assert not theirs.done()
        theirs.cancel()


async def test_a_deactivated_member_is_out_of_reach_of_the_api_and_of_xpulse(tmp_path, monkeypatch):
    """L'annuaire dit `active: false` : ni `/notify` ni `/tenant/publish` ne répondent un faux succès, et `/users` rend encore son nom."""
    keys(tmp_path, monkeypatch)
    members = {"acme": [m if m["id"] != RITA else {**m, "active": False} for m in MEMBERS["acme"]]}
    async with boot_host(tmp_path, inline_plugins=with_system(), link_plugins=XPULSE, auth_members=members, auth_callers=["xcore-doctype", "xpulse"]) as h:
        boss = h.token(sub=ADA, permissions=[*RULES, "xpulse:tenant:publish"])
        assert (await _publish(h, boss)).status_code == 403
        r = await h.http("POST", "/notify", token=boss, json={"users": [RITA], "message": "?"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_user" and "désactivé" in r.text, r.text
        assert (await h.http("GET", "/users", token=boss, params={"ids": RITA})).json()["items"][RITA]["name"] == "rita@acme.test"
        assert sent(h) == []


async def test_xpulse_says_the_directory_is_closed_rather_than_not_a_member(tmp_path, monkeypatch):
    """`xpulse` absent d'`allowed_callers` d'auth : la route répondait « User not in your organization » à propos de VRAIS membres."""
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, link_plugins=XPULSE, auth_members=MEMBERS) as h:
        assert (await _publish(h, h.token(sub=ADA, permissions=["xpulse:tenant:publish"]))).status_code == 503


# ── Bout à bout : le vrai xauth, le vrai xpulse, un vrai flux HTTP ──────────────────────────────


@asynccontextmanager
async def served(app):
    """L'hôte derrière un vrai serveur HTTP : `ASGITransport` attend la fin de la réponse, un flux SSE n'en a pas."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


def _listeners(h, channels: list[str]) -> list[int] | None:
    """Combien d'abonnés le bus de l'hôte compte sur chacun de ces canaux ; `None` s'il ne sait pas le dire (un autre bus que celui,
    en mémoire, des tests)."""
    queues = getattr(getattr(h.xcore.services.get("ext.pubsub"), "provider", None), "_queues", None)
    return None if queues is None else [len(queues.get(c, ())) for c in channels]


@asynccontextmanager
async def stream(h, url: str, token: str, tenant: str):
    """Le flux que le Desk ouvre ; rend la liste des messages, remplie au fil de l'eau.

    Il ne rend la main qu'une fois le serveur ABONNÉ aux deux canaux. Le serveur répond 200 PUIS s'abonne, et le bus ne rejoue rien :
    un message publié dans l'intervalle est perdu. Une attente fixe de 0,2 s suffisait sur une machine au repos, pas sur une machine
    chargée — le test échouait alors sans que rien ne soit cassé."""
    got: list[dict] = []
    channels = ["notification", f"tenant-{tenant}"]
    before = _listeners(h, channels)

    async def read(response):
        async for line in response.aiter_lines():
            if line.startswith("data: ") and isinstance(message := json.loads(line[6:]), dict):
                got.append(message)

    async with httpx.AsyncClient(timeout=30) as client:
        async with client.stream("GET", f"{url}/app/xpulse/stream", params={"channels": channels},
                                 headers={"Authorization": f"Bearer {token}", "X-Tenant-ID": tenant}) as response:
            assert response.status_code == 200, await response.aread()
            task = asyncio.create_task(read(response))
            if before is None:
                await asyncio.sleep(0.2)
            else:
                subscribed = lambda: all(now > was for now, was in zip(_listeners(h, channels), before))  # noqa: E731
                assert await until(subscribed, seconds=30), f"le serveur ne s'est pas abonné à {channels}"
            try:
                yield got
            finally:
                task.cancel()


async def until(check, seconds=30.0) -> bool:
    """Attend que ce soit vrai. La borne est large exprès : elle ne coûte rien quand tout va bien, et 5 s ne suffisaient pas toujours
    à une notification qui traverse le vrai xauth sur une machine chargée."""
    for _ in range(int(seconds / 0.05)):
        if check():
            return True
        await asyncio.sleep(0.05)
    return False


async def _bell(h, token: str) -> list[dict]:
    r = await h.client.get("/app/auth/notifications", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


@needs_xauth
async def test_with_the_real_xauth_the_addressee_gets_the_notification_and_the_live_signal(tmp_path, monkeypatch):
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, xauth=True, inline_plugins={**PLUGINS, **system_plugin()}, operator_doctypes=False, link_plugins=XPULSE) as h, served(h.app) as url:
        adm = await admin(h)
        tenant, boss = adm["tenant_id"], adm["access_token"]
        rita = await add_member(h, adm, *RITA_ACCOUNT, "shop:order:read")
        order = (await h.http("POST", "/doc/Order", token=boss, tenant=tenant, json={"data": {"title": "o1"}})).json()["name"]
        async with stream(h, url, rita["access_token"], tenant) as hers, stream(h, url, boss, tenant) as his:
            r = await h.http("POST", "/notify", token=boss, tenant=tenant,
                             json={"users": [RITA_ACCOUNT[0]], "message": "Tu peux relire ?", "doctype": "Order", "name": order})
            assert r.status_code == 200 and r.json() == {"sent": 1}, r.text
            assert await until(lambda: [m for m in hers if m.get("event_type") == "bell.changed"]), hers
            assert not [m for m in his if m.get("event_type") == "bell.changed"]  # le signal est au destinataire seul
        [note] = await _bell(h, rita["access_token"])
        assert (note["title"], note["message"], note["type"], note["link"]) == (f"Message de {XAUTH_ADMIN[0]}", "Tu peux relire ?", "MESSAGE", f"#/app/Order/{order}")
        assert await _bell(h, boss) == []
        # Rita lit la commande : elle répond. Sans document, elle n'a pas ce droit ; l'administrateur, si.
        r = await h.http("POST", "/notify", token=rita["access_token"], tenant=tenant, json={"users": [adm["user_id"]], "message": "Fait", "doctype": "Order", "name": order})
        assert r.status_code == 200, r.text
        assert [n["title"] for n in await _bell(h, boss)] == [f"Message de {RITA_ACCOUNT[0]}"]
        plain = {"users": [rita["user_id"]], "message": "Fermeture à 17 h"}
        assert (await h.http("POST", "/notify", token=rita["access_token"], tenant=tenant, json=plain)).status_code == 403
        assert (await h.http("POST", "/notify", token=boss, tenant=tenant, json=plain)).status_code == 200
        assert len(await _bell(h, rita["access_token"])) == 2


@needs_xauth
async def test_with_the_real_xauth_who_owns_an_organisation_writes_live_to_its_members(tmp_path, monkeypatch):
    """Le propriétaire d'une organisation (rôle `tenant_admin`, rien de la plateforme) reçoit `xpulse:tenant:*` et joint ses membres."""
    if "xpulse" not in (yaml.safe_load((XAUTH_DIR / "plugin.yaml").read_text(encoding="utf-8")).get("allowed_callers") or []):
        pytest.skip("xauth ne nomme pas encore `xpulse` dans allowed_callers")
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False, link_plugins=XPULSE) as h, served(h.app) as url:
        assert (await h.client.post("/app/auth/register", json={"email": "olga@example.com", "password": "Olga-Passw0rd!7"})).status_code == 201
        first = await login(h, "olga@example.com", "Olga-Passw0rd!7")
        made = await h.client.post("/app/auth/setup/create", json={"refresh_token": first["refresh_token"], "name": "Chez Olga", "slug": "chez-olga"})
        assert made.status_code == 200, made.text
        olga = await login(h, "olga@example.com", "Olga-Passw0rd!7")
        rita = await add_member(h, olga, *RITA_ACCOUNT)
        tenant, headers = olga["tenant_id"], {"Authorization": f"Bearer {olga['access_token']}", "X-Tenant-ID": olga["tenant_id"]}
        async with stream(h, url, rita["access_token"], tenant) as hers:
            r = await h.client.post("/app/xpulse/tenant/publish", json={"user_id": rita["user_id"], "text": "coucou"}, headers=headers)
            assert r.status_code == 200, r.text
            r = await h.client.post("/app/xpulse/tenant/broadcast", json={"text": "Bonjour à tous"}, headers=headers)
            assert r.status_code == 200, r.text
            assert await until(lambda: {"coucou", "Bonjour à tous"} <= {m.get("text") for m in hers}), hers
        assert (await h.client.post("/app/xpulse/publish", json={"user_id": rita["user_id"], "text": "x"}, headers=headers)).status_code == 403  # la plateforme


@needs_xauth
async def test_with_the_real_xauth_a_deactivated_member_stops_receiving(tmp_path, monkeypatch):
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, xauth=True, inline_plugins={**PLUGINS, **system_plugin()}, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant, boss = adm["tenant_id"], adm["access_token"]
        rita = await add_member(h, adm, *RITA_ACCOUNT, "shop:order:read")
        asked = {"tenant_id": tenant, "user_id": rita["user_id"], "enabled": False}
        done = await h.xcore.plugins.call("auth", "xauth.users.change.status", asked, caller="xcore-doctype")
        assert done.get("status") is False, done  # xauth rend le nouvel état du compte
        listed = (await h.xcore.plugins.call("auth", "xauth.users.list.tenant", {"tenant_id": tenant}, caller="xcore-doctype"))["users"]
        if not all("active" in u for u in listed):
            pytest.skip("xauth ne dit pas encore `active` dans xauth.users.list.tenant")
        rule = {"document_type": "Order", "event": "Création", "recipients": [{"email": RITA_ACCOUNT[0]}], "subject": "{{ doc.title }}"}
        assert (await h.http("POST", "/doc/Notification Rule", token=boss, tenant=tenant, json={"data": rule})).status_code == 201
        assert (await h.http("POST", "/doc/Order", token=boss, tenant=tenant, json={"data": {"title": "SECRET"}})).status_code == 201
        tried = (await h.http("POST", "/notification-rules/try", token=boss, tenant=tenant, json={"data": rule})).json()
        assert tried["recipients"] == [] and "désactivé" in tried["reason"], tried
        r = await h.http("POST", "/notify", token=boss, tenant=tenant, json={"users": [RITA_ACCOUNT[0]], "message": "coucou"})
        assert r.status_code == 422, r.text
        await h.xcore.plugins._loader.get("xcore-doctype")._instance.documents.notifications.settled()
        assert await _bell(h, rita["access_token"]) == []  # son ancien jeton vit encore : c'est par lui que le contenu sortait
