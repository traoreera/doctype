"""Rapports déclarés par plugin : bornes serveur, scopes document et permissions par champ."""

from __future__ import annotations

import json
from urllib.parse import urlencode

import yaml

from tests.integration.conftest import boot_host

MAIN = '''
from pathlib import Path
from xcore.sdk import TrustedBase, error

BASE = Path(__file__).resolve().parent.parent

class Plugin(TrustedBase):
    async def on_load(self):
        registry = self.get_service("doctype_registry")
        registry.load_dir(self.ctx.name, BASE / "doctypes")
        registry.load_reports(self.ctx.name, BASE / "reports")

    async def handle(self, action, payload):
        return error("no actions", "unknown_action")
'''

TICKET = {
    "schema_version": 1,
    "name": "Ticket",
    "module": "shop",
    "fields": [
        {"fieldname": "title", "fieldtype": "Text", "required": True},
        {"fieldname": "status", "fieldtype": "Select", "options": ["Open", "Closed"]},
        {"fieldname": "salary", "fieldtype": "Decimal", "decimals": 2, "permissions": {"read": ["shop:ticket:salary"]}},
    ],
}
TICKET_REPORT = {
    "schema_version": 1,
    "name": "tickets",
    "label": "Tickets",
    "doctype": "Ticket",
    "columns": ["title", "status"],
    "filters": ["status"],
    "order_by": "title",
    "page_size": 2,
}
SALARY_REPORT = {
    "schema_version": 1,
    "name": "payroll",
    "label": "Payroll",
    "doctype": "Ticket",
    "columns": ["title", "salary"],
    "filters": [],
}


def plugins():
    files = {f"doctypes/{d['name'].lower().replace(' ', '_')}.yaml": yaml.safe_dump(d) for d in (TICKET,)}
    files |= {f"reports/{d['name']}.yaml": yaml.safe_dump(d) for d in (TICKET_REPORT, SALARY_REPORT)}
    return {"shop": (MAIN, files)}


async def test_plugin_report_is_filtered_paginated_and_field_scoped(tmp_path, monkeypatch):
    async with boot_host(tmp_path, inline_plugins=plugins()) as host:
        admin = host.token(sub="alice", permissions=["shop:ticket:read", "shop:ticket:write", "shop:ticket:salary"])
        for title, status in (("C", "Open"), ("A", "Closed"), ("B", "Open")):
            created = await host.http("POST", "/doc/Ticket", token=admin, json={"data": {"title": title, "status": status, "salary": "12.30"}})
            assert created.status_code == 201, created.text

        listed = await host.http("GET", "/reports", token=admin)
        assert listed.status_code == 200 and [item["name"] for item in listed.json()["items"]] == ["shop.payroll", "shop.tickets"]
        page = await host.http("GET", "/reports/shop.tickets?" + urlencode({"filters": json.dumps({"status": "Open"})}), token=admin)
        assert page.status_code == 200, page.text
        body = page.json()
        assert body["total"] == 2 and body["limit"] == 2
        assert [row["data"]["title"] for row in body["items"]] == ["B", "C"]
        assert "salary" not in body["items"][0]["data"]
        bad = await host.http("GET", "/reports/shop.tickets?" + urlencode({"filters": json.dumps({"salary": "12.30"})}), token=admin)
        assert bad.status_code == 422 and bad.json()["detail"]["code"] == "report_filter"
        monkeypatch.setattr("httpx._urlparse.MAX_URL_LENGTH", 10_000_000)
        for depth in (900, 200_000):  # des milliers de crochets débordaient la pile de `json` : une erreur interne
            for flt in ("[" * depth + "]" * depth, '{"status":' + "[" * depth + "]" * depth + "}", "[" * 2 * depth):
                deep = await host.http("GET", "/reports/shop.tickets", token=admin, params={"filters": flt})
                assert deep.status_code == 422, (depth, flt[:12], deep.text[:200])
        assert (await host.http("GET", "/reports/shop.tickets", token=admin, params={"filters": "{"})).json()["detail"]["code"] == "report_filter"

        reader = host.token(sub="rita", permissions=["shop:ticket:read"])
        available = await host.http("GET", "/reports", token=reader)
        assert [item["name"] for item in available.json()["items"]] == ["shop.tickets"]
        denied = await host.http("GET", "/reports/shop.payroll", token=reader)
        assert denied.status_code == 403