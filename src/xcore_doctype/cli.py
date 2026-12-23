"""Ligne de commande `xcore-doctype` : installer le plugin dans une instance xcore, la vérifier, valider des DocTypes.

xcore ne découvre aujourd'hui que des DOSSIERS de plugins (`plugins.directory`) : un `pip install` seul ne suffit donc pas, il faut
poser le dossier du plugin (manifeste + shim) dans l'instance. C'est ce que fait `install`, en lisant au passage la configuration
de l'instance pour signaler ce qui empêcherait le plugin de répondre (adaptateur SQLite synchrone, `xcore.setup(app)` absent,
tenancy désactivée). Voir process/phase4.md.

    xcore-doctype install ./app            # dépose ./app/xcore-doctype/ et vérifie ./integration.yaml
    xcore-doctype upgrade ./app            # après `pip install -U` : sauvegarde l'instance, la met à jour, complète ses manifestes, vérifie
    xcore-doctype backup ./app             # copie toute l'instance dans ./sauvegardes/<date>
    xcore-doctype rollback <dossier> --yes # y revient (serveur arrêté)
    xcore-doctype doctor                   # revérifie une instance déjà installée
    xcore-doctype check tests/support/plugins/sales/doctypes --owner sales --with tests/support/plugins/stock/doctypes   # valide un dossier (CI d'un plugin métier),
                                                                                                                     # ses espaces, ses extensions (extends/) et son extension du Desk (desk/)
    xcore-doctype new-desk-extension ./app/sales   # pose ./app/sales/desk/ : une extension du Desk prête à charger (D28)
    xcore-doctype path                     # dossier du plugin dans le paquet (pour `xcli plugin local link`)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from . import PLATFORM_PLUGINS, __version__, platform_plugins_dir, plugin_dir, system_plugin_dir
from xcore_doctype.features import i18n_check
from xcore_doctype.features.instance import manifests, snapshot
from xcore_doctype.features.instance.findings import Finding, InstanceError, load_yaml, main_database
from xcore_doctype.features.translations import LANGUAGE_RE
from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.core.registry import DocTypeRegistry

PLUGIN_NAME = "xcore-doctype"
SYSTEM_PLUGIN_NAME = "system"
SYSTEM_YAML_DIRS = ("doctypes", "workspaces", "translations")  # ce que le plugin `system` livre en YAML (réécrit à chaque install)
SHIPPED_LIST = ".shipped"  # dans app/system : ce que la dernière install a posé (les seuls fichiers qu'une install suivante peut retirer)


# ── Lecture de la configuration de l'instance ─────────────────────────────────────────────────────


def find_config(plugins_dir: Path | None, explicit: Path | None) -> Path | None:
    """`--config`, sinon `integration.yaml` à côté du dossier des plugins (la disposition d'`xcli init`), sinon dans le répertoire courant."""
    if explicit is not None:
        return explicit
    candidates = [Path.cwd() / "integration.yaml"]
    if plugins_dir is not None:
        candidates.insert(0, plugins_dir.resolve().parent / "integration.yaml")
    return next((c for c in candidates if c.is_file()), None)


def host_tenancy_enabled(config: dict) -> bool:
    return bool((config.get("tenancy") or {}).get("enabled"))


# La version d'xcore retenue pour la pile (process/doctype.md D32) : la première qui lie le tenant au principal ET laisse nommer
# son claim (`tenancy.tenant_claim`) et déclarer les routes sans identité (`tenancy.public_paths`).
XCORE_MIN = (2, 11, 2)


def _xcore_version() -> tuple[int, ...] | None:
    """La version du PAQUET installé, pas `xcore.__version__` : celui-ci vaut encore 2.11.0 dans xcoreruntime 2.11.2 (D32)."""
    from importlib import metadata

    try:
        raw = metadata.version("xcoreruntime")
    except metadata.PackageNotFoundError:
        return None
    parts = re.findall(r"\d+", raw)[:3]
    return tuple(int(p) for p in parts) if parts else None


def tenancy_findings(tenancy: dict, engine_claim: str) -> list[Finding]:
    """Ce que la tenancy de l'hôte doit porter pour xcore ≥ 2.11.2, tenancy activée (D32) : le claim du MOTEUR, et ses chemins publics."""
    from xcore_doctype.features.mount import public_paths

    out: list[Finding] = []
    version = _xcore_version()
    if version is not None and version < XCORE_MIN:
        out.append(Finding("error", f"xcore {'.'.join(map(str, version))} installé : la pile exige xcore ≥ {'.'.join(map(str, XCORE_MIN))} "
                                    "(process/doctype.md D32). Mettez à jour xcoreruntime"))
        return out
    claim = tenancy.get("tenant_claim")
    if claim != engine_claim:
        out.append(Finding("error", f"tenancy.tenant_claim vaut « {claim or 'absent'} » : xcore cherchera alors "
                                    f"{'ce claim' if claim else '`tenant` puis `user.tenant`'} et refusera (403 tenant_claim_required) les "
                                    f"jetons du moteur, qui portent « {engine_claim} ». Mettez tenancy.tenant_claim: {engine_claim}"))
    declared = {str(p) for p in tenancy.get("public_paths") or ()}
    missing = [p for p in public_paths() if p not in declared]
    if missing:
        out.append(Finding("error", "tenancy.public_paths ne déclare pas " + ", ".join(missing) + " : xcore répondra 401 au Desk (il se charge "
                                    "avant la connexion) et aux URL signées des fichiers. Ajoutez-les (xcore_doctype.public_paths() les donne ; "
                                    "un Desk servi par mount_desk ajoute les siens : public_paths(desk=config))"))
    if not out:
        out.append(Finding("ok", f"tenancy prête pour xcore ≥ 2.11.2 (claim « {engine_claim} », chemins publics du moteur déclarés)"))
    return out


XPULSE_TENANT_GRANTS = ("xpulse:tenant:publish", "xpulse:tenant:broadcast")


def _allowed_callers(manifest: Mapping[str, Any]) -> list[str]:
    callers = manifest.get("allowed_callers")
    return [callers] if isinstance(callers, str) else [str(c) for c in callers or []]


def _xpulse_findings(app_dir: Path) -> list[Finding]:
    """Ce qu'un `plugin.yaml` gardé d'une version précédente ferme dans xpulse. On le dit, sans réécrire le fichier de l'opérateur."""
    pulse, auth = app_dir / "xpulse" / "plugin.yaml", app_dir / "auth" / "plugin.yaml"
    if not pulse.is_file():
        return []
    try:
        manifest = load_yaml(pulse)
    except (OSError, ValueError, yaml.YAMLError):
        manifest = {}
    out = []
    if not _allowed_callers(manifest):  # avant le 5 nov. ; xcore répond alors `ipc_denied` à tout module (docs/guide.md §3.7)
        out.append(Finding("warn", f"{pulse} n'a pas d'allowed_callers : xcore refusera (ipc_denied) les appels des modules à xpulse.publish "
                                   "et xpulse.broadcast. `xcore-doctype upgrade` l'ajoute (allowed_callers: [\"*\"])"))
    rbac = manifest.get("rbac")
    grants = rbac.get("grants") if isinstance(rbac, dict) else None
    given = {g.get("name") for g in grants or [] if isinstance(g, dict) and g.get("default_roles")}
    if missing := [g for g in XPULSE_TENANT_GRANTS if g not in given]:  # avant le 22 déc. : aucun rôle ne portait ces droits
        out.append(Finding("warn", f"{pulse} ne donne {' ni '.join(missing)} à aucun rôle : le propriétaire d'une organisation ne peut pas y "
                                   "envoyer de message en direct (403). `xcore-doctype upgrade` l'ajoute (default_roles: [tenant_admin])"))
    if auth.is_file():
        try:
            callers = _allowed_callers(load_yaml(auth))
        except (OSError, ValueError, yaml.YAMLError):
            return out  # illisible : xcore le dira lui-même au démarrage
        if "*" not in callers and "xpulse" not in callers:
            out.append(Finding("warn", f"{auth} ne nomme pas xpulse dans allowed_callers : un message en direct à un membre répondra 503, faute "
                                       "de pouvoir vérifier qu'il est de l'organisation. `xcore-doctype upgrade` l'ajoute"))
    return out


def _bus_findings(config: dict, app_dir: Path) -> list[Finding]:
    """Le temps réel : sans bus il est muet, et un bus en mémoire ne traverse pas d'un processus à l'autre. Les deux se taisent à l'écran."""
    if not (app_dir / "xpulse").is_dir():
        return []
    bus = ((config.get("services") or {}).get("extensions") or {}).get("pubsub")
    if not isinstance(bus, dict):
        return [Finding("warn", "services.extensions.pubsub est absent : ni alerte en direct, ni écran qui suit. `xcore-doctype upgrade` l'ajoute")]
    workers = [((home or {}).get("server") or {}).get("workers") for home in (config, config.get("app"))]
    if (bus.get("config") or {}).get("provider") == "memory" and any(isinstance(n, int) and n > 1 for n in workers):
        return [Finding("warn", "le temps réel est en mémoire alors que le serveur a plusieurs processus : la moitié des alertes n'arriverait pas. Mettez "
                                "services.extensions.pubsub.config : provider: redis, redis: { url: … }")]
    return []


def diagnose(config_path: Path, plugins_dir: Path | None = None) -> list[Finding]:
    """Ce qui, dans l'instance, empêcherait xcore-doctype de fonctionner (CLAUDE.md : « xcore integration facts »)."""
    try:
        config = load_yaml(config_path)
    except (OSError, ValueError, yaml.YAMLError) as e:
        return [Finding("error", f"{config_path} illisible : {e}")]
    out: list[Finding] = []
    here = config_path.parent

    key, base = main_database(config)
    db_type = str(base.get("type", ""))
    if not db_type.endswith("+aio") and db_type != "sqlasync":
        fixed = f"{db_type}+aio" if db_type else "sqlite+aio"
        out.append(Finding("error", f"services.databases.{key}.type est « {db_type or 'absent'} » (adaptateur SYNCHRONE) : "
                                    f"xcore-doctype exige un adaptateur asynchrone, mettez « {fixed} »"))
    else:
        out.append(Finding("ok", f"base asynchrone ({db_type})"))

    main = here / "main.py"
    if main.is_file():
        if re.search(r"\.setup\(\s*app\s*\)", main.read_text(encoding="utf-8")):
            out.append(Finding("ok", "main.py appelle xcore.setup(app)"))
        else:
            out.append(Finding("error", f"{main.name} n'appelle pas xcore.setup(app) : sans lui, TenantMiddleware n'est pas installé et "
                                        "toute requête répond 500 `tenant_middleware_missing`. Ajoutez `xcore.setup(app)` après `app = FastAPI(...)`"))
    else:
        out.append(Finding("warn", f"{main} introuvable : je ne peux pas vérifier l'appel à xcore.setup(app)"))

    tenancy = config.get("tenancy") or {}
    if tenancy.get("isolate_db"):
        out.append(Finding("warn", "tenancy.isolate_db est vrai : mettez-le à false, l'isolation d'xcore-doctype est la colonne tenant_id "
                                   "(le search_path d'xcore ne s'applique pas de façon cohérente à ses routes HTTP)"))

    if (config.get("plugins") or {}).get("strict_trusted", True):
        target = (plugins_dir or Path(str((config.get("plugins") or {}).get("directory") or "./app"))) / PLUGIN_NAME
        out.append(Finding("warn", f"plugins.strict_trusted est actif : xcore refusera ce plugin non signé. Signez-le : "
                                   f"xcli plugin security sign {target}  (ou mettez strict_trusted à false en développement)"))

    if plugins_dir is not None:
        configured = (config.get("plugins") or {}).get("directory")
        if configured and (here / str(configured)).resolve() != plugins_dir.resolve():
            out.append(Finding("warn", f"plugins.directory est « {configured} » mais le plugin est installé dans {plugins_dir} : xcore ne le verra pas"))

    # Le manifeste installé doit s'accorder avec la tenancy de l'instance (process/doctype.md D17).
    app_dir = plugins_dir or here / str((config.get("plugins") or {}).get("directory") or "./app")
    manifest = app_dir / PLUGIN_NAME / "plugin.yaml"
    desk_login: str | None = None
    if manifest.is_file():
        try:
            manifest_data = load_yaml(manifest)
            binding = (manifest_data.get("doctype") or {}).get("enforce_tenant_binding", True)
            desk = (manifest_data.get("doctype") or {}).get("desk") or {}
            desk_login = desk.get("login_url") if isinstance(desk, dict) else None
            if isinstance(desk, dict) and desk.get("extensions") == []:
                # L'ancienne valeur LIVRÉE (avant le 4 nov.) : un manifeste installé est gardé, il fermerait donc toutes les extensions
                # alors que le défaut les sert désormais. On le dit plutôt que de réécrire le fichier de l'opérateur.
                out.append(Finding("warn", "doctype.desk.extensions vaut [] dans le manifeste installé : AUCUNE extension du Desk n'est servie. "
                                           "C'était l'ancien défaut ; retirez la ligne pour servir celle de chaque plugin qui en déclare une"))
        except (OSError, ValueError, yaml.YAMLError) as e:
            out.append(Finding("error", f"{manifest} illisible : {e}"))
        else:
            on = host_tenancy_enabled(config)
            if on and not binding:
                out.append(Finding("warn", "tenancy activée dans xcore mais doctype.enforce_tenant_binding est false : le tenant demandé "
                                           "(en-tête X-Tenant-ID, non authentifié) ne serait plus lié à l'identité. Remettez-le à true"))
            elif not on and binding:
                out.append(Finding("error", "tenancy désactivée dans xcore mais doctype.enforce_tenant_binding est true : le moteur exige un "
                                            "claim de tenant que rien ne fournit. Mettez doctype.enforce_tenant_binding à false dans le manifeste installé"))
            else:
                out.append(Finding("ok", f"tenancy cohérente (xcore : {'activée' if on else 'désactivée'}, enforce_tenant_binding : {str(binding).lower()})"))
            if on:
                engine_claim = str((manifest_data.get("doctype") or {}).get("tenant_claim") or "tenant_id")
                out.extend(tenancy_findings(tenancy, engine_claim))

    out.extend(_xpulse_findings(app_dir))
    out.extend(_bus_findings(config, app_dir))

    # Le Desk se connecte à un plugin d'authentification : sans lui, l'adresse de connexion répond 404. On ne peut pas deviner le rôle d'un
    # plugin arbitraire ; on signale l'absence du nom conventionnel `auth` (xauth, `app/auth`) quand le Desk attend une connexion.
    if desk_login is not None and not (app_dir / "auth").is_dir():
        out.append(Finding("warn", f"aucun plugin d'authentification (« auth », c'est-à-dire xauth) dans {app_dir} : l'adresse de connexion du "
                                   f"Desk ({desk_login}) répondra 404. Installez/activez `app/auth`, ou mettez doctype.desk.login_url à null (jeton collé)"))
    elif desk_login is not None:
        out.append(Finding("ok", "plugin d'authentification « auth » présent pour la connexion du Desk"))
    return out


# ── install ───────────────────────────────────────────────────────────────────────────────────────


def _packaged_manifest() -> str:
    return (plugin_dir() / "plugin.yaml").read_text(encoding="utf-8")


def _with_binding(manifest: str, bind: bool) -> str:
    line = r"^(\s*enforce_tenant_binding:\s*)(true|false)(.*)$"
    if bind:
        return manifest
    return re.sub(line, r"\1false # tenancy.enabled est false dans xcore (voir `xcore-doctype doctor`)", manifest, count=1, flags=re.M)


def install(plugins_dir: Path, *, config: Path | None = None, force: bool = False, tenancy: str = "auto") -> list[Finding]:
    """Dépose `<plugins_dir>/xcore-doctype/{plugin.yaml, src/main.py}` et vérifie l'instance. Retourne ce qu'il a fait et trouvé."""
    return [*_lay(plugins_dir, config=config, force=force, tenancy=tenancy), *_verdict(plugins_dir, config)]


def _verdict(plugins_dir: Path, config: Path | None) -> list[Finding]:
    config_path = find_config(plugins_dir, config)
    if config_path is None:
        return [Finding("warn", "aucun integration.yaml trouvé (--config) : je n'ai pas pu vérifier l'instance")]
    return diagnose(config_path, plugins_dir)


def upgrade(plugins_dir: Path, *, config: Path | None = None, backup: bool = True, to: Path | None = None) -> tuple[Path | None, list[Finding]]:
    """Met l'instance à la version du paquet : la sauvegarde, repose les plugins, complète les manifestes, vérifie (process/mise-a-jour.md).

    Si la sauvegarde échoue, rien n'est changé (`InstanceError`). Rend le dossier de la sauvegarde et tout ce qui a été fait ou trouvé."""
    config_path = find_config(plugins_dir, config)
    if config_path is None:
        raise InstanceError("integration.yaml introuvable (--config) : je ne sais pas quelle instance mettre à jour")
    if not (plugins_dir / PLUGIN_NAME / "plugin.yaml").is_file():
        raise InstanceError(f"xcore-doctype n'est pas installé dans {plugins_dir} : lancez d'abord `xcore-doctype install {plugins_dir}`")
    saved, out = snapshot.take(plugins_dir, config_path, to) if backup else (None, [Finding("warn", "mise à jour SANS sauvegarde (--no-backup)")])
    out += _lay(plugins_dir, config=config, following=True)
    out += manifests.complete(plugins_dir, config_path)
    return saved, [*out, *_verdict(plugins_dir, config)]


def _lay(plugins_dir: Path, *, config: Path | None = None, force: bool = False, tenancy: str = "auto", following: bool = False) -> list[Finding]:
    """Pose le moteur, `system` et les plugins de la plateforme. `following` : les manifestes gardés vont être complétés, ne pas en parler ici."""
    out: list[Finding] = []
    dest = plugins_dir / PLUGIN_NAME
    src = plugin_dir()
    config_path = find_config(plugins_dir, config)

    bind = True
    if tenancy == "off":
        bind = False
    elif tenancy == "auto" and config_path is not None:
        try:
            bind = host_tenancy_enabled(load_yaml(config_path))
        except (OSError, ValueError, yaml.YAMLError):
            bind = True  # configuration illisible : le défaut sûr, `diagnose` le dira

    (dest / "src").mkdir(parents=True, exist_ok=True)
    # Le shim ne contient aucun état : on le réécrit toujours, il suit la version installée du paquet.
    shutil.copyfile(src / "src" / "main.py", dest / "src" / "main.py")
    out.append(Finding("ok", f"{dest / 'src' / 'main.py'} écrit (shim : il charge xcore_doctype {__version__})"))

    manifest = dest / "plugin.yaml"
    wanted = _with_binding(_packaged_manifest(), bind)
    if not manifest.exists() or force:
        manifest.write_text(manifests.with_offers(wanted), encoding="utf-8")
        out.append(Finding("ok", f"{manifest} {'réécrit' if force else 'créé'} : c'est ICI que se règle le bloc `doctype:` (DocTypes, fuseau, Desk…)"))
    elif not following:
        installed_version = (load_yaml(manifest).get("version") if manifest.is_file() else None)
        if str(installed_version) != __version__:
            out.append(Finding("warn", f"{manifest} est en version {installed_version}, le paquet est en {__version__} : "
                                       f"`xcore-doctype upgrade {plugins_dir}` le complète en gardant vos réglages"))
        else:
            out.append(Finding("ok", f"{manifest} existe déjà : vos réglages sont conservés (--force pour repartir du manifeste du paquet)"))

    # Le plugin `system` (réglages globaux) : ses fichiers appartiennent au paquet, pas à l'opérateur : on les réécrit toujours.
    sys_dest = plugins_dir / SYSTEM_PLUGIN_NAME
    sys_src = system_plugin_dir()
    shipped = ["plugin.yaml", "src/main.py"] + [f"{d}/{p.name}" for d in SYSTEM_YAML_DIRS for p in sorted((sys_src / d).glob("*.yaml"))]
    for rel in shipped:
        (sys_dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sys_src / rel, sys_dest / rel)
    # Un YAML que le paquet livrait et ne livre plus (renommé, retiré) ne doit pas rester chargé. On ne retire QUE ceux-là, d'après la liste
    # que l'install précédente a laissée (`.shipped`) : un fichier que l'opérateur a posé lui-même reste, et on le lui signale.
    record = sys_dest / SHIPPED_LIST
    before = set(record.read_text(encoding="utf-8").split()) if record.is_file() else set()
    for rel in sorted(before - set(shipped)):
        target = sys_dest / rel
        if rel.split("/")[0] in SYSTEM_YAML_DIRS and target.is_file():
            target.unlink()
            out.append(Finding("ok", f"{target} retiré : le paquet ne le livre plus"))
    for d in SYSTEM_YAML_DIRS:
        for extra in sorted((sys_dest / d).glob("*.yaml")) if (sys_dest / d).is_dir() else []:
            if f"{d}/{extra.name}" not in shipped:
                out.append(Finding("warn", f"{extra} n'est pas livré par le paquet : il est gardé, mais un réglage à vous a sa place dans votre propre plugin"))
    record.write_text("\n".join(shipped) + "\n", encoding="utf-8")
    out.append(Finding("ok", f"{sys_dest} écrit (plugin `system` : Paramètres > Général, règles de notification de l'organisation)"))

    for name in PLATFORM_PLUGINS:
        out.extend(_lay_platform_plugin(platform_plugins_dir() / name, plugins_dir / name, force=force))

    manifests.note(plugins_dir)
    return out


def _lay_platform_plugin(src: Path, dest: Path, *, force: bool) -> list[Finding]:
    """Un plugin de la plateforme (xlicense, xpulse) : son CODE appartient au paquet et suit sa version (réécrit à chaque install, et un
    fichier que l'install précédente avait posé et que le paquet ne livre plus est retiré, d'après `.shipped`) ; son `plugin.yaml` est la
    copie de l'opérateur (blocage 402, routes exclues, canaux…) : gardé, sauf `--force` ou s'il n'existe pas encore."""
    out: list[Finding] = []
    files = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    shipped = [f for f in files if f != "plugin.yaml"]
    for rel in shipped:
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, dest / rel)
    record = dest / SHIPPED_LIST
    before = set(record.read_text(encoding="utf-8").split()) if record.is_file() else set()
    for rel in sorted(before - set(shipped)):
        if (dest / rel).is_file():
            (dest / rel).unlink()
            out.append(Finding("ok", f"{dest / rel} retiré : le paquet ne le livre plus"))
    record.write_text("\n".join(shipped) + "\n", encoding="utf-8")
    manifest = dest / "plugin.yaml"
    if not manifest.exists() or force:
        shutil.copyfile(src / "plugin.yaml", manifest)
        out.append(Finding("ok", f"{dest} écrit (plugin de plateforme `{src.name}` ; son manifeste {'réécrit' if force else 'créé'})"))
    else:
        out.append(Finding("ok", f"{dest} : code mis à jour, manifeste conservé (--force pour repartir de celui du paquet)"))
    return out


# ── check ─────────────────────────────────────────────────────────────────────────────────────────


def check(directories: Sequence[Path], owner: str | None, needs: Sequence[Path] = ()) -> tuple[list[str], list[Finding]]:
    """Charge des dossiers de DocTypes comme le ferait le plugin ; retourne un résumé et les problèmes.

    `needs` : les dossiers des plugins dont celui-ci dépend (`requires:`). Leurs DocTypes servent de cibles aux champs Link du dossier
    vérifié (le plugin `sales` cite l'article du plugin `stock`), aux extensions (`extends/`) et aux contributions d'espace, sans être
    eux-mêmes contrôlés ni listés.

    Avec `--owner`, les dossiers FRÈRES de celui des DocTypes sont validés comme le plugin les chargerait (process/extensions.md) :
    `workspaces/` (espace et contributions `contributes_to`), `extends/` (champs et hooks ajoutés aux DocTypes d'un autre plugin, D26)
    et `desk/` (extension JavaScript du Desk, D28 : point d'entrée, taille).
    """
    registry = DocTypeRegistry()
    lines: list[str] = []
    extended: list[str] = []
    desk_version: str | None = None
    try:
        for d in needs:
            registry.load_dir(d)
        provided = set(registry.names())
        for d in directories:
            registry.load_dir(d, owner=owner)
        mine = sorted(set(registry.names()) - provided)
        registry.validate_links(mine)
        # Les dossiers frères de celui des DocTypes (`resolve` : `check .` lancé DANS doctypes/ les trouve aussi), dans l'ordre où le
        # plugin les charge : extensions d'abord (un bloc d'espace peut mesurer un champ qu'elles ajoutent), puis espaces, puis Desk.
        home = Path(directories[0]).resolve().parent if directories and owner else None
        if home is not None and (home / "extends").is_dir():
            extended = registry.load_extensions(home / "extends", owner=owner)
        spaces = home / "workspaces" if home is not None else None
        loaded_spaces = registry.load_workspaces(spaces, owner=owner) if spaces is not None and spaces.is_dir() and owner else []
        if home is not None and (home / "desk").is_dir():
            desk = DeskExtensions(["*"])
            desk.register(owner, home / "desk")
            desk_version = desk.get(owner).version  # type: ignore[union-attr]  # autorisée : `*`
    except InvalidDefinition as e:
        return [], [Finding("error", str(e))]
    hooks: set[str] = set()
    grants_cited: set[str] = set()
    for name in mine:
        d = registry.get(name).definition
        hooks.update(r for r in d.hooks.all_refs() if not r.startswith("action:"))
        grants_cited.update(d.grant_specs())
        if d.istable:
            kind = "enfant (lignes)"
        else:
            if d.source:
                kind = f"source {d.source}"
            elif d.series:
                kind = f"série {d.series.key(datetime.now())}"
            elif d.naming == "owner":
                kind = "nom = utilisateur"
            elif d.naming == "prompt":
                kind = "nom saisi"
            elif hasattr(d.naming, "template"):
                kind = f"nom composé {d.naming.template}"
            elif not isinstance(d.naming, str):
                kind = f"nom = champ {d.naming.field}"  # NamingField (la série a été traitée plus haut)
            else:
                kind = "nom aléatoire"
        lines.append(f"  {name:<22} module={d.module or '-':<10} {len(d.fields):>2} champs  {kind}")
    ext_lines = []
    for target in extended:
        mine_ext = next(x for x in registry.extensions_of(target) if x["plugin"] == owner)
        hooks.update(r for r in mine_ext["hooks"] if not r.startswith("action:"))
        ext_lines.append(f"  {target:<22} +{len(mine_ext['fields'])} champ(s), {len(mine_ext['hooks'])} hook(s)")
    grants = sorted(grants_cited)
    summary = [f"{len(mine)} DocType(s) valides :", *lines]
    spaces_own = [n for n in loaded_spaces if not n.startswith("+")]
    contributions = [n[1:] for n in loaded_spaces if n.startswith("+")]
    if spaces_own:
        summary.append(f"espace(s) de travail valides : {', '.join(spaces_own)}")
    if contributions:
        summary.append(f"contribution(s) à l'espace d'un autre module : {', '.join(contributions)}")
    if extended:
        summary += [f"extension(s) de DocType valides ({len(extended)}) :", *ext_lines]
    if desk_version is not None:
        summary.append(f"extension du Desk : desk/index.js (version {desk_version}) — l'opérateur doit l'autoriser (doctype.desk.extensions)")
    summary.append(f"grants cités ({len(grants)}) : {', '.join(grants) or 'aucun'}")
    if hooks:
        summary.append(f"hooks de confiance à enregistrer ({len(hooks)}) : {', '.join(sorted(hooks))}")
    return summary, []


# ── new-desk-extension ────────────────────────────────────────────────────────────────────────────

DESK_TEMPLATE = Path(__file__).resolve().parent / "desk_template"


def _plugin_name(plugin_home: Path) -> str:
    """Le nom du plugin : celui de son `plugin.yaml` (la vérité pour xcore), sinon le nom du dossier tel qu'on l'a nommé (pas la cible
    d'un lien symbolique : `app/sales` lié vers `…/plugins/sales-v2` reste `sales`)."""
    manifest = plugin_home / "plugin.yaml"
    if manifest.is_file():
        try:
            data = load_yaml(manifest)
        except (OSError, ValueError, yaml.YAMLError):
            data = {}
        if isinstance(data.get("name"), str):
            return data["name"]
    return plugin_home.absolute().name


def new_desk_extension(plugin_home: Path, name: str | None = None, *, label: str | None = None, force: bool = False) -> list[Finding]:
    """Pose `<plugin>/desk/` (index.js + README.md) à partir du modèle : une extension du Desk qui se charge telle quelle (process/extensions.md)."""
    name = name or _plugin_name(plugin_home)
    if not re.fullmatch(r"[a-z0-9_]+", name):
        return [Finding("error", f"nom de plugin {name!r} : une extension du Desk se nomme comme son plugin, en minuscules, chiffres et `_` (--name)")]
    label = label or name.replace("_", " ").capitalize()
    if not 0 < len(label) <= 80 or re.search(r"[\x00-\x1f\x7f]", label):
        return [Finding("error", "--label : 1 à 80 caractères, sans caractère de contrôle")]
    target = plugin_home / "desk"
    sources = sorted(p for p in DESK_TEMPLATE.iterdir() if p.is_file())
    taken = [target / s.name for s in sources if (target / s.name).exists()]
    if taken and not force:
        return [Finding("error", f"{', '.join(str(t) for t in taken)} existe(nt) déjà (--force pour remplacer)")]
    target.mkdir(parents=True, exist_ok=True)
    for source in sources:
        text = source.read_text(encoding="utf-8")
        if source.suffix == ".js":
            # Le libellé devient une chaîne JavaScript ÉCHAPPÉE (guillemets, barres obliques inverses, retours à la ligne) : jamais collé tel quel.
            text = text.replace("'__LABEL__'", json.dumps(label, ensure_ascii=False))
        text = text.replace("__PLUGIN__", name).replace("__LABEL__", label)
        (target / source.name).write_text(text, encoding="utf-8")
    return [
        Finding("ok", f"extension du Desk posée dans {target}"),
        Finding("warn", "à faire : dans le on_load du plugin, self.get_service(\"doctype_registry\").load_desk(self.ctx.name, <dossier>/desk)"),
        Finding("warn", f"à faire : l'opérateur l'autorise dans le manifeste d'xcore-doctype : doctype.desk.extensions: [{name}]"),
    ]


# ── Ligne de commande ─────────────────────────────────────────────────────────────────────────────


def _i18n(homes: Sequence[Path], lang: str, catalogs: Sequence[Path], *, as_stub: bool, sources: Sequence[Path] = ()) -> int:
    absent = [str(d) for d in (*homes, *catalogs) if not d.is_dir()] + [str(p) for p in sources if not p.exists()]
    if absent or not LANGUAGE_RE.fullmatch(lang):
        print(f"✖ dossier(s) introuvable(s) : {', '.join(absent)}" if absent else f"✖ langue illisible : {lang!r} (deux lettres : fr, en)", file=sys.stderr)
        return 2
    try:
        if sources:
            places = i18n_check.missing_errors(sources, lang, [*(h / "translations" for h in homes), *catalogs])
            found = {path: [t if as_stub else f"{line}: {t}" for t, line in lost.items()] for path, lost in places.items()}
        else:
            found = i18n_check.missing(homes, lang, catalogs)
    except InvalidDefinition as e:
        print(f"✖ {e}", file=sys.stderr)
        return 2
    everything = list(dict.fromkeys(t for texts in found.values() for t in texts))
    if as_stub:
        print(i18n_check.stub(everything, errors=bool(sources)) if everything else "", end="")
    else:
        for home, texts in found.items():
            print(f"{home} : {len(texts)} texte(s) sans traduction en « {lang} »" if texts else f"{home} : complet en « {lang} »")
            for text in texts:
                print(f"  {text}")
    return 1 if everything else 0


def _instance(args: argparse.Namespace) -> int:
    """`backup`, `upgrade`, `rollback` : l'instance entière."""
    if args.command == "rollback":
        root = (find_config(None, args.config) or Path.cwd() / "integration.yaml").resolve().parent
        if not args.yes:
            raise InstanceError(f"ceci remplace la base, les réglages et les plugins de {root}. Arrêtez le serveur, puis relancez avec --yes")
        findings = snapshot.bring_back(args.snapshot, root)
        saved = None
    elif args.command == "backup":
        config = find_config(args.plugins_dir, args.config)
        if config is None:
            raise InstanceError("integration.yaml introuvable (--config)")
        saved, findings = snapshot.take(args.plugins_dir, config, args.to)
    else:
        saved, findings = upgrade(args.plugins_dir, config=args.config, backup=not args.no_backup, to=args.to)
    for f in findings:
        print(f)
    errors = [f for f in findings if f.level == "error"]
    if errors:
        print(f"\n{len(errors)} point(s) à corriger avant de relancer le serveur.")
    elif args.command == "upgrade":
        print(f"\nInstance à la version {__version__}. Relancez le serveur.")
    if saved is not None:
        print(f"Pour revenir en arrière, serveur arrêté : xcore-doctype rollback {saved} --yes")
    return 1 if errors else 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xcore-doctype", description="Installer et vérifier xcore-doctype dans une instance xcore.")
    ap.add_argument("--version", action="version", version=f"xcore-doctype {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("install", help="déposer le plugin dans le dossier des plugins d'une instance xcore et la vérifier")
    p.add_argument("plugins_dir", type=Path, help="plugins.directory de l'instance (ex. ./app)")
    p.add_argument("--config", type=Path, help="integration.yaml de l'instance (défaut : à côté du dossier des plugins)")
    p.add_argument("--force", action="store_true", help="réécrire plugin.yaml (écrase les réglages du bloc `doctype:`)")
    p.add_argument("--tenancy", choices=("auto", "on", "off"), default="auto",
                   help="lier le tenant à l'identité : auto lit la tenancy d'xcore dans integration.yaml (défaut), off la désactive")

    p = sub.add_parser("upgrade", help="après `pip install -U xcore-doctype` : sauvegarder l'instance, la mettre à jour, compléter ses manifestes, vérifier")
    p.add_argument("plugins_dir", type=Path, nargs="?", default=Path("app"), help="plugins.directory de l'instance (défaut : ./app)")
    p.add_argument("--config", type=Path, help="integration.yaml de l'instance (défaut : à côté du dossier des plugins)")
    p.add_argument("--to", type=Path, help="où ranger la sauvegarde (défaut : ./sauvegardes à côté d'integration.yaml)")
    p.add_argument("--no-backup", action="store_true", help="ne pas sauvegarder d'abord (une autre sauvegarde existe déjà)")

    p = sub.add_parser("backup", help="copier toute l'instance : bases, comptes, fichiers, réglages et plugins")
    p.add_argument("plugins_dir", type=Path, nargs="?", default=Path("app"), help="plugins.directory de l'instance (défaut : ./app)")
    p.add_argument("--config", type=Path, help="integration.yaml de l'instance (défaut : à côté du dossier des plugins)")
    p.add_argument("--to", type=Path, help="où la ranger (défaut : ./sauvegardes à côté d'integration.yaml)")

    p = sub.add_parser("rollback", help="revenir à une sauvegarde d'instance (serveur ARRÊTÉ) ; l'état actuel est gardé d'abord")
    p.add_argument("snapshot", type=Path, help="le dossier de la sauvegarde (sauvegardes/<date>)")
    p.add_argument("--config", type=Path, help="integration.yaml de l'instance (défaut : ./integration.yaml)")
    p.add_argument("--yes", action="store_true", help="le serveur est arrêté, remplacer l'état actuel")

    p = sub.add_parser("doctor", help="vérifier une instance où le plugin est déjà installé")
    p.add_argument("--config", type=Path, default=None, help="integration.yaml (défaut : ./integration.yaml)")
    p.add_argument("--plugins-dir", type=Path, default=None)

    p = sub.add_parser("check", help="valider des dossiers de DocTypes, et avec --owner les espaces, extensions et extension du Desk du plugin (CI d'un plugin métier)")
    p.add_argument("directories", type=Path, nargs="+")
    p.add_argument("--owner", help="nom du plugin propriétaire : impose `module: <ce nom>`, comme le fait le service doctype_registry")
    p.add_argument("--with", dest="needs", type=Path, action="append", default=[], metavar="DIR",
                   help="dossier de DocTypes d'un plugin dont celui-ci dépend (cibles des champs Link), répétable ; non contrôlé")

    p = sub.add_parser("new-desk-extension", help="poser <plugin>/desk/ : une extension du Desk prête à charger (process/extensions.md)")
    p.add_argument("plugin_home", type=Path, help="dossier du plugin (celui de son plugin.yaml)")
    p.add_argument("--name", help="nom du plugin (défaut : le nom du dossier)")
    p.add_argument("--label", help="libellé de sa page et de son lien (défaut : déduit du nom)")
    p.add_argument("--force", action="store_true", help="remplacer un desk/index.js existant")

    p = sub.add_parser("i18n", help="lister les textes d'un plugin sans traduction dans une langue (sort 1 s'il en manque : pour sa CI)")
    p.add_argument("plugin_homes", type=Path, nargs="+", help="dossiers de plugins (celui de leur plugin.yaml) : leurs catalogues se réunissent, comme sur un hôte")
    p.add_argument("--lang", required=True, help="la langue à vérifier (fr, en…)")
    p.add_argument("--with", dest="catalogs", type=Path, action="append", default=[], metavar="DIR", help="dossier de catalogues en plus, répétable")
    p.add_argument("--errors", type=Path, action="append", default=[], metavar="SRC",
                   help="vérifier plutôt les messages d'erreur de ce code Python (translations/errors/<langue>.yaml), répétable")
    p.add_argument("--stub", action="store_true", help="écrire sur la sortie un catalogue YAML à compléter, au lieu de la liste")

    sub.add_parser("path", help="afficher le dossier du plugin dans le paquet installé")

    args = ap.parse_args(argv)
    try:
        if args.command == "path":
            print(plugin_dir())
            return 0
        if args.command == "install":
            findings = install(args.plugins_dir, config=args.config, force=args.force, tenancy=args.tenancy)
            for f in findings:
                print(f)
            errors = [f for f in findings if f.level == "error"]
            print(f"\n{PLUGIN_NAME} installé dans {args.plugins_dir / PLUGIN_NAME}." + (f" {len(errors)} point(s) à corriger avant de lancer l'instance." if errors else ""))
            return 0
        if args.command in ("upgrade", "backup", "rollback"):
            return _instance(args)
        if args.command == "doctor":
            config = find_config(args.plugins_dir, args.config)
            if config is None:
                print("✖ integration.yaml introuvable (--config)", file=sys.stderr)
                return 2
            findings = diagnose(config, args.plugins_dir)
            for f in findings:
                print(f)
            return 1 if any(f.level == "error" for f in findings) else 0
        if args.command == "new-desk-extension":
            findings = new_desk_extension(args.plugin_home, args.name, label=args.label, force=args.force)
            for f in findings:
                print(f, file=sys.stderr if f.level == "error" else sys.stdout)
            return 1 if any(f.level == "error" for f in findings) else 0
        if args.command == "i18n":
            return _i18n(args.plugin_homes, args.lang, args.catalogs, as_stub=args.stub, sources=args.errors)
        if args.command == "check":
            summary, problems = check(args.directories, args.owner, args.needs)
            for line in summary:
                print(line)
            for f in problems:
                print(f, file=sys.stderr)
            return 1 if problems else 0
    except (OSError, InstanceError) as e:
        print(f"✖ {e}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
