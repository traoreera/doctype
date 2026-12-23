"""Le VRAI xauth (`app/auth`) comme système d'authentification : connexion, jetons, grants déclarés par les plugins, membres, annuaire.

Aucun jeton fabriqué à la main : tout vient de `POST /app/auth/login`. C'est ce que fait le Desk, et la seule authentification du produit.
`app/auth` vit sur le poste de développement (hors dépôt) : sans lui, ces tests sautent.
"""

from __future__ import annotations

import asyncio
import base64
import json

import pytest
import yaml

from tests.integration.conftest import XAUTH_ADMIN, boot_host
from tests.support import XAUTH_DIR
from xcore_doctype import system_plugin_dir

pytestmark = pytest.mark.skipif(not XAUTH_DIR.is_dir(), reason="le vrai xauth (app/auth, ou le sous-module vendor/auth) est absent de ce poste")

MAIN = '''
from pathlib import Path
from xcore.sdk import TrustedBase, error

BASE = Path(__file__).resolve().parent.parent


class Plugin(TrustedBase):
    async def on_load(self):
        self.get_service("doctype_registry").load_dir(self.ctx.name, BASE / "doctypes")
        grants = self.get_service("doctype_grants").for_plugin(self.ctx.name)
        await self.ctx.events.emit("rbac.declare", {"plugin": self.ctx.name, "grants": grants}, source=self.ctx.name)

    async def on_unload(self):
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)

    async def handle(self, action, payload):
        return error("no actions", "unknown_action")
'''
ORDER = {"schema_version": 1, "name": "Order", "label": "Commande", "module": "shop", "fields": [{"fieldname": "title", "fieldtype": "Text"}]}
MANIFEST = yaml.safe_dump({
    "name": "shop", "version": "0.1.0", "framework_version": ">=2.11.0,<3.0.0", "execution_mode": "trusted", "entry_point": "src/main.py",
    "requires": ["xcore-doctype", "auth"],  # xauth écoute `rbac.declare` : il doit être chargé AVANT, sinon les grants se perdent
})
PLUGINS = {"shop": (MAIN, {"doctypes/order.yaml": yaml.safe_dump(ORDER), "plugin.yaml": MANIFEST})}
RITA = ("rita@example.com", "Rita-Passw0rd!7")
BOB = "bob@example.com"  # jamais inscrit : il ne sert qu'à adresser une invitation


def claims(token: str) -> dict:
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


async def login(h, email, password, tenant_id=None) -> dict:
    body = {"email": email, "password": password, **({"tenant_id": tenant_id} if tenant_id else {})}
    r = await h.client.post("/app/auth/login", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def admin(h) -> dict:
    return await login(h, *XAUTH_ADMIN)


async def add_member(h, adm, email, password, *permissions) -> dict:
    """Inscrit `email`, l'invite dans l'organisation de l'administrateur, accepte l'invitation, lui accorde `permissions`, et le connecte à cette organisation."""
    tenant = adm["tenant_id"]
    auth = {"Authorization": f"Bearer {adm['access_token']}"}
    reg = await h.client.post("/app/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201, reg.text
    first = await login(h, email, password)
    inv = await h.client.post("/app/auth/invites/", json={"tenant_id": tenant, "email": email}, headers=auth)
    assert inv.status_code == 201, inv.text
    acc = await h.client.post("/app/auth/invites/accept", json={"token": inv.json()["token"], "user_id": first["user_id"]}, headers={"Authorization": f"Bearer {first['access_token']}"})
    assert acc.status_code in (200, 201), acc.text
    for perm in permissions:
        g = await h.client.post(f"/app/auth/rbac/tenants/{tenant}/members/{first['user_id']}/permissions", json={"permission_name": perm}, headers=auth)
        assert g.status_code == 200, g.text
    return await login(h, email, password, tenant)


async def test_the_administrator_created_at_startup_logs_in_and_the_engine_accepts_the_token(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        c = claims(adm["access_token"])
        assert c["email"] == XAUTH_ADMIN[0] and c["tenant_id"] == adm["tenant_id"] and c["sub"] == adm["user_id"]
        token, tenant = adm["access_token"], adm["tenant_id"]
        # L'administrateur a reçu les grants que le plugin `shop` a déclarés (rbac.declare → xauth → rôle admin).
        types = (await h.http("GET", "/meta", token=token, tenant=tenant)).json()
        assert [d["name"] for d in types] == ["Order"]
        made = await h.http("POST", "/doc/Order", token=token, tenant=tenant, json={"data": {"title": "o1"}})
        assert made.status_code == 201 and made.json()["owner"] == adm["user_id"]  # le propriétaire est l'identifiant xauth (un UUID)
        # Son jeton ne vaut que pour SON organisation.
        assert (await h.http("GET", "/meta", token=token, tenant="une-autre-organisation")).status_code == 403
        # Un mauvais mot de passe, un jeton absent ou trafiqué : refusés.
        assert (await h.client.post("/app/auth/login", json={"email": XAUTH_ADMIN[0], "password": "Mauvais-Passw0rd!"})).status_code == 401
        h.client.cookies.clear()  # le login précédent a posé un cookie : token=None seul ne signifie pas « anonyme ».
        assert (await h.http("GET", "/meta", token=None, tenant=tenant)).status_code in (401, 403)
        assert (await h.http("GET", "/meta", token=token[:-3] + "AAA", tenant=tenant)).status_code in (401, 403)


async def test_a_member_has_no_access_until_the_administrator_grants_it(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant = adm["tenant_id"]
        rita = await add_member(h, adm, *RITA)
        assert (await h.http("GET", "/meta", token=rita["access_token"], tenant=tenant)).json() == []  # membre, mais aucun grant de `shop`
        assert (await h.http("POST", "/doc/Order", token=rita["access_token"], tenant=tenant, json={"data": {"title": "x"}})).status_code == 403
        # L'administrateur lui accorde la lecture ; son prochain jeton la porte.
        auth = {"Authorization": f"Bearer {adm['access_token']}"}
        grant = await h.client.post(f"/app/auth/rbac/tenants/{tenant}/members/{rita['user_id']}/permissions", json={"permission_name": "shop:order:read"}, headers=auth)
        assert grant.status_code == 200, grant.text
        fresh = await login(h, *RITA, tenant)
        assert [d["name"] for d in (await h.http("GET", "/meta", token=fresh["access_token"], tenant=tenant)).json()] == ["Order"]
        assert (await h.http("POST", "/doc/Order", token=fresh["access_token"], tenant=tenant, json={"data": {"title": "x"}})).status_code == 403  # lire n'est pas écrire


async def test_creating_an_organisation_gives_tenant_admin_never_the_platform_admin_role(tmp_path):
    """Qui s'inscrit puis crée son organisation administre CELLE-CI, et rien de la plateforme.

    `POST /setup/create` passait `admin_role_name` comme rôle du créateur : tout compte qui créait une organisation
    recevait le rôle `admin`, que la seed garnit de TOUTES les permissions — `admin:*` comprise.
    """
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)  # la plateforme a son administrateur, posé par la seed : il ne vient pas d'ici
        reg = await h.client.post("/app/auth/register", json={"email": RITA[0], "password": RITA[1]})
        assert reg.status_code == 201, reg.text
        first = await login(h, *RITA)
        made = await h.client.post("/app/auth/setup/create", json={"refresh_token": first["refresh_token"], "name": "Chez Rita", "slug": "chez-rita"})
        assert made.status_code == 200, made.text
        hers = {"Authorization": f"Bearer {made.json()['access_token']}"}

        # Son organisation : elle l'administre (le rôle `tenant_admin` et ses grants délégables).
        held = await h.client.get("/app/auth/rbac/me/permissions", headers=hers)
        assert held.status_code == 200, held.text
        assert "admin:*" not in held.json(), held.json()
        assert {"invites:write", "tenants:read", "rbac:read"} <= set(held.json()), held.json()
        # `/rbac/me/roles` rend des IDENTIFIANTS de rôle : on les résout par le catalogue de la plateforme.
        catalogue = await h.client.get("/app/auth/rbac/roles", headers={"Authorization": f"Bearer {adm['access_token']}"})
        assert catalogue.status_code == 200, catalogue.text
        by_name = {r["name"]: r["id"] for r in catalogue.json()}
        mine = await h.client.get("/app/auth/rbac/me/roles", headers=hers)
        assert mine.status_code == 200, mine.text
        assert by_name["tenant_admin"] in mine.json() and by_name["admin"] not in mine.json(), mine.json()

        # Et rien de la plateforme : ni la liste des comptes, ni le compte de l'administrateur, ni le courrier.
        assert (await h.client.get("/app/auth/admin/users", headers=hers)).status_code == 403
        assert (await h.client.get(f"/app/auth/admin/users/{adm['user_id']}", headers=hers)).status_code == 404  # hors de son organisation
        assert (await h.client.get("/app/auth/mail/status", headers=hers)).status_code == 403
        assert (await h.client.delete(f"/app/auth/admin/users/{adm['user_id']}", headers=hers)).status_code == 403


async def test_administering_an_organisation_goes_through_the_tenant_admin_role_not_ownership(tmp_path):
    """Inviter, gérer les membres, accorder rôles et permissions : le rôle `tenant_admin`, pas le drapeau `is_owner`.

    Avant, tout cela était réservé au PROPRIÉTAIRE, posé à la création et jamais transférable : les grants du rôle
    `tenant_admin` n'ouvraient aucune porte et l'administration d'une organisation ne se déléguait pas.
    """
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant = adm["tenant_id"]
        auth = {"Authorization": f"Bearer {adm['access_token']}"}
        rita = await add_member(h, adm, *RITA, "invites:write", "invites:read")
        hers = {"Authorization": f"Bearer {rita['access_token']}"}

        # Le grant seul ne suffit pas : administrer une organisation est un rôle DANS cette organisation.
        refused = await h.client.post("/app/auth/invites/", json={"tenant_id": tenant, "email": BOB}, headers=hers)
        assert refused.status_code == 403, refused.text

        # L'administrateur délègue en donnant le rôle. Rien d'autre ne change : la portée se juge en base, pas dans le jeton.
        roles = await h.client.get("/app/auth/rbac/roles", headers=auth)
        assert roles.status_code == 200, roles.text
        role_id = next(r["id"] for r in roles.json() if r["name"] == "tenant_admin")
        given = await h.client.post(f"/app/auth/rbac/tenants/{tenant}/members/{rita['user_id']}/roles", json={"role_id": role_id}, headers=auth)
        assert given.status_code in (200, 201), given.text

        # Elle invite, sans être propriétaire.
        sent = await h.client.post("/app/auth/invites/", json={"tenant_id": tenant, "email": BOB}, headers=hers)
        assert sent.status_code == 201, sent.text
        # Et elle voit les membres et les invitations de SON organisation.
        assert (await h.client.get(f"/app/auth/rbac/tenants/{tenant}/members", headers=hers)).status_code == 200
        assert (await h.client.get(f"/app/auth/invites/{tenant}", headers=hers)).status_code == 200

        # Ce que la délégation ne donne pas : une permission non délégable, et rien hors de son organisation.
        esc = await h.client.post(f"/app/auth/rbac/tenants/{tenant}/members/{rita['user_id']}/permissions", json={"permission_name": "admin:*"}, headers=hers)
        assert esc.status_code == 400, esc.text
        elsewhere = await h.client.post("/app/auth/invites/", json={"tenant_id": "une-autre-organisation", "email": BOB}, headers=hers)
        assert elsewhere.status_code == 403, elsewhere.text
        # L'organisation elle-même reste au propriétaire : renommer n'est pas de l'administration d'utilisateurs.
        assert (await h.client.patch(f"/app/auth/tenants/{tenant}", json={"name": "Chez Rita"}, headers=hers)).status_code == 403


async def test_the_directory_is_xauth_members_by_email_and_assignment_is_checked_against_it(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant, token = adm["tenant_id"], adm["access_token"]
        rita = await add_member(h, adm, *RITA, "shop:order:read")
        order = (await h.http("POST", "/doc/Order", token=token, tenant=tenant, json={"data": {"title": "o"}})).json()["name"]

        people = (await h.http("GET", "/people/Order", token=token, tenant=tenant)).json()
        assert people["directory"] is True  # l'annuaire d'xauth répond (allowed_callers de app/auth nomme xcore-doctype)
        assert {(p["id"], p["email"]) for p in people["items"]} == {(adm["user_id"], XAUTH_ADMIN[0]), (rita["user_id"], RITA[0])}
        assert [p["email"] for p in (await h.http("GET", "/people/Order?q=rit", token=token, tenant=tenant)).json()["items"]] == [RITA[0]]

        # On assigne par e-mail : c'est l'UUID qui est stocké. Un inconnu est refusé.
        ok = await h.http("POST", f"/assignments/Order/{order}", token=token, tenant=tenant, json={"assignee": RITA[0].upper(), "description": "À relire"})
        assert ok.status_code == 201 and ok.json()["assignee"] == rita["user_id"]
        assert (await h.http("POST", f"/assignments/Order/{order}", token=token, tenant=tenant, json={"assignee": "personne@ailleurs.com"})).status_code == 422

        # Rita (qui lit Order) voit sa tâche, avec le NOM de celui qui la lui a confiée.
        mine = (await h.http("GET", "/my-assignments", token=rita["access_token"], tenant=tenant)).json()["items"]
        assert [(i["assignee"], i["assigned_by"]) for i in mine] == [(rita["user_id"], adm["user_id"])]
        names = (await h.http("GET", "/users", token=rita["access_token"], tenant=tenant, params=[("ids", adm["user_id"]), ("ids", "inconnu")])).json()
        assert names["items"] == {adm["user_id"]: {"id": adm["user_id"], "email": XAUTH_ADMIN[0], "name": XAUTH_ADMIN[0]}}


def with_system() -> dict:
    """Le plugin `system` tel qu'il est livré, manifeste compris."""
    folder = system_plugin_dir()
    files = {f"{d}/{p.name}": p.read_text(encoding="utf-8") for d in ("doctypes", "workspaces", "translations") for p in sorted((folder / d).glob("*.yaml"))}
    files["plugin.yaml"] = (folder / "plugin.yaml").read_text(encoding="utf-8")
    return {**PLUGINS, "system": ((folder / "src" / "main.py").read_text(encoding="utf-8"), files)}


async def test_alone_in_ones_organisation_a_new_rule_rings_for_ones_own_creation(tmp_path):
    """On pose sa première règle, on crée un document pour voir : la cloche doit sonner. Trois champs suffisent."""
    async with boot_host(tmp_path, xauth=True, inline_plugins=with_system(), operator_doctypes=False) as h:
        me = await admin(h)
        tenant, token = me["tenant_id"], me["access_token"]

        async def bell(count: int) -> list[dict]:
            for _ in range(150):  # l'évaluation part après le commit, en tâche de fond
                notes = (await h.client.get("/app/auth/notifications", headers={"Authorization": f"Bearer {token}"})).json()
                if len(notes) >= count:
                    break
                await asyncio.sleep(0.02)
            return notes

        rule = {"document_type": "Order", "event": "Création", "recipients": [{"email": XAUTH_ADMIN[0]}]}
        tried = await h.http("POST", "/notification-rules/try", token=token, tenant=tenant, json={"data": rule})
        assert tried.status_code == 200 and "Aucun document" in tried.json()["reason"], tried.text
        made = await h.http("POST", "/doc/Notification Rule", token=token, tenant=tenant, json={"data": rule})
        assert made.status_code == 201, made.text
        assert made.json()["data"]["rule_name"] == "Commande — Création"

        order = (await h.http("POST", "/doc/Order", token=token, tenant=tenant, json={"data": {"title": "o"}})).json()["name"]
        [note] = await bell(1)
        assert note["title"] == f"Commande {order} créé par {XAUTH_ADMIN[0]}" and note["link"] == f"#/app/Order/{order}"

        sent = (await h.http("POST", "/notification-rules/try", token=token, tenant=tenant, json={"data": rule, "send": True})).json()
        assert sent["sent"] is True and [p["email"] for p in sent["recipients"]] == [XAUTH_ADMIN[0]] and len(await bell(2)) == 2


async def test_an_assignment_and_a_mention_ring_the_bell_of_the_member_concerned(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant, token = adm["tenant_id"], adm["access_token"]
        rita = await add_member(h, adm, *RITA, "shop:order:read")
        order = (await h.http("POST", "/doc/Order", token=token, tenant=tenant, json={"data": {"title": "o"}})).json()["name"]
        bell = lambda who: h.client.get("/app/auth/notifications", headers={"Authorization": f"Bearer {who['access_token']}"})  # noqa: E731
        assert (await bell(rita)).json() == []

        assert (await h.http("POST", f"/assignments/Order/{order}", token=token, tenant=tenant, json={"assignee": RITA[0], "description": "À relire"})).status_code == 201
        [note] = (await bell(rita)).json()
        assert (note["type"], note["is_read"], note["message"]) == ("ASSIGNMENT", False, "À relire")
        assert note["title"] == f"{XAUTH_ADMIN[0]} vous a assigné Commande {order}" and note["link"] == f"#/app/Order/{order}"
        assert [n["type"] for n in (await bell(adm)).json()] == []  # celui qui assigne n'est pas prévenu

        # Une mention par e-mail : Rita (qui lit la commande) commente et cite l'administrateur.
        c = await h.http("POST", f"/comments/Order/{order}", token=rita["access_token"], tenant=tenant, json={"content": f"à voir avec @{XAUTH_ADMIN[0]}"})
        assert c.status_code == 201
        [mention] = (await bell(adm)).json()
        assert mention["type"] == "MENTION" and mention["title"].startswith(f"{RITA[0]} vous a mentionné dans Commande")

        # La route REST n'écrit pas dans la cloche de n'importe qui : viser un AUTRE compte est une opération
        # d'administration de l'organisation. (Provisoire : les notifications doivent sortir d'xauth.)
        hers = {"Authorization": f"Bearer {rita['access_token']}"}
        usurped = await h.client.post("/app/auth/notifications", json={"title": "Compte suspendu", "user_id": adm["user_id"]}, headers=hers)
        assert usurped.status_code == 403, usurped.text
        assert [n["title"] for n in (await bell(adm)).json()] == [mention["title"]]  # rien de nouveau chez l'administrateur
        assert (await h.client.post("/app/auth/notifications", json={"title": "Pense-bête"}, headers=hers)).status_code == 201  # pour soi, oui
        pushed = await h.client.post("/app/auth/notifications", json={"title": "Maintenance", "user_id": rita["user_id"]}, headers={"Authorization": f"Bearer {token}"})
        assert pushed.status_code == 201, pushed.text  # l'administrateur, lui, prévient ses membres

        # `xauth.notify` : un identifiant qui n'est pas membre de l'organisation est ignoré en silence, un lien douteux ou un titre vide est refusé.
        ask = lambda **kw: h.action("xauth.notify", {"tenant_id": tenant, "title": "T", **kw}, token=token, tenant=tenant, plugin="auth")  # noqa: E731
        assert (await ask(user_ids=[rita["user_id"], "00000000-0000-0000-0000-000000000000"], link="https://exemple.fr/x")).get("sent") == 1
        for bad in ({"user_ids": [rita["user_id"]], "link": "javascript:alert(1)"}, {"user_ids": []}, {"user_ids": [rita["user_id"]], "title": " "}):
            assert (await ask(**bad)).get("status") == "error", bad
        links = [n["link"] for n in (await bell(rita)).json()]
        assert "https://exemple.fr/x" in links and not any(l and l.startswith("javascript") for l in links)


async def test_invitations_go_out_through_the_mail_extension_which_simulates_without_smtp(tmp_path, caplog):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        mail = h.xcore.services.get("ext.email")
        assert mail is not None
        status = mail.status()
        if not status.get("simulated"):
            pytest.skip("l'extension xmailler de ce poste tente SMTP au lieu du fallback LogMailer simulé")
        assert status["configured"] is False  # aucun SMTP : envoi simulé, pas d'échec
        before = sum("e-mail NON ENVOYÉ" in record.getMessage() for record in caplog.records)
        await add_member(h, adm, *RITA)
        after = sum("e-mail NON ENVOYÉ" in record.getMessage() for record in caplog.records)
        assert after > before  # l'invitation (et la bienvenue) ont bien passé par le LogMailer


async def test_refresh_renews_and_logout_revokes(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        tenant = adm["tenant_id"]
        renewed = await h.client.post("/app/auth/refresh", json={"refresh_token": adm["refresh_token"]})
        assert renewed.status_code == 200, renewed.text
        new = renewed.json()
        assert new["access_token"] != adm["access_token"] and new["refresh_token"] != adm["refresh_token"]  # le jeton de renouvellement tourne
        assert (await h.client.post("/app/auth/refresh", json={"refresh_token": adm["refresh_token"]})).status_code == 401  # et ne sert qu'une fois
        assert (await h.http("GET", "/meta", token=new["access_token"], tenant=tenant)).status_code == 200
        out = await h.client.post("/app/auth/logout", json={"refresh_token": new["refresh_token"]}, headers={"Authorization": f"Bearer {new['access_token']}"})
        assert out.status_code == 204, out.text
        assert (await h.client.post("/app/auth/refresh", json={"refresh_token": new["refresh_token"]})).status_code == 401


async def test_the_desk_logs_in_against_xauth_by_default(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        cfg = await h.client.get("/app/xcore-doctype/desk/config.json")
        assert cfg.status_code == 200 and cfg.json()["login_url"] == "/app/auth/login"


async def test_the_mail_status_and_test_send_are_for_the_platform_administrator_only_and_never_leak_a_secret(tmp_path, caplog):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        auth = {"Authorization": f"Bearer {adm['access_token']}"}
        status = await h.client.get("/app/auth/mail/status", headers=auth)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["smtp_host"] == ""
        assert "smtp_password" not in body and "smtp_user" not in body.get("secrets", {})
        if body.get("simulated"):
            assert body["configured"] is False and body["simulated"] is True
        else:
            assert body["status"] == "ready" and body["degraded"] is True
            assert "smtp_user" not in body
            if body["smtp_host"]:
                pytest.skip("un serveur SMTP configuré ne doit pas recevoir un e-mail de test réel")
        before = body["sent"]
        failed_before = body.get("failed", 0)
        sent = await h.client.post("/app/auth/mail/test", json={"to": "xcore-test@example.com"}, headers=auth)
        assert sent.status_code == 200, sent.text
        if body.get("simulated"):
            assert sent.json() == {"sent": True, "simulated": True}
            assert any("e-mail NON ENVOYÉ" in record.getMessage() for record in caplog.records)
        else:
            assert sent.json() == {"sent": False, "simulated": False}
            after = (await h.client.get("/app/auth/mail/status", headers=auth)).json()
            assert after["sent"] == before and after["failed"] == failed_before + 1
        assert (await h.client.post("/app/auth/mail/test", json={"to": "pas une adresse"}, headers=auth)).status_code == 422

        rita = await add_member(h, adm, *RITA)
        weak = {"Authorization": f"Bearer {rita['access_token']}"}
        assert (await h.client.get("/app/auth/mail/status", headers=weak)).status_code == 403
        assert (await h.client.post("/app/auth/mail/test", json={"to": "moi@example.com"}, headers=weak)).status_code == 403
        assert (await h.client.get("/app/auth/mail/status")).status_code in (401, 403)  # anonyme : refusé


async def _login_raw(h, identifier_key, identifier, password):
    return await h.client.post("/app/auth/login", json={identifier_key: identifier, "password": password})


async def test_the_administrator_logs_in_with_a_username_derived_from_the_address_whatever_the_case(tmp_path):
    # NB : xauth limite la connexion à 5 appels par minute (dans son code, aussi en test) : quatre connexions ici, pas une de plus.
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        email, password = XAUTH_ADMIN
        by_mail = await login(h, email, password)
        explicit = await _login_raw(h, "username", "ADMIN", password)  # `admin@example.com` -> `admin` ; la casse ne compte pas
        legacy = await _login_raw(h, "email", "  Admin  ", password)  # l'ancienne forme (ce qu'on a tapé dans le champ e-mail), espaces compris
        assert explicit.status_code == legacy.status_code == 200, (explicit.text, legacy.text)
        assert explicit.json()["user_id"] == legacy.json()["user_id"] == by_mail["user_id"]
        assert (await login(h, email.upper(), password))["user_id"] == by_mail["user_id"]  # l'adresse aussi, sans tenir compte de la casse
        me = await h.client.get("/app/auth/me", headers={"Authorization": f"Bearer {by_mail['access_token']}"})
        assert me.json()["username"] == "admin"


async def test_a_wrong_password_or_an_unknown_name_is_refused_the_same_way(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        wrong = await _login_raw(h, "username", "admin", "Mauvais-Passw0rd!")
        unknown = await _login_raw(h, "username", "personne", XAUTH_ADMIN[1])
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()  # rien ne dit si le nom existe
        empty = await h.client.post("/app/auth/login", json={"password": XAUTH_ADMIN[1]})
        assert empty.status_code == 422  # ni adresse ni nom


async def test_registering_with_a_username_then_logging_in_with_it(tmp_path):
    # NB : l'inscription est limitée à 3 appels par minute : les règles du nom, une à une, sont dans tests/unit/test_username.py.
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        reg = await h.client.post("/app/auth/register", json={"email": RITA[0], "password": RITA[1], "username": "  Rita.M "})
        assert reg.status_code == 201, reg.text
        assert reg.json()["username"] == "rita.m"  # rangé en minuscules, sans espaces
        ok = await _login_raw(h, "username", "RITA.M", RITA[1])
        assert ok.status_code == 200, ok.text
        taken = await h.client.post("/app/auth/register", json={"email": "autre@example.com", "password": RITA[1], "username": "RITA.M"})
        assert taken.status_code == 400 and "déjà pris" in taken.text  # pris, quelle que soit la casse
        invalid = await h.client.post("/app/auth/register", json={"email": "autre@example.com", "password": RITA[1], "username": "a@b.c"})
        assert invalid.status_code == 400 and "3 à 32 caractères" in invalid.text  # ni adresse ni caractère interdit


async def test_changing_the_username_needs_the_password_and_keeps_names_unique(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        auth = {"Authorization": f"Bearer {adm['access_token']}"}
        await h.client.post("/app/auth/register", json={"email": RITA[0], "password": RITA[1], "username": "rita"})

        async def change(name, password=XAUTH_ADMIN[1]):
            return await h.client.patch("/app/auth/account/username", json={"username": name, "password": password}, headers=auth)

        assert (await change("chef", "Mauvais-Passw0rd!")).status_code == 400  # mot de passe faux
        assert (await change("rita")).status_code == 409  # pris par un autre compte
        assert (await change("x")).status_code == 422  # invalide
        done = await change("Chef")
        assert done.status_code == 200 and done.json() == {"username": "chef"}
        assert (await _login_raw(h, "username", "chef", XAUTH_ADMIN[1])).status_code == 200
        assert (await _login_raw(h, "username", "admin", XAUTH_ADMIN[1])).status_code == 401  # l'ancien nom ne marche plus
        assert (await change("chef")).status_code == 200  # reprendre son propre nom n'est pas un conflit
        assert (await h.client.get("/app/auth/admin/users", headers=auth)).json()[0]["username"] in ("chef", "rita")
