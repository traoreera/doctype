"""`xcore-doctype install | doctor | check | path` : poser le plugin dans une instance xcore et la vérifier."""

from __future__ import annotations

from importlib import metadata

import pytest
import yaml

from xcore_doctype import (
    __version__,
    cli,
    platform_plugins_dir,
    plugin_dir,
    public_paths,
)
from xcore_doctype.cli import diagnose, install, main

GOOD_MAIN = "app = FastAPI()\nxcore.setup(app)\n"
BAD_MAIN = "app = FastAPI()\n"  # ce que génère `xcli init`


def instance(tmp_path, *, db="sqlite+aio", main_py=GOOD_MAIN, tenancy=None, strict=False, directory="./app", isolate=None,
             claim="tenant_id", public=True):
    """Une instance xcore comme `xcli init` la génère, avec ce qu'il faut changer pour chaque cas. Tenancy activée : le claim et les
    chemins publics que xcore ≥ 2.11.2 exige (D32), sauf `claim=None` / `public=False`."""
    config = {
        "app": {"plugin_prefix": "/app"},
        "plugins": {"directory": directory, "strict_trusted": strict},
        "services": {"databases": {"default": {"type": db, "url": "sqlite+aiosqlite:///./xcore.db"}},
                     "extensions": {"pubsub": {"module": "xcore_doctype.ext.pubsub.service:PubSubClient", "config": {"provider": "memory"}}}},
    }
    if tenancy is not None:
        config["tenancy"] = {"enabled": tenancy, **({"isolate_db": isolate} if isolate is not None else {})}
        if tenancy:
            config["tenancy"].update({"tenant_claim": claim} if claim else {})
            config["tenancy"].update({"public_paths": public_paths()} if public else {})
    (tmp_path / "integration.yaml").write_text(yaml.safe_dump(config))
    (tmp_path / "main.py").write_text(main_py)
    (tmp_path / "app").mkdir(exist_ok=True)
    return tmp_path


def levels(findings):
    return {(f.level, f.message.split(" ")[0]) for f in findings}


def errors(findings):
    return [f.message for f in findings if f.level == "error"]


def warns(findings):
    return [f.message for f in findings if f.level == "warn"]


class TestPackaging:
    def test_the_package_ships_a_complete_plugin_folder(self):
        d = plugin_dir()
        assert (d / "plugin.yaml").is_file() and (d / "src" / "main.py").is_file()
        manifest = yaml.safe_load((d / "plugin.yaml").read_text())
        assert manifest["name"] == "xcore-doctype" and manifest["entry_point"] == "src/main.py"
        assert manifest["execution_mode"] == "trusted"

    def test_the_shipped_manifest_loads_no_desk_extension(self):
        """D28 : une extension du Desk est du code de CONFIANCE exécuté dans la page de chaque utilisateur. Le manifeste livré n'en
        charge AUCUNE ; c'est l'opérateur qui en nomme dans SA copie. `["*"]` y avait été laissé par un essai : le test de livraison
        (`config.json` sans extension) échouait, mais seulement là, après la construction d'un wheel. Ce test le dit tout de suite."""
        desk = yaml.safe_load((plugin_dir() / "plugin.yaml").read_text())["doctype"]["desk"]
        assert desk.get("extensions") in (None, [])
        assert not desk.get("developer_mode")  # l'autre outil fermé par défaut

    def test_the_manifest_version_follows_the_package_version(self):
        """Une version qui diverge ferait croire à `install` que le manifeste installé est périmé."""
        assert yaml.safe_load((plugin_dir() / "plugin.yaml").read_text())["version"] == metadata.version("xcore-doctype")

    def test_the_xcore_plugins_entry_point_leads_to_that_folder(self):
        (ep,) = [e for e in metadata.entry_points(group="xcore.plugins") if e.name == "xcore-doctype"]
        assert ep.load()() == plugin_dir()

    def test_the_console_script_is_declared(self):
        scripts = {e.name: e.value for e in metadata.entry_points(group="console_scripts")}
        assert scripts["xcore-doctype"] == "xcore_doctype.cli:main"

    def test_the_shipped_manifest_has_no_operator_doctypes_dir_by_default(self):
        assert yaml.safe_load((plugin_dir() / "plugin.yaml").read_text())["doctype"]["doctypes_dirs"] == []

    def test_pyproject_lists_the_built_desk_so_a_git_checkout_still_ships_it(self):
        """`dist/` est dans .gitignore : sans `include`, Poetry l'écarte d'un dépôt git (mesuré : 0 fichier du Desk dans le wheel, 24 avec)."""
        import tomllib
        from pathlib import Path

        config = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())
        includes = config["tool"]["poetry"]["include"]
        assert {"path": "src/xcore_doctype/ui/dist", "format": ["sdist", "wheel"]} in includes

    def test_the_built_desk_is_inside_the_package(self):
        assert (plugin_dir().parent / "ui" / "dist" / "index.html").is_file(), "pnpm build n'a pas été lancé"


class TestInstall:
    def test_it_lays_the_plugin_folder_down(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        findings = install(root / "app")
        manifest = root / "app" / "xcore-doctype" / "plugin.yaml"
        laid, shipped = manifest.read_text().splitlines(), (plugin_dir() / "plugin.yaml").read_text().splitlines()  # tenancy active : le paquet tel quel…
        assert [(a, b) for a, b in zip(laid, shipped, strict=True) if a != b] == [  # …et la sauvegarde de nuit, que le dépôt garde en commentaire
            ('  nightly_backup: { at: "02:30", keep: 7 }', '  # nightly_backup: { at: "02:30", keep: 7, copy_to: /mnt/sauvegarde, alert_email: ops@exemple.fr }')]
        assert (root / "app" / "xcore-doctype" / "src" / "main.py").read_text() == (plugin_dir() / "src" / "main.py").read_text()
        assert not errors(findings)

    def test_the_system_plugin_is_laid_down_whole_and_only_a_yaml_the_package_dropped_goes_away(self, tmp_path):
        from xcore_doctype import system_plugin_dir

        root = instance(tmp_path, tenancy=True)
        sysdir = root / "app" / "system"
        mine = sysdir / "doctypes" / "company_settings.yaml"  # posé par l'opérateur : jamais retiré, seulement signalé
        mine.parent.mkdir(parents=True)
        mine.write_text("schema_version: 1\n")
        install(root / "app")
        src = system_plugin_dir()
        for rel in ("doctypes/system_settings.yaml", "doctypes/notification_rule.yaml", "doctypes/notification_rule_recipient.yaml", "workspaces/system.yaml"):
            assert (sysdir / rel).read_text() == (src / rel).read_text(), rel
        assert mine.exists()
        # Une version suivante du paquet ne livre plus `ancien.yaml` : l'install précédente l'avait posé, celle-ci le retire et le dit.
        old = sysdir / "doctypes" / "ancien.yaml"
        old.write_text("schema_version: 1\n")
        (sysdir / ".shipped").write_text((sysdir / ".shipped").read_text() + "doctypes/ancien.yaml\n")
        findings = install(root / "app")
        assert not old.exists() and mine.exists()
        said = [f.message for f in findings]
        assert any("ancien.yaml" in m and "retiré" in m for m in said)
        assert any("company_settings.yaml" in m and f.level == "warn" for f, m in zip(findings, said))

    def test_a_fresh_xcli_instance_gets_every_pitfall_named(self, tmp_path):
        root = instance(tmp_path, db="sqlite", main_py=BAD_MAIN)  # tenancy absente : désactivée
        findings = install(root / "app")
        text = "\n".join(errors(findings))
        assert "adaptateur SYNCHRONE" in text and "sqlite+aio" in text
        assert "xcore.setup(app)" in text and "tenant_middleware_missing" in text
        assert len(errors(findings)) == 2

    def test_the_database_xcore_really_uses_is_the_one_judged(self, tmp_path):
        """Une vraie installation : la base s'appelle `db`, de type `sqlasync`. Elle marche, et le diagnostic la disait « absente »."""
        root = instance(tmp_path)
        config = yaml.safe_load((root / "integration.yaml").read_text())
        url = "sqlite+aiosqlite:///db.sqlite3"
        for bases, wrong in (({"db": {"type": "sqlasync", "url": url}}, None), ({"autre": {"type": "sqlite"}, "db": {"type": "sqlite+aio", "url": url}}, None),
                             ({"principale": {"type": "sqlite"}, "default": {"type": "sqlite+aio"}}, "principale")):
            config["services"]["databases"] = bases  # l'ordre compte : sans `db`, xcore prend la première
            (root / "integration.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
            said = [m for m in errors(install(root / "app")) if "adaptateur" in m]
            assert ([f"databases.{wrong}.type" in m for m in said] == [True]) if wrong else not said

    def test_a_disabled_tenancy_turns_the_binding_off_in_the_installed_manifest(self, tmp_path):
        root = instance(tmp_path, tenancy=None)
        install(root / "app")
        manifest = yaml.safe_load((root / "app" / "xcore-doctype" / "plugin.yaml").read_text())
        assert manifest["doctype"]["enforce_tenant_binding"] is False
        assert (plugin_dir() / "plugin.yaml").read_text().count("enforce_tenant_binding: true") == 1  # le paquet, lui, reste fermé

    def test_an_enabled_tenancy_keeps_the_binding(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        assert yaml.safe_load((root / "app" / "xcore-doctype" / "plugin.yaml").read_text())["doctype"]["enforce_tenant_binding"] is True

    def test_tenancy_can_be_forced(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app", tenancy="off")
        assert yaml.safe_load((root / "app" / "xcore-doctype" / "plugin.yaml").read_text())["doctype"]["enforce_tenant_binding"] is False

    def test_without_a_config_it_installs_and_says_it_could_not_check(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # le repli est ./integration.yaml : on ne veut pas celui du dépôt
        (tmp_path / "app").mkdir()
        findings = install(tmp_path / "app")
        assert any("aucun integration.yaml" in m for m in warns(findings))
        assert (tmp_path / "app" / "xcore-doctype" / "plugin.yaml").is_file()
        # Sans configuration lisible, le défaut est le sûr : le tenant reste lié à l'identité.
        assert yaml.safe_load((tmp_path / "app" / "xcore-doctype" / "plugin.yaml").read_text())["doctype"]["enforce_tenant_binding"] is True

    def test_running_it_again_keeps_the_operators_settings_but_refreshes_the_shim(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        manifest = root / "app" / "xcore-doctype" / "plugin.yaml"
        edited = manifest.read_text().replace("timezone: UTC", "timezone: Europe/Paris")
        manifest.write_text(edited)
        shim = root / "app" / "xcore-doctype" / "src" / "main.py"
        shim.write_text("# périmé\n")
        findings = install(root / "app")
        assert manifest.read_text() == edited and "conservés" in " ".join(f.message for f in findings)
        assert shim.read_text() == (plugin_dir() / "src" / "main.py").read_text()

    def test_force_rewrites_the_manifest(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        manifest = root / "app" / "xcore-doctype" / "plugin.yaml"
        manifest.write_text(manifest.read_text().replace("timezone: UTC", "timezone: Europe/Paris"))
        install(root / "app", force=True)
        assert "timezone: UTC" in manifest.read_text()

    def test_an_older_installed_manifest_is_flagged(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        manifest = root / "app" / "xcore-doctype" / "plugin.yaml"
        manifest.write_text(manifest.read_text().replace(f"version: {__version__}", "version: 0.0.1", 1))
        assert any("version 0.0.1" in m for m in warns(install(root / "app")))


class TestDiagnose:
    def test_a_correct_instance_has_no_error_and_no_warning(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        (root / "app" / "auth").mkdir()  # le plugin d'authentification attendu par le Desk (`app/auth` / xauth)
        findings = diagnose(root / "integration.yaml", root / "app")
        assert not errors(findings) and not warns(findings)

    def test_a_desk_without_an_authentication_plugin_is_flagged(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        assert any("plugin d'authentification" in m for m in warns(diagnose(root / "integration.yaml", root / "app")))

    def test_tenancy_off_with_a_strict_binding_is_an_error(self, tmp_path):
        root = instance(tmp_path, tenancy=None)
        install(root / "app", tenancy="on")  # l'opérateur a forcé le lien alors qu'xcore n'a pas de tenancy
        assert any("claim de tenant que rien ne fournit" in m for m in errors(diagnose(root / "integration.yaml", root / "app")))

    def test_tenancy_on_with_a_loose_binding_is_a_warning(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        install(root / "app", tenancy="off")
        assert any("non authentifié" in m for m in warns(diagnose(root / "integration.yaml", root / "app")))

    def test_strict_trusted_asks_for_a_signature(self, tmp_path):
        root = instance(tmp_path, tenancy=True, strict=True)
        install(root / "app")
        (msg,) = [m for m in warns(diagnose(root / "integration.yaml", root / "app")) if m.startswith("plugins.strict_trusted")]
        assert "xcli plugin security sign" in msg and str(root / "app" / "xcore-doctype") in msg

    def test_the_absent_strict_trusted_key_means_strict(self, tmp_path):
        root = instance(tmp_path, tenancy=True)
        config = yaml.safe_load((root / "integration.yaml").read_text())
        del config["plugins"]["strict_trusted"]
        (root / "integration.yaml").write_text(yaml.safe_dump(config))
        install(root / "app")
        assert any(m.startswith("plugins.strict_trusted") for m in warns(diagnose(root / "integration.yaml", root / "app")))

    def test_isolate_db_is_flagged(self, tmp_path):
        root = instance(tmp_path, tenancy=True, isolate=True)
        install(root / "app")
        assert any("isolate_db" in m for m in warns(diagnose(root / "integration.yaml", root / "app")))

    def test_a_plugin_installed_where_xcore_does_not_look_is_flagged(self, tmp_path):
        root = instance(tmp_path, tenancy=True, directory="./plugins")
        install(root / "app")
        assert any("xcore ne le verra pas" in m for m in warns(diagnose(root / "integration.yaml", root / "app")))

    def test_xcore_2_11_needs_the_engine_s_tenant_claim(self, tmp_path):
        """D32 : sans `tenancy.tenant_claim: tenant_id`, xcore cherche `tenant` et refuse chaque jeton du moteur (403)."""
        root = instance(tmp_path, tenancy=True, claim=None)
        install(root / "app")
        (msg,) = [m for m in errors(diagnose(root / "integration.yaml", root / "app")) if m.startswith("tenancy.tenant_claim")]
        assert "tenant_claim_required" in msg and "tenancy.tenant_claim: tenant_id" in msg

    def test_xcore_2_11_needs_the_engine_s_public_paths(self, tmp_path):
        """D32 : sans eux, xcore répond 401 au Desk (chargé AVANT la connexion) et aux URL signées des fichiers."""
        root = instance(tmp_path, tenancy=True, public=False)
        install(root / "app")
        (msg,) = [m for m in errors(diagnose(root / "integration.yaml", root / "app")) if m.startswith("tenancy.public_paths")]
        assert all(p in msg for p in public_paths())

    def test_an_xcore_older_than_the_stack_s_version_is_an_error(self, tmp_path, monkeypatch):
        root = instance(tmp_path, tenancy=True)
        install(root / "app")
        monkeypatch.setattr(cli, "_xcore_version", lambda: (2, 9, 1))
        assert any("xcore 2.9.1 installé" in m and "D32" in m for m in errors(diagnose(root / "integration.yaml", root / "app")))

    def test_without_tenancy_xcore_2_11_asks_nothing_more(self, tmp_path):
        """Tenancy désactivée : xcore n'exige aucune identité, donc ni claim ni chemins publics."""
        root = instance(tmp_path, tenancy=None)
        install(root / "app")
        assert not [m for m in errors(diagnose(root / "integration.yaml", root / "app")) if m.startswith("tenancy.")]

    def test_an_unreadable_config_is_an_error_not_a_crash(self, tmp_path):
        (tmp_path / "integration.yaml").write_text("services: [unclosed")
        assert any("illisible" in m for m in errors(diagnose(tmp_path / "integration.yaml")))


class TestCommandLine:
    def test_install_prints_what_it_did_and_exits_zero(self, tmp_path, capsys):
        root = instance(tmp_path, db="sqlite", main_py=BAD_MAIN)
        assert main(["install", str(root / "app")]) == 0
        out = capsys.readouterr().out
        assert "✔" in out and "✖" in out and "2 point(s) à corriger" in out

    def test_doctor_exit_code_follows_the_errors(self, tmp_path, capsys):
        root = instance(tmp_path, db="sqlite", main_py=BAD_MAIN)
        install(root / "app")
        assert main(["doctor", "--config", str(root / "integration.yaml"), "--plugins-dir", str(root / "app")]) == 1
        fixed = instance(tmp_path, tenancy=None)
        assert main(["doctor", "--config", str(fixed / "integration.yaml"), "--plugins-dir", str(fixed / "app")]) == 0

    def test_doctor_without_a_config_is_an_error(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        assert main(["doctor"]) == 2
        assert "introuvable" in capsys.readouterr().err

    def test_path_prints_the_packaged_folder(self, capsys):
        assert main(["path"]) == 0
        assert capsys.readouterr().out.strip() == str(plugin_dir())

    def test_version(self, capsys):
        with pytest.raises(SystemExit) as e:
            main(["--version"])
        assert e.value.code == 0 and __version__ in capsys.readouterr().out

    def test_a_command_is_required(self):
        with pytest.raises(SystemExit) as e:
            main([])
        assert e.value.code == 2


class TestCheck:
    def write(self, d, **docs):
        d.mkdir(parents=True, exist_ok=True)
        for name, doc in docs.items():
            (d / f"{name}.yaml").write_text(yaml.safe_dump(doc))
        return d

    def dt(self, name, module="sales", **extra):
        return {"schema_version": 1, "name": name, "module": module, "fields": [{"fieldname": "x", "fieldtype": "Text"}], **extra}

    def test_a_valid_folder_lists_doctypes_grants_and_hooks(self, tmp_path, capsys):
        d = self.write(tmp_path / "d", a=self.dt("Order", hooks={"validate": ["sales.check"]}))
        assert main(["check", str(d), "--owner", "sales"]) == 0
        out = capsys.readouterr().out
        assert "1 DocType(s) valides" in out and "Order" in out
        assert "sales:order:read" in out and "sales.check" in out

    def test_the_sample_plugins_are_valid(self, capsys):
        from tests.support import FIXTURES

        # La chaîne des dépendances du dépôt : `sales` cite l'article de `stock`, qui situe ses entrepôts dans le
        # référentiel de `geo`. Sans `--with`, la cible de Link du plugin examiné est inconnue.
        sales, stock = str(FIXTURES / "sales" / "doctypes"), str(FIXTURES / "stock" / "doctypes")
        geo, crm = str(FIXTURES / "geo" / "doctypes"), str(FIXTURES / "crm" / "doctypes")
        assert main(["check", sales, "--owner", "sales"]) == 1
        assert "Item" in capsys.readouterr().err
        assert main(["check", sales, "--owner", "sales", "--with", stock]) == 0
        out = capsys.readouterr().out
        assert "sales.invoice_totals" in out and "4 DocType(s) valides" in out and "Stock Entry" not in out  # les dépendances ne sont pas listées
        assert "espace(s) de travail valides : sales" in out  # l'espace du plugin se valide avec ses DocTypes
        assert main(["check", stock, "--owner", "stock"]) == 1
        assert "Warehouse.pays: DocType cible inconnu 'Pays'" in capsys.readouterr().err
        assert main(["check", stock, "--owner", "stock", "--with", geo]) == 0
        out = capsys.readouterr().out
        assert "stock.post_entry" in out and "stock:stock_entry:submit" in out and "stock:stock_entry:cancel" in out
        # Le référentiel ne dépend de personne, et sa LECTURE n'est pas un grant (`@authenticated`) : rien à déclarer.
        assert main(["check", geo, "--owner", "geo"]) == 0
        out = capsys.readouterr().out
        assert "geo:pays:write" in out and "geo:pays:read" not in out
        # `crm` le réutilise : un champ Link et deux `fetch_from` vers un DocType d'un autre plugin.
        assert main(["check", crm, "--owner", "crm", "--with", geo]) == 0
        assert "crm:lead:read" in capsys.readouterr().out

    def test_the_owner_rule_is_applied(self, tmp_path, capsys):
        d = self.write(tmp_path / "d", a=self.dt("Order", module="stock"))
        assert main(["check", str(d), "--owner", "sales"]) == 1
        assert "`module` doit être 'sales'" in capsys.readouterr().err

    def test_without_an_owner_any_module_goes(self, tmp_path):
        assert main(["check", str(self.write(tmp_path / "d", a=self.dt("Order", module="stock")))]) == 0

    def test_a_broken_link_is_reported(self, tmp_path, capsys):
        link = self.dt("Order", fields=[{"fieldname": "c", "fieldtype": "Link", "options": "Nope"}])
        assert main(["check", str(self.write(tmp_path / "d", a=link))]) == 1
        assert "DocType cible inconnu 'Nope'" in capsys.readouterr().err

    def test_a_missing_folder_is_reported(self, tmp_path, capsys):
        assert main(["check", str(tmp_path / "nope")]) == 1
        assert "introuvable" in capsys.readouterr().err


class TestCheckPluginExtensions:
    """`check --owner` valide aussi ce que le plugin apporte À CÔTÉ de ses DocTypes (process/extensions.md, D26-D28)."""

    def plugin(self, tmp_path, *, extends=None, spaces=None, desk=None):
        home = tmp_path / "crm"
        TestCheck.write(self, home / "doctypes", lead=TestCheck.dt(self, "Lead", module="crm"))
        if extends is not None:
            TestCheck.write(self, home / "extends", **extends)
        if spaces is not None:
            TestCheck.write(self, home / "workspaces", **spaces)
        if desk is not None:
            (home / "desk").mkdir()
            for name, text in desk.items():
                (home / "desk" / name).write_text(text)
        stock = TestCheck.write(self, tmp_path / "stock", item=TestCheck.dt(self, "Item", module="stock"))
        return home / "doctypes", stock

    def test_extensions_contributions_and_desk_are_validated_and_listed(self, tmp_path, capsys):
        ext = {"schema_version": 1, "doctype": "Item", "fields": [{"fieldname": "crm_lead", "fieldtype": "Link", "options": "Lead"}],
               "hooks": {"before_save": ["crm.tag_item"]}}
        contribution = {"schema_version": 1, "contributes_to": "stock", "blocks": [{"type": "shortcut", "doctype": "Lead"}]}
        doctypes, stock = self.plugin(tmp_path, extends={"item": ext}, spaces={"stock": contribution},
                                      desk={"index.js": "export default { name: 'crm', apiVersion: 1, setup() {} }"})
        assert main(["check", str(doctypes), "--owner", "crm", "--with", str(stock)]) == 0
        out = capsys.readouterr().out
        assert "extension(s) de DocType valides (1)" in out and "Item" in out and "+1 champ(s), 1 hook(s)" in out
        assert "contribution(s) à l'espace d'un autre module : stock" in out
        assert "extension du Desk : desk/index.js" in out
        assert "crm.tag_item" in out  # un hook d'extension est aussi à enregistrer

    @pytest.mark.parametrize(
        "kind, payload, fragment",
        [
            ("extends", {"item": {"schema_version": 1, "doctype": "Item", "fields": [{"fieldname": "lead", "fieldtype": "Text"}]}}, "commence par 'crm_'"),
            ("extends", {"item": {"schema_version": 1, "doctype": "Ghost", "fields": [{"fieldname": "crm_x", "fieldtype": "Text"}]}}, "inconnu"),
            ("spaces", {"s": {"schema_version": 1, "contributes_to": "ghost", "blocks": [{"type": "shortcut", "doctype": "Lead"}]}}, "module inconnu"),
            ("desk", {"main.js": "export default {}"}, "index.js"),
        ],
    )
    def test_a_bad_neighbour_fails_the_check(self, tmp_path, capsys, kind, payload, fragment):
        doctypes, stock = self.plugin(tmp_path, **{kind: payload})
        assert main(["check", str(doctypes), "--owner", "crm", "--with", str(stock)]) == 1
        assert fragment in capsys.readouterr().err


class TestNewDeskExtension:
    def test_it_lays_a_loadable_extension_that_check_accepts(self, tmp_path, capsys):
        home = tmp_path / "crm"
        TestCheck.write(TestCheck(), home / "doctypes", lead={"schema_version": 1, "name": "Lead", "module": "crm",
                                                             "fields": [{"fieldname": "x", "fieldtype": "Text"}]})
        assert main(["new-desk-extension", str(home), "--label", "Relation client"]) == 0
        index = (home / "desk" / "index.js").read_text()
        assert "name: 'crm'" in index and "'/x/crm/home'" in index and "Relation client" in index
        assert "__PLUGIN__" not in index and "__LABEL__" not in index
        assert "__PLUGIN__" not in (home / "desk" / "README.md").read_text()
        assert "load_desk" in capsys.readouterr().out
        assert main(["check", str(home / "doctypes"), "--owner", "crm"]) == 0
        assert "extension du Desk : desk/index.js" in capsys.readouterr().out

    def test_it_never_overwrites_without_force_and_checks_the_name(self, tmp_path, capsys):
        home = tmp_path / "crm"
        assert main(["new-desk-extension", str(home)]) == 0
        (home / "desk" / "index.js").write_text("// mon travail")
        assert main(["new-desk-extension", str(home)]) == 1
        assert "déjà" in capsys.readouterr().err
        assert (home / "desk" / "index.js").read_text() == "// mon travail"
        assert main(["new-desk-extension", str(home), "--force"]) == 0
        assert main(["new-desk-extension", str(tmp_path / "My-Plugin")]) == 1
        assert "minuscules" in capsys.readouterr().err


class TestReviewOfTheTools:
    """Ce que la revue a trouvé dans `check` et `new-desk-extension` (process/extensions.md)."""

    def test_a_label_with_quotes_backslashes_or_newlines_stays_valid_javascript(self, tmp_path):
        import json
        import shutil
        import subprocess

        home = tmp_path / "crm"
        label = "L'équipe \\ « ventes » \" `${x}`"
        assert main(["new-desk-extension", str(home), "--label", label]) == 0
        index = (home / "desk" / "index.js").read_text()
        assert f"const LABEL = {json.dumps(label, ensure_ascii=False)}" in index
        node = shutil.which("node")
        if node:  # le module se compile : sinon le Desk l'écarterait au démarrage
            check = subprocess.run([node, "--input-type=module", "--check"], input=index, capture_output=True, text=True)
            assert check.returncode == 0, check.stderr
        assert main(["new-desk-extension", str(tmp_path / "x"), "--label", "a\nb"]) == 1

    def test_the_name_comes_from_plugin_yaml_not_from_a_symlink_target(self, tmp_path):
        real = tmp_path / "plugins" / "sales-v2"
        real.mkdir(parents=True)
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "sales").symlink_to(real)
        assert main(["new-desk-extension", str(tmp_path / "app" / "sales")]) == 0  # le dossier tel qu'on l'a nommé
        assert "name: 'sales'" in (real / "desk" / "index.js").read_text()
        named = tmp_path / "folder"
        named.mkdir()
        (named / "plugin.yaml").write_text("name: crm\nversion: 0.1.0\n")
        assert main(["new-desk-extension", str(named)]) == 0
        assert "name: 'crm'" in (named / "desk" / "index.js").read_text()

    def test_the_readme_is_not_overwritten_either(self, tmp_path, capsys):
        home = tmp_path / "crm"
        (home / "desk").mkdir(parents=True)
        (home / "desk" / "README.md").write_text("mes notes")
        assert main(["new-desk-extension", str(home)]) == 1
        assert (home / "desk" / "README.md").read_text() == "mes notes" and not (home / "desk" / "index.js").exists()

    def test_check_run_inside_the_doctypes_folder_still_sees_the_neighbours(self, tmp_path, capsys, monkeypatch):
        home = tmp_path / "crm"
        TestCheck.write(TestCheck(), home / "doctypes", lead={"schema_version": 1, "name": "Lead", "module": "crm",
                                                             "fields": [{"fieldname": "x", "fieldtype": "Text"}]})
        (home / "desk").mkdir()
        (home / "desk" / "main.js").write_text("export default {}")  # pas d'index.js : doit être signalé
        monkeypatch.chdir(home / "doctypes")
        assert main(["check", ".", "--owner", "crm"]) == 1
        assert "index.js" in capsys.readouterr().err

    def test_extensions_load_before_workspaces_like_the_plugin_does(self, tmp_path, capsys):
        home = tmp_path / "crm"
        TestCheck.write(TestCheck(), home / "doctypes", lead={"schema_version": 1, "name": "Lead", "module": "crm",
                                                             "fields": [{"fieldname": "x", "fieldtype": "Text"}]})
        TestCheck.write(TestCheck(), home / "extends", item={"schema_version": 1, "doctype": "Item",
                                                            "fields": [{"fieldname": "crm_tag", "fieldtype": "Select", "options": ["a", "b"]}]})
        # Un chiffre de l'espace de stock filtré sur le champ que l'extension ajoute : il n'existe que si extends/ est chargé AVANT.
        TestCheck.write(TestCheck(), home / "workspaces", stock={"schema_version": 1, "contributes_to": "stock", "blocks": [
            {"type": "number_card", "label": "Tagués", "doctype": "Item", "filters": {"crm_tag": "a"}}]})
        stock = TestCheck.write(TestCheck(), tmp_path / "stock", item=TestCheck.dt(TestCheck(), "Item", module="stock"))
        assert main(["check", str(home / "doctypes"), "--owner", "crm", "--with", str(stock)]) == 0, capsys.readouterr().err


# ── Les plugins de la plateforme (xlicense, xpulse) ──────────────────────────────────────────────


def test_install_lays_the_platform_plugins_and_keeps_their_manifests(tmp_path):
    """Leur code suit le paquet (réécrit, et ce que le paquet ne livre plus est retiré) ; leur manifeste est la copie de l'opérateur."""
    from xcore_doctype import PLATFORM_PLUGINS
    from xcore_doctype.cli import install

    app = tmp_path / "app"
    install(app)
    for name in PLATFORM_PLUGINS:
        assert (app / name / "plugin.yaml").is_file() and (app / name / "src" / "main.py").is_file()
        assert not list((app / name).rglob("__pycache__"))
    assert (app / "xflow" / "migrations" / "env.py").is_file()  # sa chaîne Alembic voyage avec lui (elle ne dépend plus de `app/xflows`)
    manifest = app / "xlicense" / "plugin.yaml"
    manifest.write_text(manifest.read_text() + "\n# réglé par l'opérateur\n")
    stale = app / "xlicense" / "src" / "ancien.py"
    stale.write_text("x = 1\n")
    record = app / "xlicense" / ".shipped"
    record.write_text(record.read_text() + "src/ancien.py\n")  # comme si une install précédente l'avait posé
    (app / "xlicense" / "src" / "main.py").write_text("cassé")
    install(app)
    assert "# réglé par l'opérateur" in manifest.read_text()  # gardé
    assert "class Plugin" in (app / "xlicense" / "src" / "main.py").read_text()  # le code, lui, est rétabli
    assert not stale.exists()  # le paquet ne le livre plus
    install(app, force=True)
    assert "# réglé par l'opérateur" not in manifest.read_text()


def test_diagnose_warns_when_the_installed_xpulse_names_no_caller(tmp_path):
    """Un xpulse installé avant le 5 nov. (manifeste gardé) n'a pas `allowed_callers` : xcore refuse alors tout `xpulse.publish` d'un module."""
    from xcore_doctype.cli import diagnose

    (tmp_path / "app" / "xpulse").mkdir(parents=True)
    (tmp_path / "integration.yaml").write_text("plugins:\n  directory: ./app\n", encoding="utf-8")
    pulse = tmp_path / "app" / "xpulse" / "plugin.yaml"

    def said(text: str) -> bool:
        pulse.write_text(text, encoding="utf-8")
        return any("allowed_callers" in f.message for f in diagnose(tmp_path / "integration.yaml", tmp_path / "app"))

    assert said("name: xpulse\n")
    assert not said('name: xpulse\nallowed_callers: ["*"]\n')
    shipped = (platform_plugins_dir() / "xpulse" / "plugin.yaml").read_text(encoding="utf-8")
    assert not said(shipped)  # ce que le paquet livre est bon


def _host_with_xpulse(tmp_path, pulse: str, auth: str) -> list[str]:
    """Les avertissements sur un hôte dont les manifestes de xpulse et d'`auth` ont été gardés ; aucun n'est réécrit."""
    from xcore_doctype.cli import diagnose

    (tmp_path / "integration.yaml").write_text("plugins:\n  directory: ./app\n", encoding="utf-8")
    kept = {"xpulse": pulse, "auth": auth}
    for name, text in kept.items():
        (tmp_path / "app" / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "app" / name / "plugin.yaml").write_text(text, encoding="utf-8")
    found = [f.message for f in diagnose(tmp_path / "integration.yaml", tmp_path / "app") if f.level == "warn"]
    assert all((tmp_path / "app" / name / "plugin.yaml").read_text(encoding="utf-8") == text for name, text in kept.items())
    return found


def test_diagnose_warns_when_the_installed_xpulse_gives_its_grants_to_no_role(tmp_path):
    """Un manifeste gardé d'avant ne donne les droits d'organisation à personne : son propriétaire reçoit 403 sans explication."""
    shipped = (platform_plugins_dir() / "xpulse" / "plugin.yaml").read_text(encoding="utf-8")
    auth = 'allowed_callers: ["*"]\n'
    assert not any("default_roles" in m for m in _host_with_xpulse(tmp_path, shipped, auth))
    before = shipped.replace("      default_roles: [tenant_admin]\n", "")
    [said] = [m for m in _host_with_xpulse(tmp_path, before, auth) if "default_roles: [tenant_admin]" in m]
    assert "xpulse:tenant:publish ni xpulse:tenant:broadcast" in said
    one = shipped.replace("      default_roles: [tenant_admin]\n", "", 1)
    [said] = [m for m in _host_with_xpulse(tmp_path, one, auth) if "default_roles: [tenant_admin]" in m]
    assert "tenant:publish" in said and "tenant:broadcast" not in said


def test_diagnose_warns_when_auth_does_not_let_xpulse_read_the_directory(tmp_path):
    shipped = (platform_plugins_dir() / "xpulse" / "plugin.yaml").read_text(encoding="utf-8")

    def said(auth: str) -> bool:
        return any("upgrade" in m and "503" in m for m in _host_with_xpulse(tmp_path, shipped, auth))

    assert said("name: auth\n") and said('allowed_callers: ["xcore-doctype", "iam"]\n')
    assert not said('allowed_callers: ["xcore-doctype", "xpulse"]\n') and not said('allowed_callers: ["*"]\n')
