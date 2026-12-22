"""Les actions IPC répondent par leur résultat ou par un refus nommé, jamais par « erreur interne ».

Le découpage de `plugin.py` en mixins avait laissé deux noms non importés : `meta.list` échouait toujours, et un champ oublié dans une
action répondait `internal_error` au lieu de `missing_field`.
"""

from __future__ import annotations

from tests.integration.conftest import boot_host


async def test_meta_list_answers_and_a_missing_field_is_named(tmp_path):
    async with boot_host(tmp_path) as h:
        token = h.token(tenant="acme")
        listed = await h.action("meta.list", {}, token=token, tenant="acme")
        assert listed["status"] == "ok" and "Customer" in {d["name"] for d in listed["items"]}, listed
        assert listed["items"] == (await h.http("GET", "/meta", token=token, tenant="acme")).json()
        refused = await h.action("doc.get", {"doctype": "Customer"}, token=token, tenant="acme")
        assert (refused["status"], refused["code"]) == ("error", "missing_field"), refused
