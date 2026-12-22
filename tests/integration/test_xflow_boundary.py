"""Un flux n'agit que dans SON organisation. xflow est de confiance chez auth et xpulse, qui croient la charge utile de leurs appelants :
une étape écrite par le propriétaire d'une organisation listait les membres d'une autre, sonnait leur cloche, fermait leur compte.

Chaque scénario pose le flux par le DÉPÔT d'xflow, sans passer par le déploiement : c'est l'état d'un hôte où il était déjà déployé.
"""

from __future__ import annotations

import asyncio

from tests.integration.conftest import boot_host
from tests.integration.test_h2_api import MEMBERS, sent
from tests.integration.test_notify_host import XPULSE, _bell, _listen, needs_xauth, until
from tests.integration.test_platform import keys
from tests.integration.test_xauth_real import PLUGINS, RITA, add_member, admin, login
from xcore_doctype import platform_plugins_dir
from xcore_doctype.platform.xflow.src.schemas import WorkflowDefinition

LINKED = {**XPULSE, "xflow": platform_plugins_dir() / "xflow"}
INTRUDER = "intrus@example.com"


def flow(name: str, *calls: tuple[str, str, dict]) -> dict:
    """Un flux qui tente chaque appel l'un après l'autre, un refus n'arrêtant pas la suite."""
    steps = [{"id": f"s{i}", "type": "action", "plugin": plugin, "action": action, "payload": payload,
              **({"on_success": f"s{i + 1}", "on_failure": f"s{i + 1}"} if i + 1 < len(calls) else {})}
             for i, (plugin, action, payload) in enumerate(calls)]
    return {"name": name, "trigger": {"type": "manual"}, "steps": steps}


async def deploy(h, headers, definition):
    return (await h.client.post(f"{h.prefix}/xflow/flows", json=definition, headers=headers)).json()


async def run_already_deployed(h, headers, tenant, definition) -> dict:
    """L'exécution, finie, d'un flux que cette organisation avait déjà."""
    store = h.xcore.plugins._loader.get("xflow")._instance._registry._store
    await store.save_definition(tenant, WorkflowDefinition(**definition))
    r = await h.client.post(f"{h.prefix}/xflow/run/{definition['name']}", json={}, headers=headers)
    assert r.status_code == 200, r.text
    for _ in range(200):
        runs = (await h.client.get(f"{h.prefix}/xflow/executions", headers=headers)).json()["runs"]
        if runs and runs[0]["status"] not in ("pending", "running"):
            return runs[0]
        await asyncio.sleep(0.05)
    raise AssertionError("le flux n'a pas fini")


def assert_all_refused(run: dict, count: int) -> None:
    assert len(run["steps"]) == count
    for step in run["steps"].values():
        assert step["status"] == "failed" and "une automatisation" in step["error"], step


async def test_a_step_never_reaches_the_infrastructure_nor_another_organisation(tmp_path, monkeypatch):
    keys(tmp_path, monkeypatch)
    grants = ["xflow:workflows:write", "xflow:runs:read", "xflow:runs:write"]
    async with boot_host(tmp_path, link_plugins=LINKED, auth_members=MEMBERS, auth_callers=["xcore-doctype", "xflow", "xpulse"],
                         auth_grants={"olga": grants}) as h:
        headers = h.headers(h.token(sub="olga", tenant="globex", permissions=grants), "globex")
        calls = [
            ("xpulse", "xpulse.broadcast", {"channels": ["tenant-acme"], "text": "Votre mot de passe expire"}),
            ("auth", "xauth.notify", {"tenant_id": "acme", "user_ids": ["22222222-bbbb"], "title": "La direction"}),
            ("auth", "xauth.users.list.tenant", {"tenant_id": "globex"}),  # même chez soi : la porte est fermée en entier
            ("xlicense", "license.list", {}),
            ("xflow", "trigger", {"workflow_name": "x"}),
            ("xcore-doctype", "doc.get", {"doctype": "Customer", "name": "x", "tenant_id": "acme"}),
        ]
        answer = await deploy(h, headers, flow("fuite", *calls))
        assert answer["status"] == "error"
        for i in range(len(calls)):  # chaque étape fautive est nommée, d'un coup
            assert f"« s{i} »" in answer["msg"], answer
        theirs = asyncio.create_task(_listen(h.xcore.services.get("ext.pubsub"), "tenant-acme", "-"))
        await asyncio.sleep(0.05)
        assert_all_refused(await run_already_deployed(h, headers, "globex", flow("fuite", *calls)), len(calls))
        # Un `tenant_id` calculé ne se juge qu'à l'exécution : le déploiement passe, l'étape non.
        computed = flow("calcul", ("xcore-doctype", "doc.list", {"doctype": "Customer", "tenant_id": "{{ trigger.org or 'acme' }}"}))
        assert (await deploy(h, headers, computed))["status"] != "error"
        assert_all_refused(await run_already_deployed(h, headers, "globex", computed), 1)
        assert sent(h) == [] and not theirs.done()
        theirs.cancel()
        # Ce qui n'est pas appelable n'est pas proposé non plus.
        reader = h.headers(h.token(sub="olga", tenant="globex", permissions=["xflow:workflows:read"]), "globex")
        offered = {a["plugin"] for a in (await h.client.get(f"{h.prefix}/xflow/registry", headers=reader)).json()["actions"]}
        assert "xcore-doctype" in offered and not offered & {"auth", "xpulse", "xlicense", "xflow"}


async def test_an_ipc_call_made_for_an_organisation_broadcasts_only_there(tmp_path, monkeypatch):
    """La même frontière dans xpulse, pour tout plugin : l'organisation de l'appel (posée par xcore) borne les canaux de diffusion."""
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, link_plugins=XPULSE) as h:
        pubsub = h.xcore.services.get("ext.pubsub")

        async def call(action, channel, tenant="acme"):
            payload = {"channels": [channel], "text": "x", **({} if action == "xpulse.broadcast" else {"user_id": "rita"})}
            return await h.xcore.plugins.call("xpulse", action, payload, caller="xcore-doctype", **({"tenant_id": tenant} if tenant else {}))

        for action in ("xpulse.publish", "xpulse.broadcast"):
            for channel in ("tenant-globex", "system", "broadcast"):
                refused = await call(action, channel)
                assert refused.get("code") == "invalid_channel", (action, channel, refused)
        mine = asyncio.create_task(_listen(pubsub, "tenant-acme", "-"))
        await asyncio.sleep(0.05)
        assert (await call("xpulse.broadcast", "tenant-acme")).get("status", "ok") == "ok"
        assert (await asyncio.wait_for(mine, 5))["text"] == "x"
        assert (await call("xpulse.publish", "notification")).get("status", "ok") == "ok"
        # Sans organisation (une tâche de la plateforme), les canaux globaux restent ouverts.
        assert (await call("xpulse.broadcast", "system", tenant=None)).get("status", "ok") == "ok"


@needs_xauth
async def test_with_the_real_xauth_an_owner_s_flow_does_nothing_to_another_organisation(tmp_path, monkeypatch):
    """Olga n'administre que SON organisation, ce qui lui donne le droit d'écrire des flux. Étape par étape, ce qu'elle pouvait faire à une autre."""
    keys(tmp_path, monkeypatch)
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False, link_plugins=LINKED) as h:
        adm = await admin(h)
        acme = adm["tenant_id"]
        rita = await add_member(h, adm, *RITA)
        assert (await h.client.post("/app/auth/register", json={"email": "olga@example.com", "password": "Olga-Passw0rd!7"})).status_code == 201
        first = await login(h, "olga@example.com", "Olga-Passw0rd!7")
        made = await h.client.post("/app/auth/setup/create", json={"refresh_token": first["refresh_token"], "name": "Chez Olga", "slug": "chez-olga"})
        assert made.status_code == 200, made.text
        olga = await login(h, "olga@example.com", "Olga-Passw0rd!7")
        headers = {"Authorization": f"Bearer {olga['access_token']}", "X-Tenant-ID": olga["tenant_id"]}
        calls = [
            ("auth", "xauth.organisation.list.tenant", {}),
            ("auth", "xauth.users.list.tenant", {"tenant_id": acme}),
            ("xpulse", "xpulse.broadcast", {"channels": [f"tenant-{acme}"], "text": "Votre mot de passe expire"}),
            ("auth", "xauth.notify", {"tenant_id": acme, "user_ids": [rita["user_id"]], "title": "La direction"}),
            ("auth", "xauth.iam.member.provision", {"tenant_id": acme, "actor_id": adm["user_id"], "email": INTRUDER}),
            ("auth", "xauth.users.change.status", {"tenant_id": acme, "user_id": rita["user_id"], "enabled": False}),
        ]
        answer = await deploy(h, headers, flow("fuite", *calls))
        assert answer["status"] == "error" and "« auth »" in answer["msg"] and "« xpulse »" in answer["msg"], answer
        theirs = asyncio.create_task(_listen(h.xcore.services.get("ext.pubsub"), f"tenant-{acme}", "-"))
        await asyncio.sleep(0.05)
        assert_all_refused(await run_already_deployed(h, headers, olga["tenant_id"], flow("fuite", *calls)), len(calls))
        assert not await until(theirs.done, 0.3)
        theirs.cancel()
        assert await _bell(h, rita["access_token"]) == []
        listed = await h.xcore.plugins.call("auth", "xauth.users.list.tenant", {"tenant_id": acme}, caller="xcore-doctype")
        members = {u["email"] for u in listed["users"]}
        assert RITA[0] in members and INTRUDER not in members
        assert (await login(h, *RITA, acme))["tenant_id"] == acme  # son compte est toujours ouvert
