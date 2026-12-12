"""Les types créés dans le Desk sont propres au tenant et restent utilisables par HTTP et IPC."""

from __future__ import annotations

from tests.integration.conftest import boot_host


NOTE = {
    "schema_version": 1,
    "name": "Private Note",
    "fields": [{"fieldname": "title", "fieldtype": "Text", "required": True}],
}
ADMIN = ["system:system_settings:write"]


async def test_a_tenant_doctype_runs_through_http_and_ipc_but_not_another_tenant(tmp_path):
    async with boot_host(tmp_path, operator_doctypes=False) as host:
        admin = host.token(sub="alice", permissions=ADMIN)
        saved = await host.http("PUT", "/doctype-definitions", token=admin, json={"definition": NOTE})
        assert saved.status_code == 200, saved.text
        assert saved.json()["definition"]["module"] == "custom"

        created = await host.http("POST", "/doc/Private%20Note", token=admin, json={"data": {"title": "HTTP"}})
        assert created.status_code == 201, created.text
        name = created.json()["name"]
        assert (await host.http("GET", f"/doc/Private%20Note/{name}", token=admin)).json()["data"]["title"] == "HTTP"

        ipc = await host.action("doc.save", {"doctype": "Private Note", "data": {"title": "IPC"}}, token=admin)
        assert ipc["doc"]["data"]["title"] == "IPC"
        assert (await host.action("doc.get", {"doctype": "Private Note", "name": ipc["doc"]["name"]}, token=admin))["doc"]["data"]["title"] == "IPC"

        other = host.token(sub="bob", permissions=ADMIN, tenant="globex")
        missing = await host.http("GET", f"/doc/Private%20Note/{name}", token=other, tenant="globex")
        assert missing.status_code == 404
        denied = await host.action("doc.get", {"doctype": "Private Note", "name": name}, token=other, tenant="globex")
        assert denied["code"] == "doctype_not_found"

        renamed_label = await host.http("PUT", "/doctype-definitions", token=admin, json={"definition": {**NOTE, "label": "Note privée"}})
        assert renamed_label.status_code == 200
        locked = await host.http(
            "PUT", "/doctype-definitions", token=admin,
            json={"definition": {**NOTE, "fields": [*NOTE["fields"], {"fieldname": "status", "fieldtype": "Text"}]}},
        )
        assert locked.status_code == 409