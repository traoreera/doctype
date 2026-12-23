"""Les notifications dans un vrai navigateur, face au VRAI xauth (`app/auth`), au vrai xpulse et au plugin `system` : `ui/e2e/notifications.e2e.mjs`.

Deux membres de la même organisation, chacun dans SON navigateur, connectés par l'écran de connexion : l'administrateur crée une règle sans
rien taper de technique, l'essaie, l'enregistre ; un document créé fait apparaître l'alerte chez l'autre, sans recharger ; « Écrire à
quelqu'un » et « Prévenir quelqu'un » arrivent de même.

IGNORÉ (avec la raison) quand il manque un maillon : `app/auth` (hors dépôt), Node, `pnpm install`, le build du Desk ou Chromium.
`XCORE_DOCTYPE_SKIP_E2E=1` le désactive, `XCORE_DOCTYPE_E2E_SHOTS=<dossier>` garde les captures.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import xcore_doctype
from tests.e2e.test_desk_browser import PREFIX, ROOT, UI, _chromium_missing, _free_port
from tests.support import XAUTH_DIR, hermetic_services, host_tenancy

pytestmark = [
    pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1"),
    pytest.mark.skipif(not XAUTH_DIR.is_dir(), reason="le vrai xauth (app/auth, ou le sous-module vendor/auth) est absent de ce poste"),
]

ADMIN = ("admin@example.com", "Test-Passw0rd!42")
RITA = ("rita@example.com", "Rita-Passw0rd!42")

SHOP_MAIN = """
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
"""
# Le nom technique est anglais et ne se voit nulle part : le scénario choisit « Commande », jamais `Sales Order`.
ORDER = {
    "schema_version": 1, "name": "Sales Order", "label": "Commande", "module": "shop", "icon": "receipt", "title_field": "client",
    "naming": {"series": "CMD-{YYYY}-{#####}"},
    "fields": [
        {"fieldname": "client", "label": "Client", "fieldtype": "Text", "required": True, "in_list_view": True},
        {"fieldname": "priority", "label": "Priorité", "fieldtype": "Select", "options": ["Normale", "Haute"], "default": "Normale", "in_list_view": True},
        {"fieldname": "due", "label": "À livrer le", "fieldtype": "Date"},
        {"fieldname": "quantity", "label": "Quantité", "fieldtype": "Int"},
        {"fieldname": "amount", "label": "Montant", "fieldtype": "Currency", "decimals": 2, "options": "EUR"},
    ],
}


def _write_host(root: Path) -> None:
    config = hermetic_services(yaml.safe_load((ROOT / "integration.yaml").read_text()))  # jamais de Redis dans un test
    config["app"].pop("dotenv", None)  # le `.env` du développeur n'entre pas ici
    config["app"]["server"]["reload"] = False
    config["services"]["databases"]["default"]["url"] = f"sqlite+aiosqlite:///{root / 'e2e.db'}"
    config["tenancy"] = host_tenancy(config, enabled=True)
    (root / "integration.yaml").write_text(yaml.safe_dump(config))
    (root / "main.py").write_text(
        "from contextlib import asynccontextmanager\n\nfrom fastapi import FastAPI\nfrom xcore import Xcore\n\n"
        'xcore = Xcore(config_path="integration.yaml")\n\n\n'
        "@asynccontextmanager\nasync def lifespan(app: FastAPI):\n    await xcore.boot(app)\n    yield\n    await xcore.shutdown()\n\n\n"
        "app = FastAPI(lifespan=lifespan)\nxcore.setup(app)\n"
    )
    app = root / "app"
    app.mkdir()
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    package = Path(xcore_doctype.__file__).parent
    shutil.copytree(package / "plugin_dir", app / "xcore-doctype", ignore=skip)
    shutil.copytree(xcore_doctype.system_plugin_dir(), app / "system", ignore=skip)
    (app / "xpulse").symlink_to(xcore_doctype.platform_plugins_dir() / "xpulse")

    # Le vrai xauth : une copie, des clés JWT jetables, le compte administrateur du test, sans limite de débit (deux connexions suffisent).
    shutil.copytree(XAUTH_DIR, app / "auth", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "tests", "docs"))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (root / "private.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (root / "public.pem").write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    manifest = yaml.safe_load((app / "auth" / "plugin.yaml").read_text())
    manifest["jwt"].update(private_key_path=str(root / "private.pem"), public_key_path=str(root / "public.pem"))
    manifest["rate_limit"] = {"enabled": False, "routes": {}}
    manifest["env"] = {"ADMIN_EMAIL": ADMIN[0], "ADMIN_PASSWORD": ADMIN[1]}
    (app / "auth" / "plugin.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True))

    shop = app / "shop"
    (shop / "src").mkdir(parents=True)
    (shop / "doctypes").mkdir()
    (shop / "src" / "main.py").write_text(SHOP_MAIN)
    (shop / "doctypes" / "sales_order.yaml").write_text(yaml.safe_dump(ORDER, allow_unicode=True))
    (shop / "plugin.yaml").write_text(yaml.safe_dump({
        "name": "shop", "version": "0.1.0", "framework_version": ">=2.11.0,<3.0.0", "execution_mode": "trusted", "entry_point": "src/main.py",
        "requires": ["xcore-doctype", "auth"],  # xauth écoute `rbac.declare` : chargé AVANT, sinon les grants se perdent
    }))


def _add_rita(origin: str) -> None:
    """Rita s'inscrit, est invitée, accepte, et reçoit le droit de LIRE les commandes : un membre ordinaire, rien de plus."""
    with httpx.Client(base_url=f"{origin}/app/auth", timeout=30) as c:

        def post(path: str, body: dict, token: str | None = None) -> dict:
            c.cookies.clear()  # chaque appel dit qui il est : jamais le cookie de la connexion précédente
            r = c.post(path, json=body, headers={"Authorization": f"Bearer {token}"} if token else {})
            assert r.status_code in (200, 201), (path, r.status_code, r.text)
            return r.json()

        admin = post("/login", {"email": ADMIN[0], "password": ADMIN[1]})
        tenant, token = admin["tenant_id"], admin["access_token"]
        post("/register", {"email": RITA[0], "password": RITA[1]})
        rita = post("/login", {"email": RITA[0], "password": RITA[1]})
        invite = post("/invites/", {"tenant_id": tenant, "email": RITA[0]}, token)
        post("/invites/accept", {"token": invite["token"], "user_id": rita["user_id"]}, rita["access_token"])
        post(f"/rbac/tenants/{tenant}/members/{rita['user_id']}/permissions", {"permission_name": "shop:sales_order:read"}, token)


@contextmanager
def notification_host(root: Path):
    """L'hôte, sur un port libre, avec ses deux membres. Rend son origine (`http://127.0.0.1:<port>`)."""
    _write_host(root)
    port = _free_port()
    origin = f"http://127.0.0.1:{port}"
    log = root / "host.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XAUTH_", "ADMIN_"))}  # ni le SMTP ni le compte du poste
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
                                cwd=root, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 90
            while True:
                if proc.poll() is not None:
                    pytest.fail(f"l'hôte s'est arrêté au démarrage :\n{log.read_text()[-2000:]}")
                try:
                    if httpx.get(f"{origin}{PREFIX}/desk/config.json", timeout=1).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() > deadline:
                    pytest.fail(f"l'hôte n'a pas répondu en 90 s :\n{log.read_text()[-2000:]}")
                time.sleep(0.3)
            _add_rita(origin)
            yield origin
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_a_rule_made_without_typing_anything_technical_alerts_the_other_member_live(tmp_path):
    missing = _chromium_missing()
    if missing:
        pytest.skip(missing)
    with notification_host(tmp_path) as origin:
        env = {
            **os.environ,
            "DESK_URL": f"{origin}{PREFIX}/desk/",
            "ADMIN_EMAIL": ADMIN[0], "ADMIN_PASSWORD": ADMIN[1],
            "MEMBER_EMAIL": RITA[0], "MEMBER_PASSWORD": RITA[1],
            "SHOTS_DIR": os.environ.get("XCORE_DOCTYPE_E2E_SHOTS", ""),
        }
        run = subprocess.run(["node", "e2e/notifications.e2e.mjs"], cwd=UI, env=env, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, f"scénario des notifications en échec :\n{run.stdout}\n{run.stderr}"
