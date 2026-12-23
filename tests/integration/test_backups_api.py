"""Round-trip HTTP des sauvegardes : dépôt, téléchargement binaire et restauration sur un tenant vierge."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest

from tests.integration.conftest import boot_host
from xcore_doctype import system_plugin_dir
from xcore_doctype.features.instance import nightly
from xcore_doctype.features.notifications.notification_rules import NO_SMTP


def _system_plugin() -> tuple[str, dict[str, str]]:
    root = system_plugin_dir()
    files = {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for folder in ("doctypes", "workspaces", "translations")
        for path in (root / folder).rglob("*.yaml")
    }
    return (root / "src" / "main.py").read_text(encoding="utf-8"), files


@pytest.mark.asyncio
async def test_manual_backup_can_be_downloaded_and_restored_over_http(tmp_path: Path):
    async with boot_host(tmp_path, inline_plugins={"system": _system_plugin()}) as host:
        permissions = [
            "sales:customer:read",
            "sales:customer:write",
            "system:backup:create",
            "system:backup:read",
            "system:backup:write",
        ]
        admin = host.token(sub="backup-admin", permissions=permissions)
        customer = await host.http(
            "POST", "/doc/Customer", token=admin, json={"data": {"customer_name": "Round trip"}}
        )
        assert customer.status_code == 201, customer.text

        started = await host.http(
            "POST", "/backups/run", token=admin, json={"passphrase": "correct-horse-battery"}
        )
        assert started.status_code == 202, started.text
        job_id = started.json()["id"]
        for _ in range(200):
            job = await host.http("GET", f"/jobs/{job_id}", token=admin)
            assert job.status_code == 200, job.text
            if job.json()["status"] in {"done", "failed"}:
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("la tâche de sauvegarde n'a pas terminé")
        assert job.json()["status"] == "done", job.text

        backups = await host.http("GET", "/list/Backup", token=admin)
        assert backups.status_code == 200, backups.text
        name = backups.json()["items"][0]["name"]
        downloaded = await host.http("GET", f"/backups/download/{name}", token=admin)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content.startswith(b"XDTBK1")
        assert ".xdtbk" in downloaded.headers["content-disposition"]

        encoded = base64.b64encode(downloaded.content).decode("ascii")
        target = host.token(sub="restore-admin", tenant="globex", permissions=permissions)
        refused = await host.http(
            "POST", "/backups/restore", token=target, tenant="globex",
            json={"content": encoded, "passphrase": "correct-horse-battery"},
        )
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "backup_foreign_tenant"

        restored = await host.http(
            "POST", "/backups/restore", token=target, tenant="globex",
            json={"content": encoded, "passphrase": "correct-horse-battery", "allow_foreign": True},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["documents"] == 1
        copied = await host.http("GET", f"/doc/Customer/{customer.json()['name']}", token=target, tenant="globex")
        assert copied.status_code == 200 and copied.json()["data"]["customer_name"] == "Round trip"


@pytest.mark.asyncio
async def test_the_state_of_the_nightly_backup_is_for_the_platform_administrator_only(tmp_path: Path):
    """Elle contient toutes les organisations et des chemins du serveur : ni un membre, ni l'administrateur d'une organisation ne la lit."""
    async with boot_host(tmp_path, inline_plugins={"system": _system_plugin()}, doctype_config={"nightly_backup": {"at": "02:30", "keep": 3}}) as host:
        for permissions in ([], ["system:backup:read", "system:backup:write", "system:backup:create"]):
            refused = await host.http("GET", "/instance/backup", token=host.token(permissions=permissions))
            assert refused.status_code == 403, refused.text
        seen = await host.http("GET", "/instance/backup", token=host.token(permissions=["admin:*"]))
        assert seen.status_code == 200, seen.text
        nightly = seen.json()["nightly"]
        assert (nightly["at"], nightly["keep"], nightly["last"], nightly["failure"]) == ("02:30", 3, None, None)
        assert (await host.http("GET", "/instance/backup", token=None)).status_code == 401


@pytest.mark.asyncio
async def test_the_screen_says_who_is_written_to_and_why_the_e_mail_would_not_leave(tmp_path: Path):
    """Un réglage `alert_email` sur un serveur qui ne peut pas envoyer d'e-mail : mieux vaut le lire un mardi que le découvrir la nuit de la panne."""
    config = {"nightly_backup": {"at": "02:30", "keep": 3, "alert_email": "ops@exemple.fr"}}
    async with boot_host(tmp_path, inline_plugins={"system": _system_plugin()}, doctype_config=config) as host:
        admin = host.token(permissions=["admin:*"])
        alert = (await host.http("GET", "/instance/backup", token=admin)).json()["nightly"]["alert"]
        assert alert["to"] == ["ops@exemple.fr"] and alert["last"] is None
        assert alert["unavailable"] in (nightly.NO_MAILER, NO_SMTP)  # ce serveur de test n'a pas de quoi envoyer
        asked = {**host.headers(admin, "acme"), "Accept-Language": "en"}
        english = (await host.client.get(host.base + "/instance/backup", headers=asked)).json()["nightly"]["alert"]
        assert english["unavailable"] != alert["unavailable"] and "mail" in english["unavailable"].lower()
    async with boot_host(tmp_path / "sans", inline_plugins={"system": _system_plugin()}, doctype_config={"nightly_backup": {"at": "02:30"}}) as host:
        assert (await host.http("GET", "/instance/backup", token=host.token(permissions=["admin:*"]))).json()["nightly"]["alert"] is None


@pytest.mark.asyncio
async def test_without_the_setting_the_screen_says_it_is_off(tmp_path: Path):
    async with boot_host(tmp_path, inline_plugins={"system": _system_plugin()}) as host:
        seen = await host.http("GET", "/instance/backup", token=host.token(permissions=["admin:*"]))
        assert seen.json() == {"nightly": None}
