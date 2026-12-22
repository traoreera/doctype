"""Le VRAI xauth sur un vrai hôte, par un navigateur : la session tient dans des cookies HttpOnly, le client ne garde aucun jeton.

Le client parle en https : `httpx` ne renvoie un cookie `Secure` que là, comme un navigateur (localhost mis à part).
"""

from __future__ import annotations

from http.cookies import SimpleCookie

import httpx
import pytest
import yaml

from tests.integration.conftest import XAUTH_ADMIN, boot_host
from tests.integration.test_xauth_real import PLUGINS, RITA
from tests.support import XAUTH_DIR

pytestmark = pytest.mark.skipif(not XAUTH_DIR.is_dir(), reason="le vrai xauth (app/auth, ou le sous-module vendor/auth) est absent de ce poste")


def browser(h) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://erp.test")


def cookies_of(r) -> dict:
    return {(name, m["path"]): m for line in r.headers.get_list("set-cookie") for name, m in SimpleCookie(line).items()}


async def sign_in(web, email, password):
    r = await web.post("/app/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r


async def test_a_browser_lives_on_its_cookies_from_login_to_logout(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h, browser(h) as web:
        r = await sign_in(web, *XAUTH_ADMIN)
        posed = cookies_of(r)
        shipped = yaml.safe_load((XAUTH_DIR / "plugin.yaml").read_text())["jwt"]
        assert int(posed["access_token", "/"]["max-age"]) == shipped["access_expire_minutes"] * 60
        assert int(posed["xauth_refresh", "/app/auth"]["max-age"]) == shipped["refresh_expire_days"] * 86400  # le préfixe de CET hôte
        assert all(m["secure"] and m["httponly"] and m["samesite"] == "lax" for m in posed.values())

        tenant = {"X-Tenant-ID": r.json()["tenant_id"]}
        assert (await web.get("/app/xcore-doctype/meta", headers=tenant)).status_code == 200  # le moteur accepte le cookie seul
        fresh = await web.post("/app/auth/refresh")
        assert fresh.status_code == 200 and fresh.json()["access_token"] and fresh.json()["refresh_token"] == ""
        assert (await web.get("/app/xcore-doctype/meta", headers=tenant)).status_code == 200

        out = await web.post("/app/auth/logout")
        assert out.status_code == 204 and not list(web.cookies.jar)
        assert (await web.get("/app/xcore-doctype/meta", headers=tenant)).status_code == 401
        assert (await web.post("/app/auth/logout")).status_code == 204


async def test_a_new_account_creates_its_organisation_then_resets_its_password_with_cookies(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h, browser(h) as web, browser(h) as intruder:
        assert (await web.post("/app/auth/register", json={"email": RITA[0], "password": RITA[1]})).status_code == 201
        assert (await sign_in(web, *RITA)).json()["onboarding_required"] is True
        made = await web.post("/app/auth/setup/create", json={"name": "Chez Rita", "slug": "chez-rita"})
        assert made.status_code == 200 and made.json()["refresh_token"] == ""
        tenant = {"X-Tenant-ID": made.json()["tenant_id"]}
        assert (await web.get("/app/xcore-doctype/meta", headers=tenant)).status_code == 200

        await sign_in(intruder, *RITA)
        changed = await web.patch("/app/auth/account/password", json={"current_password": RITA[1], "new_password": "Rita-Neuf0rd!8"})
        assert changed.status_code == 200, changed.text
        assert not list(web.cookies.jar)
        assert (await intruder.get("/app/xcore-doctype/meta", headers=tenant)).status_code == 401
        assert (await intruder.post("/app/auth/refresh")).status_code == 401


@pytest.mark.parametrize("section, word", [({"secure": "peut-être"}, "cookies.secure"), ({"samesite": "none", "secure": False}, "exige secure")])
async def test_a_wrong_cookie_setting_stops_the_plugin_with_its_reason(tmp_path, section, word, monkeypatch, caplog, capfd):
    copy = tmp_path / "xauth"
    import shutil

    shutil.copytree(XAUTH_DIR, copy, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    manifest = yaml.safe_load((copy / "plugin.yaml").read_text())
    manifest["cookies"] = section
    (copy / "plugin.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True))
    monkeypatch.setattr("tests.integration.conftest.XAUTH_DIR", copy)
    async with boot_host(tmp_path, xauth=True, operator_doctypes=False) as h:
        assert (await h.client.post("/app/auth/login", json={"email": XAUTH_ADMIN[0], "password": XAUTH_ADMIN[1]})).status_code in (401, 404)
        log = "".join(p.read_text() for p in (h.root / "log").glob("*.log*"))
    assert word in log + caplog.text + "".join(capfd.readouterr())


async def test_an_insecure_setting_is_followed_and_said_at_startup(tmp_path, monkeypatch, caplog, capfd):
    import shutil

    copy = tmp_path / "xauth"
    shutil.copytree(XAUTH_DIR, copy, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    manifest = yaml.safe_load((copy / "plugin.yaml").read_text())
    manifest["cookies"] = {"secure": False}
    (copy / "plugin.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True))
    monkeypatch.setattr("tests.integration.conftest.XAUTH_DIR", copy)
    async with boot_host(tmp_path, xauth=True, operator_doctypes=False) as h:
        r = await h.client.post("/app/auth/login", json={"email": XAUTH_ADMIN[0], "password": XAUTH_ADMIN[1]})
        assert r.status_code == 200 and not any(m["secure"] for m in cookies_of(r).values())
        assert (await h.client.post("/app/auth/refresh")).status_code == 200  # en http, sans Secure, le cookie revient
        log = "".join(p.read_text() for p in (h.root / "log").glob("*.log*"))
    assert "cookies.secure = false" in log + caplog.text + "".join(capfd.readouterr())
