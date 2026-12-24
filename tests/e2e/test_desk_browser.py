"""Le Desk dans un vrai navigateur, face à un vrai serveur xcore : `ui/e2e/desk.e2e.mjs`.

Ce test lance un hôte uvicorn dans un dossier temporaire (base SQLite vierge, tenant neuf), fabrique un jeton de
développement, puis exécute le scénario Playwright de `ui/e2e/`. Il vérifie la sortie de phase 2 : « le DocType Client se
gère entièrement depuis l'UI ».

Il est IGNORÉ (avec la raison) quand il manque un maillon : Node, `pnpm install` dans `ui/`, le build (`pnpm build`) ou un
Chromium installé. `XCORE_DOCTYPE_SKIP_E2E=1` le désactive, `XCORE_DOCTYPE_E2E_SHOTS=<dossier>` garde les captures d'écran.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
import yaml

import xcore_doctype
from tests.support import (
    FIXTURES,
    hermetic_services,
    host_tenancy,
    install_dev_auth,
    mint_token,
)

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "ui"
DIST = Path(xcore_doctype.__file__).parent / "ui" / "dist"
PLUGIN_DIR = Path(xcore_doctype.__file__).parent / "plugin_dir"
SECRET = "e2e-browser-secret"
PREFIX = "/app/xcore-doctype"
GRANTS = (
    [f"sales:{t}:{a}" for t in ("customer", "country", "invoice") for a in ("read", "write", "delete", "import", "export", "print", "email")]
    + [f"stock:{t}:{a}" for t in ("item", "warehouse", "stock_entry") for a in ("read", "write", "delete", "import", "export", "print", "email")]
    + ["stock:stock_entry:submit", "stock:stock_entry:cancel", "stock:stock_ledger_entry:read", "stock:bin:read"]
    + [f"biblio:{t}:{a}" for t in ("livre", "emprunt") for a in ("read", "write", "delete")]
    + [f"flux:demande:{a}" for a in ("read", "write", "delete", "workflow_soumettre", "workflow_approuver", "workflow_refuser", "workflow_reprendre")]
)


def _chromium_missing() -> str | None:
    node = shutil.which("node")
    if node is None:
        return "node est introuvable"
    if not (UI / "node_modules" / "playwright-core").is_dir():
        return "dépendances du Desk absentes (pnpm install dans ui/)"
    if not (DIST / "index.html").is_file():
        return "Desk non construit (pnpm build dans ui/)"
    probe = (
        "import { chromium } from 'playwright-core'; import { existsSync } from 'node:fs';"
        "process.exit(process.env.CHROME ? (existsSync(process.env.CHROME) ? 0 : 1) : existsSync(chromium.executablePath()) ? 0 : 1)"
    )
    ok = subprocess.run([node, "--input-type=module", "-e", probe], cwd=UI, capture_output=True).returncode == 0
    return None if ok else "aucun Chromium installé pour Playwright (npx playwright-core install chromium, ou CHROME=<exécutable>)"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def host(tmp_path, request):
    """Un hôte xcore réel, sur un port libre, avec le plugin, dev-auth et les DocTypes d'exemple.

    Paramètre indirect `{"extensions": [...]}` : les plugins dont l'opérateur laisse servir l'extension du Desk (D28)."""
    extensions = getattr(request, "param", {}).get("extensions")
    developer = getattr(request, "param", {}).get("developer", False)
    platform = getattr(request, "param", {}).get("platform", False)
    mounted = getattr(request, "param", {}).get("mounted")  # un chemin (`/erp`) : le Desk AUSSI monté hors du plugin (`mount_desk`)
    # Des plugins de test en plus, COPIÉS (ils peuvent écrire dans leur dossier : `mailer` y tient sa boîte d'envoi).
    extra_plugins = getattr(request, "param", {}).get("plugins", [])
    # Les droits que l'auth de test rend à `xauth.user.permissions` (identifiant -> grants) : ce qu'xflow redemande pour agir au nom
    # d'un utilisateur. Sans eux, une étape `doc.*` d'un flux échoue (« utilisateur inconnu »), comme avec un compte parti.
    auth_grants = getattr(request, "param", {}).get("auth_grants")
    config = hermetic_services(yaml.safe_load((ROOT / "integration.yaml").read_text()))  # jamais de Redis dans un test
    config["services"]["databases"]["default"]["url"] = f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}"
    config["tenancy"] = host_tenancy(config, enabled=True)
    if mounted:  # un Desk monté hors du plugin sert aussi des fichiers statiques : xcore 2.11 exigerait sinon une identité
        config["tenancy"]["public_paths"] = (*config["tenancy"].get("public_paths", ()), f"{mounted}/*")
    config["app"]["server"]["reload"] = False
    (tmp_path / "integration.yaml").write_text(yaml.safe_dump(config))
    # Le point d'entrée de l'hôte : écrit sur place (le `main.py` de la racine est local au développement, hors dépôt).
    (tmp_path / "main.py").write_text(
        "from contextlib import asynccontextmanager\n\nfrom fastapi import FastAPI\nfrom xcore import Xcore\n\n"
        'xcore = Xcore(config_path="integration.yaml")\n\n\n'
        "@asynccontextmanager\nasync def lifespan(app: FastAPI):\n    await xcore.boot(app)\n    yield\n    await xcore.shutdown()\n\n\n"
        'app = FastAPI(title=".", version="0.1.0", lifespan=lifespan)\n\n'
        "xcore.setup(app)\n\n\n@app.get(\"/health\")\nasync def health():\n    return {\"status\": \"ok\"}\n"
        + (
            "\n\nfrom xcore_doctype.features.mount import Config, mount_desk\n\n"
            f"mount_desk(app, Config(path={mounted!r}, api_base={PREFIX!r}, login_url=None))\n"
            if mounted else ""
        )
    )
    (tmp_path / "app").mkdir()
    # Une COPIE du plugin : ce scénario se connecte par jeton collé (plugin de test `auth`, HMAC), pas par xauth : `login_url` y est retiré.
    shutil.copytree(PLUGIN_DIR, tmp_path / "app" / "xcore-doctype", ignore=shutil.ignore_patterns("__pycache__"))
    manifest = tmp_path / "app" / "xcore-doctype" / "plugin.yaml"
    manifest.write_text(re.sub(r"^(\s*)login_url:.*$", r"\1login_url: null", manifest.read_text(), flags=re.M))
    if developer:
        data = yaml.safe_load(manifest.read_text())
        data.setdefault("doctype", {}).setdefault("desk", {})["developer_mode"] = True
        manifest.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    if extensions is not None:
        data = yaml.safe_load(manifest.read_text())
        data.setdefault("doctype", {}).setdefault("desk", {})["extensions"] = extensions
        manifest.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    install_dev_auth(tmp_path / "app" / "auth", link=auth_grants is None)  # le plugin de TEST, nommé `auth` : les plugins du dépôt le `requires`
    if auth_grants is not None:  # une COPIE, dont le manifeste reçoit les droits et nomme qui peut l'appeler (le moteur, xflow)
        auth_manifest = tmp_path / "app" / "auth" / "plugin.yaml"
        data = yaml.safe_load(auth_manifest.read_text())
        data.update(grants=auth_grants, allowed_callers=["xcore-doctype", "xflow"], permissions=[{"resource": "xauth.*", "actions": ["*"], "effect": "allow"}])
        auth_manifest.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    (tmp_path / "app" / "geo").symlink_to(FIXTURES / "geo")  # le référentiel partagé (pays, devises) que `stock` requires
    (tmp_path / "app" / "stock").symlink_to(FIXTURES / "stock")  # le stock : articles, entrepôts, mouvements soumettables
    (tmp_path / "app" / "sales").symlink_to(FIXTURES / "sales")  # le plugin métier : il apporte les DocTypes et le hook du total
    (tmp_path / "app" / "biblio").symlink_to(ROOT / "examples" / "biblio")  # le plugin d'exemple de la documentation
    (tmp_path / "app" / "flux").symlink_to(FIXTURES / "flux")  # un type à circuit d'approbation (l'éditeur du circuit)
    for name in extra_plugins:
        shutil.copytree(FIXTURES / name, tmp_path / "app" / name, ignore=shutil.ignore_patterns("__pycache__", "outbox.jsonl"))

    env = {**os.environ, "XCORE_DEV_AUTH_SECRET": SECRET}
    if platform:
        # La plateforme livrée avec le moteur : xlicense (abonnements) et xpulse (temps réel), avec la paire RSA des licences.
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        for name in xcore_doctype.PLATFORM_PLUGINS:
            (tmp_path / "app" / name).symlink_to(xcore_doctype.platform_plugins_dir() / name)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        (tmp_path / "lic-private.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (tmp_path / "lic-public.pem").write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        env["XLICENSE_PRIVATE_KEY_PATH"], env["XLICENSE_PUBLIC_KEY_PATH"] = str(tmp_path / "lic-private.pem"), str(tmp_path / "lic-public.pem")

    port = _free_port()
    log = (tmp_path / "host.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}{PREFIX}"
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"l'hôte s'est arrêté au démarrage :\n{(tmp_path / 'host.log').read_text()[-2000:]}")
            try:
                if httpx.get(f"{base}/desk/config.json", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.3)
        else:
            pytest.fail("l'hôte n'a pas répondu en 60 s")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def _scenario(
    host: str, script: str, *, permissions: list[str] | None = None, desk: str | None = None, others: dict[str, list[str]] | None = None, **extra_env: str
) -> subprocess.CompletedProcess:
    missing = _chromium_missing()
    if missing:
        pytest.skip(missing)
    tenant = f"e2e-{uuid.uuid4().hex[:8]}"  # un tenant neuf : le scénario part d'une liste vide quoi qu'il arrive
    token = mint_token(
        SECRET,
        {"sub": "alice", "tenant_id": tenant, "permissions": GRANTS + (permissions or []), "user": {"email": "alice@example.com", "tenant_id": tenant}},
        ttl=3600,
    )
    # D'autres personnes de la MÊME organisation (identifiant -> ses grants, et eux seuls) : le jeton de chacune arrive au scénario
    # dans `DESK_TOKEN_<IDENTIFIANT>`.
    for who, grants in (others or {}).items():
        claims = {"sub": who, "tenant_id": tenant, "permissions": grants, "user": {"email": f"{who}@example.com", "tenant_id": tenant}}
        extra_env[f"DESK_TOKEN_{who.upper()}"] = mint_token(SECRET, claims, ttl=3600)
    env = {
        **os.environ,
        "DESK_URL": desk or f"{host}/desk/",
        "DESK_API": host,
        "DESK_TOKEN": token,
        "DESK_TENANT": tenant,
        "SHOTS_DIR": os.environ.get("XCORE_DOCTYPE_E2E_SHOTS", ""),
        **extra_env,
    }
    return subprocess.run(["node", script], cwd=UI, env=env, capture_output=True, text=True, timeout=300)


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
def test_the_customer_doctype_is_managed_entirely_from_the_desk(host):
    run = _scenario(host, "e2e/desk.e2e.mjs")
    assert run.returncode == 0, f"scénario du Desk en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"extensions": ["sales"]}], indirect=True)
def test_a_plugins_desk_extension_runs_in_the_browser_under_the_csp(host):
    """D28 : l'extension de `sales` (autorisée par l'opérateur) se charge par l'import map, sous la CSP stricte, et étend le Desk."""
    run = _scenario(host, "e2e/extensions.e2e.mjs")
    assert run.returncode == 0, f"scénario des extensions en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"extensions": ["sales"], "mounted": "/erp"}], indirect=True)
def test_a_desk_mounted_elsewhere_still_loads_the_plugins_extensions(host):
    """Le défaut signalé le 4 nov. : monté hors du plugin (`mount_desk`, sous `/erp`), le Desk ne chargeait plus aucune extension.
    Son `config.json` renvoie maintenant à celui du plugin (`extensions_from`) : le MÊME scénario que dans le plugin, sous la CSP du montage."""
    run = _scenario(host, "e2e/extensions.e2e.mjs", desk=host.removesuffix(PREFIX) + "/erp/")
    assert run.returncode == 0, f"scénario des extensions (Desk monté) en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"extensions": ["biblio"]}], indirect=True)
def test_the_example_plugins_desk_extension_runs_in_the_browser(host):
    """`examples/biblio` : commande, page, lien, panneau et action de son extension, dans Chromium, sous la vraie CSP."""
    run = _scenario(host, "e2e/biblio.e2e.mjs")
    assert run.returncode == 0, f"scénario biblio en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"platform": True, "auth_grants": {"alice": GRANTS + ["xflow:workflows:read", "xflow:workflows:write", "xflow:runs:read", "xflow:runs:write"]}}], indirect=True)
def test_the_workflow_builder_draws_the_circuit_and_tightens_it(host):
    """L'éditeur du circuit (Vue Flow) sous la vraie CSP : le graphe, le droit d'une transition, une transition fermée que le serveur n'offre
    plus, un état et une transition AJOUTÉS par l'organisation, et une automatisation (le vrai xflow) liée à une transition qui part quand
    un document la franchit."""
    run = _scenario(host, "e2e/workflow.e2e.mjs", permissions=["xflow:workflows:read", "xflow:workflows:write", "xflow:runs:read", "xflow:runs:write"])
    assert run.returncode == 0, f"scénario du circuit en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
def test_printing_previews_in_a_sandboxed_frame_and_downloads_a_real_pdf(host):
    """Imprimer dans un vrai navigateur : l'aperçu en bac à sable (jsdom n'applique pas l'isolation d'origine, et
    c'est elle qui avait cassé le bouton « Imprimer »), aucun script dans le cadre, et le PDF du serveur."""
    run = _scenario(host, "e2e/print.e2e.mjs")
    assert run.returncode == 0, f"scénario d'impression en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
def test_the_print_builder_chooses_fields_and_the_preview_follows(host):
    """« Personnaliser l'impression » : choisir les champs, l'aperçu qui suit, l'enregistrement que l'impression
    emploie ensuite, et le retour à l'original. Ce qu'un test de composant ne peut pas montrer."""
    run = _scenario(host, "e2e/printbuilder.e2e.mjs")
    assert run.returncode == 0, f"scénario de l'éditeur d'impression en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
def test_the_form_builder_rearranges_and_adds_fields_in_the_browser(host):
    """« Personnaliser le formulaire » sous la vraie CSP : un vrai glisser-déposer, un champ ajouté, la fiche qui suit, le retour à l'application."""
    run = _scenario(host, "e2e/formbuilder.e2e.mjs")
    assert run.returncode == 0, f"scénario du Form Builder en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"developer": True}], indirect=True)
def test_the_developer_builder_makes_a_yaml_that_a_plugin_loads(host, tmp_path):
    """Mode développeur : un type bâti dans le navigateur, téléchargé en YAML, puis CHARGÉ comme un plugin le ferait (`xcore-doctype check`)."""
    from xcore_doctype.cli import check

    plugin = tmp_path / "support" / "doctypes"
    plugin.mkdir(parents=True)
    out = plugin / "support_ticket.yaml"
    run = _scenario(host, "e2e/devbuilder.e2e.mjs", DEV_YAML_OUT=str(out))
    assert run.returncode == 0, f"scénario du constructeur en échec :\n{run.stdout}\n{run.stderr}"
    _, findings = check([plugin], owner="support", needs=[FIXTURES / "geo" / "doctypes", FIXTURES / "stock" / "doctypes", FIXTURES / "sales" / "doctypes"])
    assert not [f for f in findings if f.level == "error"], findings


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"platform": True}], indirect=True)
def test_the_platform_live_documents_and_my_modules_in_the_browser(host):
    """La plateforme dans Chromium, face au vrai xpulse (flux SSE) et au vrai xlicense : une liste et une fiche suivent ce qu'on enregistre
    ailleurs (sans recharger la page, la saisie en cours gardée), et « Mes modules » prend un module gratuit puis s'arrête proprement à la
    caisse d'un module payant (sans clés Stripe ici : le refus doit se lire, jamais une page cassée). `admin:*` : dev-auth n'a pas
    `xauth.tenant_access`, l'administrateur de la plateforme passe (et peut mettre des modules en rayon)."""
    run = _scenario(host, "e2e/platform.e2e.mjs", permissions=["admin:*"])
    assert run.returncode == 0, f"scénario de la plateforme en échec :\n{run.stdout}\n{run.stderr}"


XFLOW_GRANTS = ["xflow:workflows:read", "xflow:workflows:write", "xflow:runs:read", "xflow:runs:write"]


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"platform": True, "auth_grants": {"alice": GRANTS + XFLOW_GRANTS}}], indirect=True)
def test_an_automation_is_created_run_and_followed_from_the_desk(host):
    """Les Automatisations dans Chromium, face au vrai xflow : l'entrée de la barre latérale, puis l'éditeur PLEINE PAGE (palette |
    graphe | propriétés) — une étape GLISSÉE de la palette sur le canevas, une deuxième reliée à la première en tirant sa poignée
    « Réussi » (ce qu'xflow exécute vraiment) —, le déployer, le lancer, voir son exécution réussie ET le document que son étape a
    écrit au nom d'alice ; le rouvrir (le graphe revient tel qu'il a été tracé, positions comprises), le modifier, le supprimer."""
    run = _scenario(host, "e2e/automations.e2e.mjs", permissions=XFLOW_GRANTS)
    assert run.returncode == 0, f"scénario des automatisations en échec :\n{run.stdout}\n{run.stderr}"


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"platform": True, "plugins": ["mailer"], "auth_grants": {"alice": GRANTS + XFLOW_GRANTS}}], indirect=True)
def test_a_plugin_s_own_nodes_and_events_are_used_in_the_automation_editor(host, tmp_path):
    """La section `xflow:` d'un plugin dans Chromium, face au vrai xflow : son événement « E-mail reçu » choisi comme déclencheur, son
    nœud « Envoyer un e-mail » posé de la palette et réglé par SON formulaire (le destinataire pris de l'événement, le message citant le
    client qu'une étape précédente a créé), un second nœud reprenant le RÉSULTAT du premier ; déployé, puis un e-mail reçu par la route
    du plugin fait tourner le flux : le client existe et les deux e-mails sont partis."""
    run = _scenario(host, "e2e/plugin-nodes.e2e.mjs", permissions=XFLOW_GRANTS, MAILER_OUTBOX=str(tmp_path / "app" / "mailer" / "outbox.jsonl"))
    assert run.returncode == 0, f"scénario des nœuds de plugin en échec :\n{run.stdout}\n{run.stderr}"


PAIE = [f"paie:salarie:{a}" for a in ("read", "write", "delete")]


@pytest.mark.skipif(os.environ.get("XCORE_DOCTYPE_SKIP_E2E") == "1", reason="XCORE_DOCTYPE_SKIP_E2E=1")
@pytest.mark.parametrize("host", [{"plugins": ["paie"]}], indirect=True)
def test_a_reserved_field_is_absent_from_the_desk_of_who_may_not_read_it(host):
    """Les champs réservés dans Chromium (fixture `paie`) : la même fiche pour la responsable, qui a les droits du salaire, et pour le
    commis, qui lit et écrit la fiche sans eux. Pour lui ni champ, ni colonne, ni valeur ; l'échelon se lit sans se saisir ; et quand il
    enregistre depuis le Desk, le salaire et les primes qu'il ne voit pas restent en base."""
    reserved = ["paie:salarie:salary_read", "paie:salarie:salary_write", "paie:salarie:grade_write"]
    run = _scenario(host, "e2e/field-access.e2e.mjs", permissions=PAIE + reserved, others={"carl": PAIE})
    assert run.returncode == 0, f"scénario des champs réservés en échec :\n{run.stdout}\n{run.stderr}"
