"""Un plugin fournit le périmètre d'un utilisateur (traoreera/doctype#96) sur un vrai hôte : il l'enregistre, et les portes HTTP et IPC
le résolvent. L'unité des règles est dans `tests/unit/test_scope_providers.py` ; ici, le CÂBLAGE."""

from __future__ import annotations

import yaml

from tests.integration.conftest import boot_host

MAIN = '''
from pathlib import Path
from xcore.sdk import TrustedBase, error


class Plugin(TrustedBase):
    async def on_load(self):
        self.get_service("doctype_scopes").register(self.ctx.name, "mail.mailboxes", self.mailboxes)
        self.get_service("doctype_registry").load_dir(self.ctx.name, Path(__file__).resolve().parent.parent / "doctypes")

    async def on_unload(self):
        self.get_service("doctype_scopes").unregister_owner(self.ctx.name)
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)

    async def mailboxes(self, ctx):
        if "Tout" in ctx.roles:
            return ["compta", "atelier"]
        return {"Comptabilité": ["compta"], "Atelier": ["atelier"]}.get(next(iter(ctx.roles), ""), [])

    async def handle(self, action, payload):
        return error("no actions", "unknown_action")
'''
EMAIL = {
    "schema_version": 1, "name": "Email", "module": "mail",
    "fields": [{"fieldname": "mailbox", "fieldtype": "Text"}],
    "permissions": {
        "read": [{"grant": "mail:email:read", "match": {"field": "mailbox", "provider": "mail.mailboxes"}}],
        "write": [{"grant": "mail:email:write", "match": {"field": "mailbox", "provider": "mail.mailboxes"}}],
        # Sans cette ligne, `create` retombe sur `…:write` par convention, SANS périmètre : chaque action se borne à part.
        "create": [{"grant": "mail:email:write", "match": {"field": "mailbox", "provider": "mail.mailboxes"}}],
    },
}
GRANTS = ["mail:email:read", "mail:email:write"]


async def test_each_door_resolves_the_scope_of_the_caller(tmp_path):
    plugin = (MAIN, {"doctypes/email.yaml": yaml.safe_dump(EMAIL)})
    async with boot_host(tmp_path, operator_doctypes=False, inline_plugins={"mail": plugin}) as h:
        accountant = h.token(sub="ada", roles=["Comptabilité"], permissions=GRANTS)
        nobody = h.token(sub="nil", roles=[], permissions=GRANTS)
        r = await h.http("POST", "/doc/Email", token=accountant, json={"data": {"mailbox": "compta"}})
        assert r.status_code == 201, r.text
        name = r.json()["name"]
        assert (await h.http("POST", "/doc/Email", token=accountant, json={"data": {"mailbox": "atelier"}})).status_code == 403

        everyone = h.token(sub="eve", roles=["Tout"], permissions=GRANTS)
        assert (await h.http("POST", "/doc/Email", token=everyone, json={"data": {"mailbox": "atelier"}})).status_code == 201
        assert (await h.http("GET", "/list/Email", token=everyone)).json()["total"] == 2  # il y a bien un document à ne pas montrer
        r = await h.http("GET", "/list/Email", token=accountant)
        assert r.status_code == 200 and r.json().get("total") == 1, r.text
        assert (await h.http("GET", "/list/Email", token=nobody)).status_code == 403
        workshop = h.token(sub="wil", roles=["Atelier"], permissions=GRANTS)
        assert (await h.http("GET", f"/doc/Email/{name}", token=workshop)).status_code == 404

        listed = await h.action("doc.list", {"doctype": "Email"}, token=accountant)
        assert listed["total"] == 1, listed
