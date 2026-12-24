"""Clés d'API de bout en bout : `/api-keys` (session) crée le secret, puis `Bearer xdtk_…` sert l'API HTTP.

Les droits de la clé sont ceux du propriétaire, redemandés à `xauth.user.permissions` (ici dev-auth, `auth_grants`).
"""

from __future__ import annotations

from tests.integration.conftest import CUSTOMER_MANAGER, boot_host


async def _create_key(h, token: str, label: str = "Intégration") -> str:
    r = await h.http("POST", "/api-keys", token=token, json={"label": label})
    assert r.status_code == 201, r.text
    return r.json()["key"]


async def test_a_key_authenticates_http_calls_with_the_owner_grants(tmp_path):
    async with boot_host(tmp_path, auth_grants={"alice": list(CUSTOMER_MANAGER)}) as h:
        session = h.token(sub="alice")  # le jeton de session gère les clés
        key = await _create_key(h, session)
        assert key.startswith("xdtk_")

        # La liste ne montre que le préfixe, jamais le secret.
        r = await h.http("GET", "/api-keys", token=session)
        assert r.status_code == 200 and r.json()["items"][0]["prefix"] == key[:16]
        assert key not in r.text

        # Le secret sert l'API documentaire comme le jeton de alice.
        r = await h.http("POST", "/doc/Customer", token=key, json={"data": {"customer_name": "Bob"}})
        assert r.status_code == 201, r.text
        name = r.json()["name"]
        r = await h.http("GET", f"/doc/Customer/{name}", token=key)
        assert r.status_code == 200 and r.json()["data"]["customer_name"] == "Bob"

        # … et la clé vaut les droits REDemandés à xauth, pas ceux du jetton de session : bob n'est pas dans
        # `auth_grants` (xauth ne le reconnaît plus), donc SA clé n'a aucun droit même si son jeton de session en porte.
        bob_key = await _create_key(h, h.token(sub="bob"), "de bob")
        r = await h.http("GET", "/list/Customer", token=bob_key)
        assert r.status_code == 403, r.text


async def test_a_revoked_or_unknown_key_is_refused(tmp_path):
    async with boot_host(tmp_path, auth_grants={"alice": list(CUSTOMER_MANAGER)}) as h:
        session = h.token(sub="alice")
        key = await _create_key(h, session)
        kid = (await h.http("GET", "/api-keys", token=session)).json()["items"][0]["id"]
        # Elle a servi (et la liste le dit) : rien de ce que le moteur en a retenu ne doit la faire survivre à sa révocation.
        assert (await h.http("GET", "/list/Customer", token=key)).status_code == 200
        assert (await h.http("GET", "/api-keys", token=session)).json()["items"][0]["last_used"] is not None

        r = await h.http("DELETE", f"/api-keys/{kid}", token=session)
        assert r.status_code == 200 and r.json()["revoked"] is True
        r = await h.http("GET", "/list/Customer", token=key)
        assert r.status_code == 401
        r = await h.http("GET", "/list/Customer", token="xdtk_" + "0" * 43)
        assert r.status_code == 401


async def test_a_key_of_another_user_is_invisible(tmp_path):
    async with boot_host(tmp_path, auth_grants={"alice": list(CUSTOMER_MANAGER), "bob": list(CUSTOMER_MANAGER)}) as h:
        key = await _create_key(h, h.token(sub="alice"))
        kid = (await h.http("GET", "/api-keys", token=h.token(sub="alice"))).json()["items"][0]["id"]
        # bob ne voit pas la clé d'alice : sa liste est vide et la révocation échoue.
        assert (await h.http("GET", "/api-keys", token=h.token(sub="bob"))).json()["items"] == []
        r = await h.http("DELETE", f"/api-keys/{kid}", token=h.token(sub="bob"))
        assert r.status_code == 404
        # … et la clé d'alice marche toujours pour alice.
        assert (await h.http("GET", "/list/Customer", token=key)).status_code == 200
