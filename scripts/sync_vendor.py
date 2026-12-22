#!/usr/bin/env python3
"""Copie les sous-modules vendor/ dans l'arborescence embarquée du paquet.

Les dépôts amont restent autonomes ; les adaptations du monorepo (imports
`xcore_doctype.ext.*`, `requires` de l'hôte, `desk_url` de développement et les
fichiers propres à l'embarquement) sont appliquées ici, jamais poussées.
"""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"

# La borne d'xcore de la pile (process/doctype.md D32), posée sur CHAQUE plugin de plateforme livré, quelle que soit celle de
# l'amont (`>=2.0`, `>=2.9`, ou aucune : xcore prend alors `==` sa propre version, toujours vraie). `2.11.0` et non `2.11.2` :
# xcore compare la borne à son `__version__`, resté à 2.11.0 dans le paquet 2.11.2 ; l'exigence 2.11.2 passe par pyproject.
FRAMEWORK_VERSION = ">=2.11.0,<3.0.0"
_FRAMEWORK_LINE = re.compile(r"^framework_version:.*$", re.MULTILINE)
_VERSION_LINE = re.compile(r"^version:.*$", re.MULTILINE)


@dataclass(frozen=True)
class Module:
    name: str
    source: str
    target: str
    excludes: tuple[str, ...] = ()
    rewrites: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    overlay: str | None = None
    init: str | None = None


MODULES: tuple[Module, ...] = (
    Module(
        "pubsub",
        "pubsub",
        "src/xcore_doctype/ext/pubsub",
        excludes=(
            ".gitignore",
            "GEMINI.md",
            "INTEGRATION.md",
            "contributor.yaml",
            "requirements.txt",
            "service.yaml",
        ),
    ),
    Module(
        "xstorage",
        "xstorage",
        "src/xcore_doctype/ext/xstorage",
        rewrites={
            "main.py": (("extensions.xstorage", "xcore_doctype.ext.xstorage"),),
        },
        init="Extension xstorage (voir README.md).",
    ),
    Module(
        "xwebsocket",
        "xwebsocket",
        "src/xcore_doctype/ext/xwebsocket",
        excludes=(".gitignore", "requirements.txt"),
        rewrites={
            "service.yaml": (
                ("extensions.xwebsocket", "xcore_doctype.ext.xwebsocket"),
                (
                    "https://github.com/xcore-team/xwebsocket",
                    "https://github.com/traoreera/xcore",
                ),
            ),
            "INTEGRATION.md": (
                ("extensions.xwebsocket", "xcore_doctype.ext.xwebsocket"),
            ),
            "README.md": (
                ("extensions.xwebsocket", "xcore_doctype.ext.xwebsocket"),
            ),
        },
        init="Extension xwebsocket (voir README.md).",
    ),
    Module(
        "xpay",
        "xpay",
        "src/xcore_doctype/ext/xpay",
        init="Extension xpay (voir README.md).",
    ),
    Module(
        "xmailler",
        "xmailler",
        "extensions/xmailler",
        excludes=(".gitignore",),
        # Pièces jointes (traoreera/doctype#82) et réglages de la file de réessai que `main.py` lisait sans que `config.py` les
        # déclare : `config.py`, `main.py` et `smtp.py` remplacent ceux de l'amont jusqu'à ce qu'il les reprenne
        # (`tests/unit/test_mail_attachments.py` échoue dès que l'amont bouge sous cette adaptation).
        overlay="adaptations/xmailler",
    ),
    Module(
        "xflow",
        "xflow",
        "src/xcore_doctype/platform/xflow",
        excludes=(
            ".gitignore",
            "contributor.yaml",
            "plugin.sig",
            "pytest.ini",
            "src/runtime/Untitled-1.json",
        ),
        # `runtime/boundary.py` : ce qu'une étape n'a pas le droit d'appeler. Un flux s'écrit par organisation, xflow est de confiance chez
        # auth et xpulse : sans cette garde, le propriétaire d'une organisation lisait et modifiait les membres des autres. `engine.py` l'appelle au
        # seul point de passage des étapes, et `main.py` ne propose pas ces actions au catalogue.
        overlay="adaptations/xflow",
        rewrites={
            "plugin.yaml": (("requires: [auth]", "requires: [auth, xcore-doctype]"),),
            # Les attentes durables (process/automatisations.md) : une colonne pour l'heure de reprise, un état pour qui attend. Le moteur, le travailleur
            # et le dépôt sont des copies ADAPTÉES entières (`adaptations/xflow/src`) ; `test_xflow_waits.py` échoue si l'amont bouge dessous.
            "src/repositories/models.py": (
                (
                    "    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))\n"
                    "    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)\n"
                    "\n"
                    '    version: Mapped[Optional["FlowVersionRecord"]]',
                    "    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))\n"
                    "    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)\n"
                    "    resume_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)\n"
                    "    touched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)\n"
                    "\n"
                    '    version: Mapped[Optional["FlowVersionRecord"]]',
                ),
            ),
            "src/schemas/workflow.py": (
                ('    PAUSED    = "paused"\n', '    PAUSED    = "paused"\n    WAITING   = "waiting"  # une étape « attendre » : repris à `resume_at`\n'),
                ("    scheduled_job_id: Optional[str] = None\n", "    scheduled_job_id: Optional[str] = None\n    resume_at: Optional[datetime] = None\n"),
            ),
            # Au déploiement, pour que l'auteur du flux le sache tout de suite.
            "src/services/registry.py": (
                (
                    "from ..schemas.workflow import TriggerType, WorkflowDefinition\n",
                    "from ..runtime.boundary import definition_refusals\n"
                    "from ..schemas.workflow import TriggerType, WorkflowDefinition\n",
                ),
                (
                    "    async def register(self, tenant_id: str, definition: WorkflowDefinition) -> WorkflowDefinition:\n",
                    "    async def register(self, tenant_id: str, definition: WorkflowDefinition) -> WorkflowDefinition:\n"
                    "        if refusals := definition_refusals(definition.steps, tenant_id):\n"
                    '            raise ValueError(" ".join(refusals))\n',
                ),
            ),
            "docs/security.md": (
                (
                    "- `plugins.*` — appel de n'importe quel plugin\n",
                    "- `plugins.*` — appel des autres plugins, sauf l'infrastructure (voir « Isolation des plugins »)\n",
                ),
                (
                    "Le middleware d'authentification et les permissions XCore s'appliquent normalement.\n",
                    "Le middleware d'authentification et les permissions XCore s'appliquent normalement.\n"
                    "\n"
                    "Une étape `action` ne peut appeler ni `auth`, ni `xpulse`, ni `xlicense`, ni `xflow` (ils servent toutes les organisations et\n"
                    "croient leur appelant), ni passer un `tenant_id` autre que celui du run. Le refus est dit au déploiement et répété à l'exécution.\n"
                    "Pour prévenir quelqu'un : l'action `doc.notify` de `xcore-doctype`.\n",
                ),
            ),
        },
    ),
    Module(
        "xlicense",
        "xlicense",
        "src/xcore_doctype/platform/xlicense",
        excludes=(".gitignore", "plugin.sig"),
        rewrites={
            "plugin.yaml": (
                ("requires: [auth]", "requires: [xcore-doctype, auth]"),
                (
                    '  desk_url: ""',
                    '  desk_url: "http://localhost:8000/app/xcore-doctype/desk"',
                ),
            ),
            # Les modules GRATUITS ne tombent pas avec la licence : ils ne se vendent pas.
            # `free_codes()` existait déjà (repositories/license.py) sans être utilisé.
            "src/services/license.py": (
                (
                    '        all_licenses = await self._repo.get_all_by(tenant_id=tenant_id)\n'
                    '        if not all_licenses:\n'
                    '            return None\n',
                    '        all_licenses = await self._repo.get_all_by(tenant_id=tenant_id)\n'
                    '        if not all_licenses:\n'
                    '            # Pas de licence du tout : les modules GRATUITS restent utilisables\n'
                    '            # (ils ne se vendent pas). Un état « unknown » minimal, plutôt que None,\n'
                    '            # permet au middleware de les laisser passer ; la licence reste invalide.\n'
                    '            return {\n'
                    '                "state": "unknown",\n'
                    '                "modules": [],\n'
                    '                "features": {},\n'
                    '                "quotas": {},\n'
                    '                "active_licenses": [],\n'
                    '                "free_modules": await self._free_modules(),\n'
                    '            }\n',
                ),
                (
                    '                    if len(data.get("active_licenses", [])) <= 1:\n',
                    '                    if len(data.get("active_licenses", [])) <= 1 and "free_modules" in data:\n',
                ),
                (
                    '            data["active_licenses"] = []\n',
                    '            data["active_licenses"] = []\n'
                    '            data["free_modules"] = await self._free_modules()\n',
                ),
                (
                    '        data["quotas"] = quotas\n'
                    '        data["active_licenses"] = [\n',
                    '        data["quotas"] = quotas\n'
                    '        data["free_modules"] = await self._free_modules()\n'
                    '        data["active_licenses"] = [\n',
                ),
                (
                    '    async def _tenant_modules(self, tenant_id: str) -> list[str]:\n',
                    '    async def _free_modules(self) -> list[str]:\n'
                    '        """Les codes des modules GRATUITS du catalogue actif.\n'
                    '\n'
                    '        Le middleware les laisse passer même quand la licence de l\'organisation\n'
                    '        n\'est plus utilisable : un module offert ne tombe pas avec un abonnement\n'
                    '        impayé. La liste voyage avec l\'entitlement, donc dans le même cache.\n'
                    '        Un catalogue illisible (table pas encore migrée) ne casse rien : aucun\n'
                    '        module n\'est exempté et le gate reste entier.\n'
                    '        """\n'
                    '        from ..repositories.license import LicenseModuleRepository\n'
                    '\n'
                    '        try:\n'
                    '            return await LicenseModuleRepository(self._repo.session).free_codes()\n'
                    '        except Exception as exc:  # noqa: BLE001 - catalogue illisible : aucun exempté\n'
                    '            logger.warning("modules gratuits illisibles (%s) : aucun", exc)\n'
                    '            await self._repo.session.rollback()\n'
                    '            return []\n'
                    '\n'
                    '    async def _tenant_modules(self, tenant_id: str) -> list[str]:\n',
                ),
            ),
            "src/middleware.py": (
                (
                    '        license_exp = None\n',
                    '        license_exp = None\n'
                    '        free_modules: tuple[str, ...] = ()\n'
                    '        module = None\n'
                    '        is_free_module = False\n',
                ),
                (
                    '            license_data = results[0] if results else None\n'
                    '\n'
                    '            if license_data:\n',
                    '            license_data = results[0] if results else None\n'
                    '\n'
                    '            # Un module GRATUIT reste accessible même quand la licence de\n'
                    '            # l\'organisation n\'est plus utilisable : il ne se vend pas. La liste\n'
                    '            # vient de `get_active_license_for_tenant` ; absente, le gate entier.\n'
                    '            free_modules = tuple((license_data or {}).get("free_modules") or ())\n'
                    '            module = self._module_for_path(path)\n'
                    '            is_free_module = bool(module and module in free_modules)\n'
                    '\n'
                    '            if license_data:\n',
                ),
                (
                    '        if tenant_id and self._enforce and not is_valid:\n'
                    '            if self._requires_protection(path):\n',
                    '        if tenant_id and self._enforce and not is_valid:\n'
                    '            if self._requires_protection(path) and not is_free_module:\n',
                ),
                (
                    '            module = self._module_for_path(path)\n'
                    '            if module and not self._module_allowed(\n'
                    '                module, license_data.get("modules", [])\n'
                    '            ):\n'
                    '                return self._reject_module(module, tenant_id)\n',
                    '            if (\n'
                    '                module\n'
                    '                and not is_free_module\n'
                    '                and not self._module_allowed(module, license_data.get("modules", []))\n'
                    '            ):\n'
                    '                return self._reject_module(module, tenant_id)\n',
                ),
            ),
            "src/routes.py": (
                (
                    '                    "usable": everything or m.code in entitled,\n',
                    '                    # Un module GRATUIT est toujours utilisable : le middleware le laisse\n'
                    '                    # passer sans licence (voir services/license.py::_free_modules).\n'
                    '                    "usable": bool(m.free) or everything or m.code in entitled,\n',
                ),
            ),
            # Ses écrans sont écrits en français, ses options en anglais : un catalogue par langue (overlay `translations/`).
            "src/main.py": (
                (
                    '        registry.load_workspaces(me, BASE / "workspaces")\n',
                    '        registry.load_workspaces(me, BASE / "workspaces")\n'
                    '        registry.load_translations(me, BASE / "translations")\n',
                ),
            ),
            # Les shims racine de xcore_doctype ont été supprimés (refonte d'architecture) : les imports
            # de l'amont doivent viser les paquets canoniques, sinon `No module named 'xcore_doctype.context'`.
            "src/doctypes.py": (
                ("xcore_doctype.context", "xcore_doctype.security.context"),
                ("xcore_doctype.errors", "xcore_doctype.core.errors"),
                ("xcore_doctype.query", "xcore_doctype.store.query"),
                ("xcore_doctype.schema", "xcore_doctype.core.schema"),
                ("xcore_doctype.sources", "xcore_doctype.features.sources"),
            ),
        },
        overlay="adaptations/xlicense",
    ),
    Module(
        "xpulse",
        "xpulse",
        "src/xcore_doctype/platform/xpulse",
        excludes=(".gitignore", "GEMINI.md", "LICENSE", "plugin.sig"),
        overlay="adaptations/xpulse",
        rewrites={
            "src/utils.py": (
                ("extensions.extpubsub", "xcore_doctype.ext.pubsub"),
            ),
            "src/bridge/billing.py": (
                ("extensions.extpubsub", "xcore_doctype.ext.pubsub"),
            ),
            "src/bridge/handlers.py": (
                ("extensions.extpubsub", "xcore_doctype.ext.pubsub"),
            ),
            # Par IPC, un appel fait POUR une organisation ne diffuse que chez elle : la porte HTTP le refusait, celle-ci non.
            "src/bridge/ipc.py": (
                (
                    "from ..utils import InvalidChannel, validate_channels\n",
                    "from ..utils import InvalidChannel, validate_channels\nfrom .organisation import own_channels\n",
                ),
                (
                    "channels = validate_channels(self._normalize_channels(payload.channels))\n",
                    "channels = own_channels(validate_channels(self._normalize_channels(payload.channels)))\n",
                ),
            ),
            "src/routes/sse.py": (
                ("extensions.extpubsub", "xcore_doctype.ext.pubsub"),
                # Un membre s'adresse sur un canal PERSONNEL. Sans ce refus, `channels: ["tenant-<une autre>"]` (ou `system`) portait
                # le texte à tous les abonnés d'une autre organisation, que l'amont laissait passer.
                (
                    '        redis = require_pubsub(svc)\n'
                    '        parsed_channels = parse_channels(body.channels)\n'
                    '\n'
                    '        if caller is None:\n',
                    '        redis = require_pubsub(svc)\n'
                    '        parsed_channels = parse_channels(body.channels)\n'
                    '        if any(is_broadcast_channel(ch) for ch in parsed_channels):\n'
                    '            raise HTTPException(\n'
                    '                status_code=status.HTTP_403_FORBIDDEN,\n'
                    '                detail="Un canal de diffusion ne s\'adresse pas à un membre : /tenant/broadcast.",\n'
                    '            )\n'
                    '\n'
                    '        if caller is None:\n',
                ),
                # `xauth.users.list.tenant` rend `[{id, email}]`, pas des identifiants : la comparaison de l'amont refusait TOUT membre.
                # Et un annuaire qui refuse (`xpulse` absent d'`allowed_callers`) n'est pas « pas membre » : 503, avec la raison.
                (
                    '        users = (\n'
                    '            await caller("auth", "xauth.users.list.tenant", {"tenant_id": tenant_id})\n'
                    '        ).get("users", [])\n'
                    '        if body.user_id not in users:\n',
                    '        answer = await caller("auth", "xauth.users.list.tenant", {"tenant_id": tenant_id})\n'
                    '        if not isinstance(answer, dict) or answer.get("status", "ok") != "ok":\n'
                    '            logger.warning(\n'
                    '                "Publish tenant impossible : annuaire refusé (%s). `xpulse` est-il dans allowed_callers d\'auth ?",\n'
                    '                answer.get("code") if isinstance(answer, dict) else type(answer).__name__,\n'
                    '            )\n'
                    '            raise HTTPException(\n'
                    '                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,\n'
                    '                detail="Annuaire des membres indisponible.",\n'
                    '            )\n'
                    '        # Un membre désactivé ne reçoit plus rien d\'ici. `active` absent : un xauth qui ne le dit pas encore.\n'
                    '        members = {u.get("id") for u in answer.get("users") or [] if isinstance(u, dict) and u.get("active") is not False}\n'
                    '        if body.user_id not in members:\n',
                ),
            ),
            # Les grants d'organisation vont aussi à qui l'administre (`default_roles`) : ils n'allaient qu'à l'administrateur de la
            # PLATEFORME, et le propriétaire d'une organisation ne pouvait ni écrire à un membre ni diffuser chez lui.
            "plugin.yaml": (
                (
                    '    - name: xpulse:tenant:publish\n'
                    '      description: "Envoi d\'une notification a tout les utilisateurs"\n',
                    '    - name: xpulse:tenant:publish\n'
                    '      description: "Envoyer un message en direct à un membre de son organisation"\n'
                    '      default_roles: [tenant_admin]\n',
                ),
                (
                    '    - name: xpulse:tenant:broadcast\n'
                    '      description: "Envoi d\'une notification a tout les utilisateurs"\n',
                    '    - name: xpulse:tenant:broadcast\n'
                    '      description: "Envoyer un message en direct à toute son organisation"\n'
                    '      default_roles: [tenant_admin]\n',
                ),
            ),
        },
    ),
    Module(
        "xprint",
        "xprint",
        "src/xcore_doctype/platform/xprint",
    ),
)


def files_under(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in {".git", ".github", "__pycache__", "tests"} for part in rel.parts):
            continue
        if path.suffix in {".pyc", ".pyo"}:
            continue
        yield rel


def excluded(rel: Path, patterns: tuple[str, ...]) -> bool:
    text = rel.as_posix()
    return any(text == item or text.startswith(item + "/") for item in patterns)


def copy_tree(source: Path, target: Path, excludes: tuple[str, ...]) -> int:
    count = 0
    for rel in files_under(source):
        if excluded(rel, excludes):
            continue
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, destination)
        count += 1
    return count


def apply_rewrites(target: Path, rewrites: dict[str, tuple[tuple[str, str], ...]]) -> None:
    for name, rules in rewrites.items():
        path = target / name
        if not path.is_file():
            raise SystemExit(f"{path} absent : la règle de réécriture ne s'applique pas")
        text = path.read_text(encoding="utf-8")
        for old, new in rules:
            if old not in text:
                raise SystemExit(f"{path} : motif introuvable {old!r}")
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")


def pin_framework_version(manifest: Path) -> None:
    """Pose `framework_version: FRAMEWORK_VERSION` dans le manifeste d'un plugin : remplacée si l'amont en déclare une, ajoutée
    après `version:` sinon."""
    text = manifest.read_text(encoding="utf-8")
    line = f'framework_version: "{FRAMEWORK_VERSION}"'
    if _FRAMEWORK_LINE.search(text):
        text = _FRAMEWORK_LINE.sub(line, text, count=1)
    elif _VERSION_LINE.search(text):
        text = _VERSION_LINE.sub(lambda m: f"{m.group(0)}\n{line}", text, count=1)
    else:
        raise SystemExit(f"{manifest} : ni `framework_version` ni `version` à la racine")
    manifest.write_text(text, encoding="utf-8")


def sync(module: Module) -> None:
    source = VENDOR / module.source
    target = ROOT / module.target
    if not source.is_dir() or not any(source.iterdir()):
        raise SystemExit(
            f"vendor/{module.source} est vide : git submodule update --init --recursive"
        )

    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)

    count = copy_tree(source, target, module.excludes)
    if module.overlay:
        count += copy_tree(VENDOR / module.overlay, target, ())

    apply_rewrites(target, module.rewrites)
    if (target / "plugin.yaml").is_file():  # un plugin (pas une extension) : la borne de la pile
        pin_framework_version(target / "plugin.yaml")

    if module.init and not (target / "__init__.py").exists():
        (target / "__init__.py").write_text(
            f'"""{module.init}"""\n', encoding="utf-8"
        )

    print(f"{module.name:11} {count:3} fichiers -> {module.target}")


def main() -> int:
    for module in MODULES:
        sync(module)
    return 0


if __name__ == "__main__":
    sys.exit(main())
