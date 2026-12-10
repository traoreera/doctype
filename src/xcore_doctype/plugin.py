"""Classe `Plugin` d'xcore-doctype (appelée par le shim `plugin_dir/src/main.py`).

Tout l'état (registre, MetaData, service) est créé dans `on_load` et rendu dans `on_unload` (D8) :
au reload, xcore ne purge de `sys.modules` que le shim `xcore_plugin_xcore-doctype.*`, jamais ce package.
"""

from __future__ import annotations

import weakref

import base64
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter
from xcore.kernel.tenancy.services import TenantAwareDB
from xcore.sdk import AutoDispatchMixin, TrustedBase, action, error, ok

from .api.apikeys import build_apikeys_router
from .api.desk import DeskSettings, build_desk_router
from .desk_extensions import DeskExtensions
from .api.collab import build_collab_router
from .api.files import build_file_library_router, build_files_router, build_preferences_router, build_public_files_router
from .apikeys import ApiKeyService
from .api.http import build_router
from .api.jobs import build_jobs_router
from .api.print import build_print_router
from .context import ContextSettings, RequestContext, ipc_operator, register_api_key_resolver, unregister_api_key_resolver
from .db.access import create_system_tables, ensure_async_database
from .db.rls import ensure_rls
from .db.tables import SystemTables, build_system_tables
from .document import DocumentService, SystemReaders, TenantDocumentProxy, TenantServiceProxy
from .writer import DocumentWriters
from .file_library import FileLibrary
from .file_service import FileService
from .jobs import JobService
from .print_service import DataPrinters, PrintService
from .files import BlobStore, LocalBlobStore, UrlSigner
from .errors import ConfigurationError, DoctypeError, NotFound, ValidationFailed
from .collaboration import CollaborationService
from .csv_import import import_csv
from . import devtools
from .directory import DEFAULT_ACTION, DEFAULT_PLUGIN, DEFAULT_TTL, Directory, NoDirectory, XauthDirectory
from .grants import GrantCatalog
from .channels import ChannelNotifier, ChannelRegistry
from .flows import FlowLauncher, NoFlows
from .realtime import NoRealtime, Realtime, RealtimeNotifier
from .notifier import DEFAULT_ACTION as NOTIFY_ACTION, DEFAULT_PLUGIN as NOTIFY_PLUGIN, NoNotifier, Notifier, XauthNotifier
from .user_permissions import make_user_permission_hooks
from .notification_rules import RULE_HOOK, ExtensionMailer, Mailer, NoMailer, NotificationRules, make_rule_hook
from .flow_nodes_service import FlowNodes
from .auto_assignments import AutoAssignments, RULE_HOOK as ASSIGNMENT_RULE_HOOK, make_assignment_rule_hook
from .automations import Automations
from .recurring_documents import RecurringDocuments, RULE_HOOK as RECURRENCE_RULE_HOOK, RUN_HOOK as RECURRENCE_RUN_HOOK, make_recurring_rule_hook, make_recurring_run_hook
from .email_reports import EmailReports, RULE_HOOK as EMAIL_REPORT_RULE_HOOK, TASK_NAME as EMAIL_REPORT_TASK, make_email_report_hook
from .preferences import Preferences
from .hooks import ActionHooks, HookRegistry, HookSettings
from .registry import DocTypeChannel, DocTypeRegistry
from .sealing import Sealer
from .sources import DocumentSources


HOOKS_SERVICE = "doctype_hooks"  # service exporté : `self.get_service("doctype_hooks").register(...)`
GRANTS_SERVICE = "doctype_grants"  # service exporté : `self.get_service("doctype_grants").for_plugin(nom)`
CHANNELS_SERVICE = "doctype_channels"  # service exporté : les canaux de notification des plugins (WhatsApp, SMS…), voir channels.py
JOBS_SERVICE = "doctype_jobs"  # service exporté : tâches de fond avec reprise, `.register(plugin, tâche, coroutine)` puis `await .enqueue(tenant, "<plugin>.<tâche>", payload, key=…)`
PRINT_SERVICE = "doctype_print"  # service exporté : imprimer un ÉTAT (des données qui ne sont pas un document), `.as_request(request)` ou `.system(tenant, raison)`
WRITER_SERVICE = "doctype_writer"  # service exporté : écriture des plugins, `.as_request(request)` (bouton) ou `.system(plugin, tenant, raison)` (tâche)
DOCUMENTS_SERVICE = "doctype_documents"  # service exporté : lecture système, `.system(tenant, raison)` (contrôles, rapports)
SOURCES_SERVICE = "doctype_sources"  # service exporté : `self.get_service("doctype_sources").register(nom_plugin, "ma_source", source)` (DocTypes virtuels)
REGISTRY_SERVICE = "doctype_registry"  # service exporté : `self.get_service("doctype_registry").load_dir(nom, dossier)`
# Les actions d'OPÉRATEUR vivent hors de `doc.*` (que le manifeste ouvre à tous les appelants) : le manifeste livré ne les ouvre pas.
OPS_HISTORY_PURGE = "ops.history.purge"
OPS_TRASH_PURGE = "ops.trash.purge"


def _need(payload: dict, key: str) -> Any:
    if not isinstance(payload, dict) or payload.get(key) is None:
        raise ValidationFailed(f"champ obligatoire manquant : {key!r}", code="missing_field")
    return payload[key]



XPULSE = "xpulse"  # le plugin de la plateforme qui sert le flux temps réel (`platform/xpulse`)

class Plugin(AutoDispatchMixin, TrustedBase):
    registry: DocTypeRegistry | None = None
    hook_registry: HookRegistry | None = None
    grant_catalog: GrantCatalog | None = None
    collaboration: CollaborationService | None = None
    _developer: bool = False  # `doctype.desk.developer_mode` (devtools.py) : fermé tant que le manifeste ne l'ouvre pas
    file_library: FileLibrary | None = None
    printer: PrintService | None = None
    jobs: JobService | None = None
    api_keys: ApiKeyService | None = None
    channels: ChannelRegistry | None = None
    documents: DocumentService | None = None
    request_documents: TenantDocumentProxy | None = None
    request_collaboration: TenantServiceProxy | None = None
    request_file_library: TenantServiceProxy | None = None
    request_printer: TenantServiceProxy | None = None
    auto_assignments: AutoAssignments | None = None
    automations: Automations | None = None
    _tables: SystemTables | None = None
    _settings: ContextSettings | None = None
    _router: APIRouter | None = None

    # ── Cycle de vie ──────────────────────────────────────────
    def _directory(self, raw: Any) -> Directory:
        """L'annuaire des utilisateurs (`doctype.directory`) : xauth par défaut (`provider: xauth`), ou aucun (`provider: none` : identités observées)."""
        raw = raw if raw is not None else {}
        if not isinstance(raw, dict):
            raise ConfigurationError("doctype.directory doit être un objet")
        provider = raw.get("provider", "xauth")
        if provider == "none":
            return NoDirectory()
        if provider != "xauth":
            raise ConfigurationError("doctype.directory.provider : `xauth` ou `none`")
        plugin, action, ttl = raw.get("plugin", DEFAULT_PLUGIN), raw.get("action", DEFAULT_ACTION), raw.get("ttl_seconds", DEFAULT_TTL)
        if not isinstance(plugin, str) or not isinstance(action, str) or isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or ttl < 0:
            raise ConfigurationError("doctype.directory : `plugin` et `action` sont des textes, `ttl_seconds` un nombre positif")
        caller = self.ctx.caller
        if caller is None:
            return NoDirectory()  # plugin sans appel de plugin (test) : pas d'annuaire

        me = self.ctx.name  # des VALEURS, pas `self` : l'annuaire vit dans les routes, et l'instance du plugin doit pouvoir être libérée au reload (D8)

        async def call(target: str, act: str, payload: dict[str, Any], tenant_id: str) -> Any:
            return await caller(target, act, payload, caller=me, tenant_id=tenant_id, principal=None)

        return XauthDirectory(call, plugin=plugin, action=action, ttl=float(ttl), logger=self.logger)

    def _notifier(self, raw: Any) -> Notifier:
        """Qui prévient les gens (`doctype.notifications`) : xauth par défaut (`provider: xauth`, action `xauth.notify`), ou personne (`provider: none`)."""
        raw = raw if raw is not None else {}
        if not isinstance(raw, dict):
            raise ConfigurationError("doctype.notifications doit être un objet")
        provider = raw.get("provider", "xauth")
        if provider == "none":
            return NoNotifier()
        if provider != "xauth":
            raise ConfigurationError("doctype.notifications.provider : `xauth` ou `none`")
        plugin, act = raw.get("plugin", NOTIFY_PLUGIN), raw.get("action", NOTIFY_ACTION)
        if not isinstance(plugin, str) or not isinstance(act, str):
            raise ConfigurationError("doctype.notifications : `plugin` et `action` sont des textes")
        caller = self.ctx.caller
        if caller is None:
            return NoNotifier()
        me = self.ctx.name

        async def call(target: str, act_: str, payload: dict[str, Any], tenant_id: str) -> Any:
            return await caller(target, act_, payload, caller=me, tenant_id=tenant_id, principal=None)

        return XauthNotifier(call, plugin=plugin, action=act, logger=self.logger)

    def _flows(self, raw: Any) -> Any:
        """Qui lance le flux d'une transition (`doctype.flows`) : xflow par défaut (`plugin: xflow`, `action: trigger`), `false` pour
        jamais. xflow absent n'est pas une erreur de configuration : chaque lancement le journalise (flows.py), la transition est faite."""
        if raw is False:
            return NoFlows()
        raw = raw if raw is not None and raw is not True else {}
        if not isinstance(raw, dict):
            raise ConfigurationError("doctype.flows doit être false ou un objet {plugin, action}")
        plugin, act = raw.get("plugin", "xflow"), raw.get("action", "trigger")
        if not isinstance(plugin, str) or not isinstance(act, str):
            raise ConfigurationError("doctype.flows : `plugin` et `action` sont des textes")
        caller = self.ctx.caller
        if caller is None:
            return NoFlows()
        me = self.ctx.name

        async def call(target: str, act_: str, payload: dict[str, Any], tenant_id: str, principal: Any) -> Any:
            # Le principal de la TRANSITION : xflow en retient l'identifiant (jamais les droits) pour agir en son nom.
            return await caller(target, act_, payload, caller=me, tenant_id=tenant_id, principal=principal)

        return FlowLauncher(call, self.logger, plugin=plugin, action=act)

    def _rule_delivery(self, raw: Any) -> dict[str, Any]:
        """L'e-mail des règles de notification : l'extension `ext.email` de l'hôte quand elle existe (`doctype.notifications.email: false` la coupe),
        et `desk_url`, l'adresse du Desk que l'e-mail cite (sans elle, pas de lien : le moteur ne devine pas l'adresse publique de l'hôte)."""
        raw = raw if isinstance(raw, dict) else {}
        email, desk_url = raw.get("email", True), raw.get("desk_url")
        if not isinstance(email, bool):
            raise ConfigurationError("doctype.notifications.email doit être un booléen")
        if desk_url is not None and (not isinstance(desk_url, str) or not desk_url.startswith(("https://", "http://"))):
            raise ConfigurationError("doctype.notifications.desk_url doit être une adresse http(s)")
        mailer: Mailer = NoMailer()
        if email:
            try:
                service = self.get_service("ext.email")
            except Exception:  # noqa: BLE001 - l'absence de l'extension n'est pas une erreur : pas d'e-mail
                service = None
            if service is not None and callable(getattr(service, "send", None)):
                mailer = ExtensionMailer(service, logger=self.logger)
            else:
                self.logger.info("notification rules send no e-mail: no ext.email extension")
        return {"mailer": mailer, "desk_url": desk_url}

    async def on_load(self) -> None:
        config = self.ctx.config or {}
        block = config.get("doctype") or {}
        self._settings = ContextSettings.from_plugin_config(config)

        db = self.get_service("db")
        dialect = await ensure_async_database(db)  # D11 : échoue ici, clairement, sinon
        if dialect == "postgresql" and isinstance(db, TenantAwareDB):
            # Mesuré (tests/integration/test_postgres.py) : les routes HTTP ne posent jamais le tenant
            # dans la ContextVar, donc TenantAwareDB y isole sur « default » ; le chemin IPC isole sur
            # le vrai tenant. Avec des schémas de tenant existants, HTTP et IPC divergent.
            self.logger.warning(
                "tenancy.isolate_db est actif sur PostgreSQL : mettez-le à false. "
                "L'isolation d'xcore-doctype est la colonne tenant_id (D3) ; le search_path d'xcore "
                "ne s'applique pas de façon cohérente aux routes HTTP du plugin."
            )

        dirs = block.get("doctypes_dirs", [])
        if not isinstance(dirs, list) or not all(isinstance(d, str) for d in dirs):
            raise ConfigurationError("doctype.doctypes_dirs doit être une liste de chemins")

        registry = DocTypeRegistry()
        # Les dossiers de l'opérateur sont des PAIRS : un parent peut prendre sa table enfant dans un dossier listé plus loin (le jeu ERP,
        # un dossier par module : `POS Invoice` attend `Packed Item`). Chacun se charge donc sans exiger l'autre, puis l'ENSEMBLE est jugé :
        # rien ne doit attendre encore, rien ne doit s'être brisé, et une cible de Link inconnue reste une erreur de chargement.
        for d in dirs:
            registry.load_dir(Path(d).expanduser(), peers=len(dirs) > 1)
        _, broken = registry.settle()
        stuck = [f"{name} : {'; '.join(why)}" for name, why in sorted(broken.items())]
        stuck += [f"{name} : table(s) enfant introuvable(s) {', '.join(missing)}" for name, missing in registry.waiting().items()]
        if stuck:
            raise ConfigurationError("doctype.doctypes_dirs : " + " | ".join(stuck[:10]))
        registry.validate_links()  # toutes les définitions sont là : une cible de Link inconnue échoue au chargement
        # Les catalogues de traduction des DocTypes de l'opérateur (translations.py) : un dossier `fr.yaml`, `en.yaml`… par entrée.
        translation_dirs = block.get("translations_dirs", [])
        if not isinstance(translation_dirs, list) or not all(isinstance(d, str) for d in translation_dirs):
            raise ConfigurationError("doctype.translations_dirs doit être une liste de chemins")

        tables = build_system_tables()
        await create_system_tables(db, tables)
        rls = block.get("rls", False)
        if not isinstance(rls, bool):
            raise ConfigurationError("doctype.rls doit être un booléen")
        if rls:
            await ensure_rls(db, tables, dialect)  # échoue fermé : base non PostgreSQL, ou rôle qui contourne la RLS

        hook_settings = HookSettings.from_plugin_config(config)
        hook_registry = HookRegistry()
        actions = ActionHooks(self.ctx.caller, self.ctx.name, hook_settings, self.logger)
        self.registry, self._tables, self.hook_registry = registry, tables, hook_registry
        sources = DocumentSources()
        self.documents = DocumentService(
            registry, db, tables, self.logger,
            hooks=hook_registry, actions=actions, events=self.ctx.events, hook_settings=hook_settings,
            timezone=_timezone(block.get("timezone", "UTC")), rls=rls, sources=sources, sealer=self._sealer(block.get("secret_key")),
        )
        self.request_documents = TenantDocumentProxy(self.documents)
        file_service = FileService(self.documents, self._blob_store(block.get("files")), self._url_signer(block.get("files")))
        tenant_files = TenantServiceProxy(file_service, self.documents)
        self.documents.files = file_service  # pour libérer les fichiers qu'un document ne cite plus
        desk = DeskSettings.from_plugin_config(config)
        self._developer = desk.developer_mode
        # Deux routeurs frères : l'API exige une identité sur chaque route, le Desk est public (fichiers statiques seulement).
        root = APIRouter()
        root.include_router(build_router(self.documents, self._settings, developer=desk.developer_mode))
        root.include_router(build_files_router(tenant_files, self._settings))  # téléverser, liens signés : une identité est exigée
        self.documents.realtime = self._realtime(block.get("realtime"))
        self.documents.flows = self._flows(block.get("flows"))  # ce qui suit une transition (`flow:` dans le workflow), chez xflow
        directory = self._directory(block.get("directory"))
        bell = RealtimeNotifier(self._notifier(block.get("notifications")), self.documents.realtime)
        self.channels = ChannelRegistry(self.logger)
        notifier = ChannelNotifier(bell, self.channels, directory)  # assignations, mentions, partages : la cloche, puis les canaux qui écoutent tout
        collab = CollaborationService(self.documents, file_service, directory, notifier)
        self.request_collaboration = TenantServiceProxy(collab, self.documents)
        # Les règles de notification de l'organisation (DocType `Notification Rule` du plugin `system`) : cloche et e-mail, après le commit.
        rules = NotificationRules(self.documents, directory=directory, notifier=bell, channels=self.channels, logger=self.logger,
                                  **self._rule_delivery(block.get("notifications")))
        self.documents.notifications = rules
        hook_registry.register(RULE_HOOK, make_rule_hook(self.documents, self.channels), owner=self.ctx.name)
        self.auto_assignments = AutoAssignments(self.documents, self.request_collaboration, logger=self.logger)
        self.documents.assignments = self.auto_assignments
        hook_registry.register(ASSIGNMENT_RULE_HOOK, make_assignment_rule_hook(self.documents, self.request_collaboration), owner=self.ctx.name)
        self.automations = Automations(self.documents, self.request_collaboration, notifier, directory, logger=self.logger)
        self.documents.automations = self.automations
        hook_registry.register(RECURRENCE_RULE_HOOK, make_recurring_rule_hook(self.documents), owner=self.ctx.name)
        hook_registry.register(RECURRENCE_RUN_HOOK, make_recurring_run_hook(self.documents), owner=self.ctx.name)
        try:
            email_service = self.get_service("ext.email")
        except Exception:
            email_service = None
        hook_registry.register(EMAIL_REPORT_RULE_HOOK, make_email_report_hook(self.documents, registry.reports(), directory, email_service), owner=self.ctx.name)
        # Les permissions utilisateur (DocType `User Permission` du plugin `system`) : cohérentes, et le membre traduit par l'annuaire.
        for hook_name, hook in make_user_permission_hooks(self.documents, directory).items():
            hook_registry.register(hook_name, hook, owner=self.ctx.name)
        self.collaboration = collab
        root.include_router(build_collab_router(self.request_collaboration, self._settings))  # commentaires, assignations, pièces jointes
        self.file_library = FileLibrary(self.documents, collab)
        self.request_file_library = TenantServiceProxy(self.file_library, self.documents)
        root.include_router(build_file_library_router(self.request_file_library, self._settings))  # l'écran « Fichiers » : lister, détacher
        root.include_router(build_preferences_router(Preferences(self.documents, file_service), self._settings))  # nom, logo, couleur de l'organisation
        self.printer = PrintService(self.documents, file_service)
        self.request_printer = TenantServiceProxy(self.printer, self.documents)
        root.include_router(build_print_router(self.request_printer, self._settings))  # imprimer : aperçu HTML et PDF (process/impression.md)
        root.include_router(build_public_files_router(file_service))  # servir : la signature de l'URL fait foi (pas de jeton dans une balise <img>)
        desk_extensions = DeskExtensions(desk.extensions, self.logger)  # D28 : ce que les plugins livrent au Desk, filtré par l'opérateur
        if desk.enabled:
            # Par référence FAIBLE : le routeur public survit à l'instance (FastAPI et xcore le gardent un temps), et une méthode liée
            # y retenait l'ancien plugin après un rechargement (`test_c7_reload…` : l'instance n'était plus jamais libérée).
            root.include_router(build_desk_router(desk, desk_extensions, realtime=_weakly(self._realtime_served), automations=_weakly(self._automations_served)))
        self._router = root
        # Les plugins qui dépendent de nous (`requires: [xcore-doctype]`) y enregistrent leurs hooks de confiance...
        self.ctx.services[HOOKS_SERVICE] = hook_registry
        # ...et y enregistrent la SOURCE des DocTypes virtuels qu'ils apportent (leurs documents vivent ailleurs, voir sources.py).
        self.ctx.services[SOURCES_SERVICE] = sources
        # ...et en tirent les grants à déclarer dans auth (source unique : le YAML des DocTypes, voir grants.py).
        catalog = GrantCatalog(registry)
        self.grant_catalog = catalog
        self.ctx.services[GRANTS_SERVICE] = catalog
        # ...et y apportent leurs propres DocTypes (module == leur nom, voir registry.DocTypeChannel).
        self.ctx.services[REGISTRY_SERVICE] = DocTypeChannel(
            registry, self.logger, unique_check=self.documents.ensure_unique_clean, desk=desk_extensions,
            translations=self.documents.translations, flows=self.documents.flow_catalog,
        )
        for i, d in enumerate(translation_dirs):
            self.documents.translations.load_dir(f"operator.{i}", Path(d).expanduser())
        # ...et lisent les documents d'un tenant en contexte système, pour vérifier ou rapporter (lecture seule).
        self.ctx.services[DOCUMENTS_SERVICE] = SystemReaders(self.documents)
        # ...et y écrivent : un bouton avec les droits de l'utilisateur, une tâche en système sur les types de son module (M4).
        self.ctx.services[WRITER_SERVICE] = DocumentWriters(self.documents, self._settings)
        self.ctx.services[PRINT_SERVICE] = DataPrinters(self.printer, self._settings)
        # ...et y déposent un travail trop long pour un hook : exécuté en tâche de fond, avec son état, et repris après un arrêt.
        jobs_block = block.get("jobs") if isinstance(block.get("jobs"), dict) else {}
        self.jobs = JobService(
            db, self._tables, self.logger, writers=self.ctx.services[WRITER_SERVICE],
            poll_seconds=float(jobs_block.get("poll_seconds", 2.0)), lease_seconds=float(jobs_block.get("lease_seconds", 120.0)),
            max_parallel=int(jobs_block.get("max_parallel", 2)),
            # Les tâches RÉCURRENTES : une par organisation qui a des documents du plugin, à l'heure du fuseau des séries.
            # `doctype.jobs.recurring: false` les suspend (maintenance) sans empêcher les plugins de les déclarer.
            presence=self.documents.presence, types_of=_stored_types(registry), timezone=_timezone(block.get("timezone", "UTC")),
            recurring=jobs_block.get("recurring", True) is not False,
        )
        recurring_documents = RecurringDocuments(self.documents, logger=self.logger)
        self.jobs.register("system", "recurring_documents", recurring_documents.run, daily_at="02:30", keep_days=30)
        email_reports = EmailReports(self.documents, registry.reports(), email_service, directory, logger=self.logger)
        self.jobs.register("system", EMAIL_REPORT_TASK.rsplit(".", 1)[1], email_reports.run, daily_at="03:30", keep_days=30)
        self.documents.jobs = self.jobs
        self.ctx.services[JOBS_SERVICE] = self.jobs
        root.include_router(build_jobs_router(self.jobs, self._settings))
        # Clés d'API (apikeys.py) : la gestion en routes `/api-keys`, et le résolveur qui fait d'un `Bearer xdtk_…` un principal
        # sur TOUTES les routes HTTP (le `http_context` de chaque routeur passe par lui).
        self.api_keys = ApiKeyService(db, self._tables, caller=self.ctx.caller, plugin_name=self.ctx.name)
        register_api_key_resolver(self.api_keys.principal)
        root.include_router(build_apikeys_router(self.api_keys, self._settings))
        if jobs_block.get("enabled", True) is not False:
            self.jobs.start()  # c'est aussi la REPRISE : ce qu'un arrêt a laissé en cours repart ici
        # ...et y déclarent un canal de notification (WhatsApp…) : ce que la cloche reçoit, et ce que les règles leur adressent.
        self.ctx.services[CHANNELS_SERVICE] = self.channels
        # Un champ `unique` posé sur un type qui a déjà des documents refuse le chargement si des valeurs sont déjà en double (D25).
        for name in registry.names():
            compiled = registry.get(name)
            if compiled.definition.unique_fields and not compiled.definition.istable:
                await self.documents.ensure_unique_clean(compiled)
        for name in registry.names():
            d = registry.get(name).definition
            if d.istable:
                continue  # les lignes héritent des droits de leur parent
            if not any(d.rules_for(a) for a in ("read", "write", "create", "delete", "submit", "cancel")):
                self.logger.warning(
                    "doctype without permission rules (no `module`, no `permissions`), denied to every user", doctype=name
                )
        grants = catalog.cited()
        self.logger.info(
            "xcore-doctype loaded",
            doctypes=registry.names(),
            grants=grants,
            hooks=sorted({r for n in registry.names() for r in registry.get(n).definition.hooks.all_refs()}),
            dialect=dialect,
            rls=rls,
            tenant_binding=self._settings.enforce_tenant_binding,
        )

    def _sealer(self, raw: Any) -> Sealer:
        """La clé des champs `Password` : `doctype.secret_key` du manifeste, sinon la variable d'environnement `XCORE_DOCTYPE_SECRET_KEY` (16 caractères au moins, jamais commitée :
        `make env` en tire une au hasard dans `.env`) ; absente, une écriture qui porte un secret est refusée (503)."""
        raw = raw if raw is not None else (os.environ.get("XCORE_DOCTYPE_SECRET_KEY") or None)
        if raw is None:
            return Sealer(None)
        if not isinstance(raw, str):
            raise ConfigurationError("doctype.secret_key doit être un texte")
        try:
            return Sealer(raw)
        except ValueError as e:
            raise ConfigurationError(str(e)) from None

    def _realtime(self, raw: Any) -> Any:
        """Les signaux temps réel du Desk (realtime.py) sur l'extension `ext.pubsub` de l'hôte, que relaie le plugin `xpulse` (SSE).
        Sans l'extension, ou avec `doctype.realtime: false`, rien n'est signalé : le Desk relit à la demande, comme avant."""
        if raw is not None and not isinstance(raw, bool):
            raise ConfigurationError("doctype.realtime doit être true ou false")
        if raw is False:
            return NoRealtime()
        try:
            pubsub = self.get_service("ext.pubsub")
        except Exception:  # noqa: BLE001 - l'absence de l'extension n'est pas une erreur
            pubsub = None
        if pubsub is None:
            return NoRealtime()
        self.logger.info("realtime signals published on ext.pubsub")
        return Realtime(pubsub, self.logger)

    def _realtime_served(self) -> bool:
        """Le Desk peut ouvrir le flux : le moteur publie sur `ext.pubsub` ET le plugin `xpulse`, qui le sert en SSE, est chargé."""
        if not isinstance(getattr(self.documents, "realtime", None), Realtime):
            return False
        registry = getattr(self.ctx, "registry", None)
        try:
            return bool(registry is not None and registry.has(XPULSE))
        except Exception:  # noqa: BLE001 - un registre illisible : pas de temps réel annoncé, le Desk relit comme avant
            return False

    def _automations_served(self) -> bool:
        """Le Desk peut montrer les automatisations : le plugin `xflow` est chargé (jugé à chaque `config.json`, comme xpulse)."""
        registry = getattr(self.ctx, "registry", None)
        try:
            return bool(registry is not None and registry.has("xflow"))
        except Exception:  # noqa: BLE001
            return False

    def _blob_store(self, raw: Any) -> BlobStore:
        """Le magasin de fichiers : l'extension `ext.storage` de l'hôte si elle existe (local, s3, r2, supabase), sinon un dossier local."""
        cfg = raw if isinstance(raw, dict) else {}
        if raw is not None and not isinstance(raw, dict):
            raise ConfigurationError("doctype.files doit être un objet")
        if not isinstance(cfg.get("dir", ""), str):
            raise ConfigurationError("doctype.files.dir doit être un chemin")
        if not cfg.get("local_only"):
            try:
                shared = self.get_service("ext.storage")
            except Exception:  # noqa: BLE001 - l'absence de l'extension n'est pas une erreur : on retombe sur le dossier local
                shared = None
            if shared is not None:
                self.logger.info("files use the shared storage extension", backend=getattr(shared, "backend", lambda: "?")())
                return shared
        root = cfg.get("dir") or "data/doctype-files"
        self.logger.info("files use a local directory", dir=str(root))
        return LocalBlobStore(root)

    def _url_signer(self, raw: Any) -> UrlSigner:
        cfg = raw if isinstance(raw, dict) else {}
        secret = cfg.get("secret")
        if secret is not None and (not isinstance(secret, str) or len(secret) < 16):
            raise ConfigurationError("doctype.files.secret doit être un texte d'au moins 16 caractères")
        if not secret:
            # Sans secret configuré, un secret par processus : les liens (valables 5 minutes) ne survivent pas à un redémarrage, et plusieurs
            # processus ne se comprennent pas. Un déploiement à plusieurs processus DOIT fixer `doctype.files.secret`.
            self.logger.warning("doctype.files.secret absent: signed file links are valid for this process only")
            secret = secrets.token_hex(32)
        return UrlSigner(secret)

    async def on_unload(self) -> None:
        unregister_api_key_resolver()
        self.api_keys = None
        if self.jobs is not None:
            await self.jobs.close()  # AVANT le reste : une tâche en cours est rendue tant que ses services existent encore
            self.ctx.services.pop(JOBS_SERVICE, None)
            self.jobs = None
        if self.documents is not None and self.documents.notifications is not None:
            await self.documents.notifications.close()
        if self.auto_assignments is not None:
            await self.auto_assignments.close()
        if self.automations is not None:
            await self.automations.close()
        if self.documents is not None:
            await self.documents.flows.close()
        if self.channels is not None:
            await self.channels.close()
            self.ctx.services.pop(CHANNELS_SERVICE, None)
        if self.registry is not None:
            self.registry.clear()
        if self.hook_registry is not None:
            self.hook_registry.clear()
            self.ctx.services.pop(HOOKS_SERVICE, None)
            self.ctx.services.pop(SOURCES_SERVICE, None)
        if self.grant_catalog is not None:
            self.ctx.services.pop(GRANTS_SERVICE, None)
            self.ctx.services.pop(REGISTRY_SERVICE, None)
            self.ctx.services.pop(DOCUMENTS_SERVICE, None)
            self.ctx.services.pop(WRITER_SERVICE, None)
            self.ctx.services.pop(PRINT_SERVICE, None)
        self.registry = self.hook_registry = self.grant_catalog = self.documents = self.request_documents = self.request_collaboration = self.request_file_library = self.request_printer = self.auto_assignments = self.automations = self._tables = self._router = self.collaboration = self.file_library = self.printer = self.channels = self.api_keys = None

    def get_router(self) -> APIRouter | None:
        return self._router

    # ── Actions xcore (process/doctype.md §10) ────────────────────
    # Les droits sont vérifiés par le service Document, pas par @action(permissions=...).

    @action("meta.list")
    async def meta_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return _done(items=await self.request_documents.fetch_meta_list(ctx))

        return await self._run("meta.list", op)

    @action("meta.flow_catalog")
    async def meta_flow_catalog(self, payload: dict) -> dict:
        return await self._run("meta.flow_catalog", lambda ctx: FlowNodes(self.documents).catalog(ctx))

    @action("doc.flow_nodes.list")
    async def doc_flow_nodes_list(self, payload: dict) -> dict:
        return await self._run("doc.flow_nodes.list", lambda ctx: FlowNodes(self.documents).list(ctx))

    @action("doc.flow_nodes.save")
    async def doc_flow_nodes_save(self, payload: dict) -> dict:
        old = payload.get("replacing") if isinstance(payload.get("replacing"), dict) else None
        replacing = (str(old.get("plugin", "")), str(old.get("action", ""))) if old else None
        return await self._run("doc.flow_nodes.save", lambda ctx: FlowNodes(self.documents).save(ctx, payload.get("node"), replacing=replacing))

    @action("doc.flow_nodes.delete")
    async def doc_flow_nodes_delete(self, payload: dict) -> dict:
        return await self._run(
            "doc.flow_nodes.delete", lambda ctx: FlowNodes(self.documents).delete(ctx, str(payload.get("plugin", "")), str(payload.get("action", "")))
        )

    @action("meta.workspaces")
    async def meta_workspaces(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"items": await self.request_documents.fetch_workspaces(ctx)}

        return await self._run("meta.workspaces", op)

    @action("meta.get")
    async def meta_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"meta": await self.request_documents.fetch_meta(ctx, _need(payload, "doctype"))}

        return await self._run("meta.get", op)

    @action("doc.get")
    async def doc_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.get(ctx, _need(payload, "doctype"), _need(payload, "name"))}

        return await self._run("doc.get", op)

    @action("doc.list")
    async def doc_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.list(
                ctx,
                _need(payload, "doctype"),
                filters=payload.get("filters"),
                order_by=payload.get("order_by", "modified"),
                descending=payload.get("order", "desc") != "asc",
                limit=payload.get("limit", 20),
                offset=payload.get("offset", 0),
            )

        return await self._run("doc.list", op)

    @action("doc.aggregate")
    async def doc_aggregate(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.aggregate(
                ctx,
                _need(payload, "doctype"),
                group_by=payload.get("group_by"),
                bucket=payload.get("bucket"),
                metrics=payload.get("metrics"),
                filters=payload.get("filters"),
                periods=payload.get("periods"),
                limit=payload.get("limit", 50),
            )

        return await self._run("doc.aggregate", op)

    @action("doc.search")
    async def doc_search(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.search(
                ctx, _need(payload, "doctype"), payload.get("q", ""), limit=payload.get("limit", 10),
                docstatus=payload.get("docstatus"), filters=payload.get("filters")
            )

        return await self._run("doc.search", op)

    @action("doc.global_search")
    async def doc_global_search(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.global_search(ctx, payload.get("q", ""), limit=payload.get("limit", 10))

        return await self._run("doc.global_search", op)

    @action("doc.history")
    async def doc_history(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.history(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                limit=payload.get("limit", 20), offset=payload.get("offset", 0),
            )

        return await self._run("doc.history", op)

    @action("doc.check_unique")
    async def doc_check_unique(self, payload: dict) -> dict:
        """Contrôle rétroactif de l'unicité (D25) : les valeurs `unique` déjà en double, l'installation entière ou un type.

        Appel d'opérateur (clé du plugin) : rien n'est écrit ni corrigé, le résultat nomme les documents fautifs.
        Charge : `{"doctypes"?: ["…"], "tenant"?: …}` (sous RLS, `tenant` est obligatoire).
        """
        body = payload or {}
        doctypes = body.get("doctypes")
        if doctypes is not None and (not isinstance(doctypes, list) or not doctypes or not all(isinstance(d, str) for d in doctypes)):
            return error("`doctypes` doit être une liste de noms de DocTypes", "invalid_payload")
        tenant = body.get("tenant")
        if tenant is not None and (not isinstance(tenant, str) or not tenant):
            return error("`tenant` doit être l'identifiant d'une organisation", "invalid_payload")
        try:
            conflicts = await self.documents.check_unique(doctypes=doctypes, tenant=tenant)
        except NotFound:
            return error("DocType inconnu", "doctype_not_found")
        except DoctypeError as e:  # RLS actif sans `tenant`
            return error(e.message, e.code)
        return ok(conflicts=conflicts)

    @action(OPS_HISTORY_PURGE)
    async def ops_history_purge(self, payload: dict) -> dict:
        """Purge l'historique du tenant plus vieux qu'une date (D24) : `{"tenant": …, "before": "2026-01-01T00:00:00+00:00", "doctype"?: …}`.

        Action d'OPÉRATEUR, hors de `doc.*` : elle efface l'historique de n'importe quel tenant, alors que `allowed_callers: ["*"]` laisse
        tout plugin appeler ce plugin. Deux verrous, donc. (1) La ressource `ops.history.purge` n'est pas ouverte par le manifeste livré :
        PermissionEngine la refuse (`permission_denied`) tant que l'opérateur ne l'ajoute pas à SA copie du manifeste. (2) Le principal de
        l'appel doit porter le grant transverse (`doctype.cross_tenant_grant`, `admin:*` avec xauth) : un appel sans jeton, ou un plugin qui
        relaie la requête d'un utilisateur ordinaire, est refusé (`forbidden`). La rétention par document (`max_versions`) ne purge qu'à
        l'écriture du document ; celle-ci atteint les documents qu'on n'écrit plus et les documents supprimés. Renvoie le nombre d'entrées
        supprimées.
        """
        parsed = self._purge_request(payload)
        if isinstance(parsed, dict):
            return parsed
        tenant, before, doctype = parsed
        deleted = await self.documents.purge_history(tenant, before, doctype=doctype)
        return ok(deleted=deleted)

    @action(OPS_TRASH_PURGE)
    async def ops_trash_purge(self, payload: dict) -> dict:
        """Vide la corbeille du tenant de ce qui y est depuis avant une date, fichiers des champs compris :
        `{"tenant": …, "before": "2026-01-01T00:00:00+00:00", "doctype"?: …}`. Mêmes deux verrous que `ops.history.purge` (ressource
        fermée par le manifeste livré, grant transverse exigé). La corbeille n'a pas d'autre rétention : sans cette action, planifiée par
        l'opérateur, un document supprimé y reste. Renvoie le nombre de documents purgés."""
        parsed = self._purge_request(payload)
        if isinstance(parsed, dict):
            return parsed
        tenant, before, doctype = parsed
        try:
            purged = await self.documents.purge_trash(tenant, before, doctype=doctype)
        except DoctypeError as e:
            return error(e.message, e.code)
        return ok(purged=purged)

    def _purge_request(self, payload: dict) -> tuple[str, datetime, str | None] | dict:
        """`(tenant, before, doctype)` d'une purge d'opérateur, ou la réponse d'erreur à rendre telle quelle."""
        if not ipc_operator(self._settings):
            return error("Réservé à l'opérateur de la plateforme", "forbidden")
        body = payload or {}
        tenant = body.get("tenant")
        if not isinstance(tenant, str) or not tenant:
            return error("`tenant` est obligatoire", "missing_field")
        raw = body.get("before")
        if not isinstance(raw, str) or not raw:
            return error("`before` est obligatoire (ISO 8601, ex. 2026-01-01T00:00:00+00:00)", "missing_field")
        try:
            before = datetime.fromisoformat(raw)
        except ValueError:
            return error("`before` doit être une date ISO 8601", "invalid_payload")
        if before.tzinfo is None:
            before = before.replace(tzinfo=UTC)
        doctype = body.get("doctype")
        if doctype is not None and (not isinstance(doctype, str) or not doctype):
            return error("`doctype` doit être un nom de DocTypes", "invalid_payload")
        return tenant, before, doctype

    @action("doc.tree")
    async def doc_tree(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.tree(ctx, _need(payload, "doctype"))

        return await self._run("doc.tree", op)

    @action("doc.views.list")
    async def doc_views_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.list_saved_views(ctx, _need(payload, "doctype"))

        return await self._run("doc.views.list", op)

    @action("doc.views.save")
    async def doc_views_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.save_saved_view(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                label=payload.get("label"), kind=payload.get("kind", "list"), config=payload.get("config"),
                is_default=payload.get("is_default", False), previous=payload.get("previous"),
            )

        return await self._run("doc.views.save", op)

    @action("doc.views.delete")
    async def doc_views_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.delete_saved_view(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.views.delete", op)

    @action("doc.override.form.get")
    async def doc_override_form_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.form_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.form.get", op)

    @action("doc.override.form.save")
    async def doc_override_form_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.save_form_override(ctx, _need(payload, "doctype"), payload.get("config"))

        return await self._run("doc.override.form.save", op)

    @action("doc.override.form.delete")
    async def doc_override_form_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.delete_form_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.form.delete", op)

    @action("doc.override.workflow.get")
    async def doc_override_workflow_get(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.request_documents.workflow_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.workflow.get", op)

    @action("doc.override.workflow.save")
    async def doc_override_workflow_save(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.request_documents.save_workflow_override(ctx, _need(payload, "doctype"), payload.get("config"))

        return await self._run("doc.override.workflow.save", op)

    @action("doc.override.workflow.delete")
    async def doc_override_workflow_delete(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.request_documents.delete_workflow_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.workflow.delete", op)

    @action("doc.override.dashboard.save")
    async def doc_override_dashboard_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.save_dashboard_override(ctx, _need(payload, "doctype"), payload.get("config"), payload.get("scope", "org"))

        return await self._run("doc.override.dashboard.save", op)

    @action("doc.override.dashboard.delete")
    async def doc_override_dashboard_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.delete_dashboard_override(ctx, _need(payload, "doctype"), payload.get("scope", "org"))

        return await self._run("doc.override.dashboard.delete", op)

    @action("doc.override.workspace.save")
    async def doc_override_workspace_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.save_workspace_override(ctx, _need(payload, "name"), payload.get("config"), payload.get("scope", "org"))

        return await self._run("doc.override.workspace.save", op)

    @action("doc.override.workspace.delete")
    async def doc_override_workspace_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.delete_workspace_override(ctx, _need(payload, "name"), payload.get("scope", "org"))

        return await self._run("doc.override.workspace.delete", op)

    @action("doc.collab.get")
    async def doc_collab_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.get(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.collab.get", op)

    @action("doc.comment.add")
    async def doc_comment_add(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.add_comment(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("content"))

        return await self._run("doc.comment.add", op)

    @action("doc.users.resolve")
    async def doc_users_resolve(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.resolve(ctx, payload.get("ids"))

        return await self._run("doc.users.resolve", op)

    @action("doc.mentionable")
    async def doc_mentionable(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.mentionable(ctx, _need(payload, "doctype"), _need(payload, "name"), q=payload.get("q", ""))

        return await self._run("doc.mentionable", op)

    @action("doc.assign")
    async def doc_assign(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.assign(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                assignee=payload.get("assignee"), description=payload.get("description"), due_date=payload.get("due_date"),
            )

        return await self._run("doc.assign", op)

    @action("doc.assign.many")
    async def doc_assign_many(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.assign_many(
                ctx, _need(payload, "doctype"), payload.get("names"),
                assignee=payload.get("assignee"), description=payload.get("description"), due_date=payload.get("due_date"),
            )

        return await self._run("doc.assign.many", op)

    @action("doc.shares.get")
    async def doc_shares_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.shares(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.shares.get", op)

    @action("doc.shares.add")
    async def doc_shares_add(self, payload: dict) -> dict:
        """`{doctype, name, member, write?}` : partager un document (il faut pouvoir l'écrire)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.share(ctx, _need(payload, "doctype"), _need(payload, "name"), member=payload.get("member"), write=payload.get("write", False))

        return await self._run("doc.shares.add", op)

    @action("doc.shares.remove")
    async def doc_shares_remove(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.request_collaboration.unshare(ctx, _need(payload, "doctype"), _need(payload, "name"), member=payload.get("member"))
            return {}

        return await self._run("doc.shares.remove", op)

    @action("doc.shares.mine")
    async def doc_shares_mine(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.shared_with_me(ctx, limit=payload.get("limit", 100))

        return await self._run("doc.shares.mine", op)

    @action("doc.tags.get")
    async def doc_tags_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tags(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.tags.get", op)

    @action("doc.tags.change")
    async def doc_tags_change(self, payload: dict) -> dict:
        """`{doctype, name, add?, remove?}` : pose et/ou retire des étiquettes (il faut pouvoir écrire le document)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tag(ctx, _need(payload, "doctype"), _need(payload, "name"), add=payload.get("add"), remove=payload.get("remove"))

        return await self._run("doc.tags.change", op)

    @action("doc.tags.of")
    async def doc_tags_of(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tags_of(ctx, _need(payload, "doctype"), payload.get("names"))

        return await self._run("doc.tags.of", op)

    @action("doc.tags.counts")
    async def doc_tags_counts(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tag_counts(
                ctx, _need(payload, "doctype"), q=payload.get("q", ""), filters=payload.get("filters"), limit=payload.get("limit", 20)
            )

        return await self._run("doc.tags.counts", op)

    @action("doc.tags.used")
    async def doc_tags_used(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tags_used(ctx, _need(payload, "doctype"))

        return await self._run("doc.tags.used", op)

    @action("doc.tags.many")
    async def doc_tags_many(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.tag_many(ctx, _need(payload, "doctype"), payload.get("names"), add=payload.get("add"), remove=payload.get("remove"))

        return await self._run("doc.tags.many", op)

    @action("doc.assignment.update")
    async def doc_assignment_update(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            fields = {k: v for k, v in payload.items() if k != "id"}
            return await self.request_collaboration.update_assignment(ctx, _need(payload, "id"), **fields)

        return await self._run("doc.assignment.update", op)

    @action("doc.assignments.mine")
    async def doc_assignments_mine(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_collaboration.mine(ctx, status=payload.get("status", "open"), limit=payload.get("limit", 100))

        return await self._run("doc.assignments.mine", op)

    @action("doc.files.list")
    async def doc_files_list(self, payload: dict) -> dict:
        """L'écran « Fichiers » : les fichiers que des documents lisibles par l'appelant citent (voir `file_library.py`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_file_library.list(
                ctx,
                doctype=payload.get("doctype"),
                q=payload.get("q"),
                order_by=payload.get("order_by", "creation"),
                descending=payload.get("order", "desc") != "asc",
                limit=payload.get("limit", 20),
                offset=payload.get("offset", 0),
            )

        return await self._run("doc.files.list", op)

    @action("doc.files.detach")
    async def doc_files_detach(self, payload: dict) -> dict:
        """Détacher par l'écriture ordinaire : `{attachment}` ou `{doctype, name, field, file_id, version}`."""

        async def op(ctx: RequestContext) -> dict:
            known = ("attachment", "doctype", "name", "field", "file_id", "version")
            extra = sorted(k for k in payload if k not in known)
            if extra:
                raise ValidationFailed(f"champs inconnus : {', '.join(extra)}", code="detach_target")
            return await self.request_file_library.detach(ctx, **{k: payload.get(k) for k in known})

        return await self._run("doc.files.detach", op)

    @action("doc.print.templates")
    async def doc_print_templates(self, payload: dict) -> dict:
        """Les gabarits d'impression d'un type, et si le moteur PDF est installé (voir `print_service.py`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_printer.templates(ctx, _need(payload, "doctype"))

        return await self._run("doc.print.templates", op)

    @action("doc.print")
    async def doc_print(self, payload: dict) -> dict:
        """L'aperçu HTML d'un document : droit de lecture et grant `print` du DocType."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_printer.render(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                template=payload.get("template"), letterhead=payload.get("letterhead"),
            )

        return await self._run("doc.print", op)

    @action("doc.print.pdf")
    async def doc_print_pdf(self, payload: dict) -> dict:
        """Le PDF, en base64 — un canal IPC transporte du JSON, pas des octets. `503 pdf_engine_missing` sans le paquet."""

        async def op(ctx: RequestContext) -> dict:
            content, filename = await self.request_printer.pdf(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                template=payload.get("template"), letterhead=payload.get("letterhead"),
            )
            return {"filename": filename, "content_type": "application/pdf", "size": len(content),
                    "pdf_base64": base64.b64encode(content).decode("ascii")}

        return await self._run("doc.print.pdf", op)

    @action("doc.print.override.get")
    async def doc_print_override_get(self, payload: dict) -> dict:
        """Ce que l'éditeur de gabarits ouvre (§10) : le gabarit, d'où il vient, et s'il est modifiable ici."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_printer.override(ctx, _need(payload, "doctype"), payload.get("template"))

        return await self._run("doc.print.override.get", op)

    @action("doc.print.override.save")
    async def doc_print_override_save(self, payload: dict) -> dict:
        """Enregistre le gabarit de l'organisation. Périmètre d'écriture TOTAL exigé sur le type."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.save_override(ctx, _need(payload, "doctype"), _need(payload, "template"))

        return await self._run("doc.print.override.save", op)

    @action("doc.print.override.delete")
    async def doc_print_override_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.printer.delete_override(ctx, _need(payload, "doctype"), payload.get("template"))

        return await self._run("doc.print.override.delete", op)

    @action("doc.print.preview")
    async def doc_print_preview(self, payload: dict) -> dict:
        """L'aperçu d'un gabarit NON enregistré : les mêmes contrôles qu'un enregistrement, et aucune écriture."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.preview(
                ctx, _need(payload, "doctype"), _need(payload, "name"), _need(payload, "template"), payload.get("letterhead")
            )

        return await self._run("doc.print.preview", op)

    @action("doc.print.preview.pdf")
    async def doc_print_preview_pdf(self, payload: dict) -> dict:
        """Le PDF d'un gabarit NON enregistré (le seul aperçu qui montre le fond PDF), en base64 comme `doc.print.pdf`."""

        async def op(ctx: RequestContext) -> dict:
            content, filename = await self.printer.preview_pdf(
                ctx, _need(payload, "doctype"), _need(payload, "name"), _need(payload, "template"), payload.get("letterhead")
            )
            return {"filename": filename, "content_type": "application/pdf", "size": len(content),
                    "pdf_base64": base64.b64encode(content).decode("ascii")}

        return await self._run("doc.print.preview.pdf", op)

    @action("doc.save")
    async def doc_save(self, payload: dict) -> dict:
        """Sans `name` : création (`new_name` : le nom choisi d'un DocType `naming: prompt`). Avec `name` : mise à jour, `version` obligatoire (D15)."""

        async def op(ctx: RequestContext) -> dict:
            doctype, data = _need(payload, "doctype"), _need(payload, "data")
            name = payload.get("name")
            if name is None:
                return {"doc": await self.request_documents.create(ctx, doctype, data, name=payload.get("new_name"))}
            return {"doc": await self.request_documents.update(ctx, doctype, name, data, payload.get("version"))}

        return await self._run("doc.save", op)

    @action("doc.submit")
    async def doc_submit(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.submit(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("version"))}

        return await self._run("doc.submit", op)

    @action("doc.transitions")
    async def doc_transitions(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.available_transitions(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.transitions", op)

    @action("doc.mappings")
    async def doc_mappings(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.available_mappings(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.mappings", op)

    @action("doc.map")
    async def doc_map(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.mapped_values(
                ctx, _need(payload, "doctype"), _need(payload, "source"), _need(payload, "name")
            )

        return await self._run("doc.map", op)

    @action("doc.transition")
    async def doc_workflow_transition(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.workflow_transition(
                ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("action"), payload.get("version"))}

        return await self._run("doc.transition", op)

    @action("doc.cancel")
    async def doc_cancel(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.cancel(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("version"))}

        return await self._run("doc.cancel", op)

    @action("doc.rename")
    async def doc_rename(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.rename(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("new_name"))}

        return await self._run("doc.rename", op)

    @action("doc.connections")
    async def doc_connections(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.connections(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.connections", op)

    @action("doc.bulk")
    async def doc_bulk(self, payload: dict) -> dict:
        """Une action sur plusieurs documents : `action` (`update`|`delete`|`submit`|`cancel`), `names`, `data` (pour `update`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.request_documents.bulk(ctx, _need(payload, "doctype"), payload.get("action"), payload.get("names"), data=payload.get("data"))

        return await self._run("doc.bulk", op)

    @action("doc.import")
    async def doc_import(self, payload: dict) -> dict:
        """Import CSV : `content` (le texte du fichier), `mode` (`insert` | `update`) ; un document par ligne, rapport ligne à ligne."""

        async def op(ctx: RequestContext) -> dict:
            return await import_csv(self.request_documents, ctx, _need(payload, "doctype"), payload.get("content"), payload.get("mode", "insert"))

        return await self._run("doc.import", op)

    @action("doc.devtools.check")
    async def devtools_check(self, payload: dict) -> dict:
        """Mode développeur : juger une définition de DocType comme au chargement, et rendre son YAML (rien n'est enregistré)."""

        async def op(ctx: RequestContext) -> dict:
            return devtools.check(self.documents, ctx, payload.get("definition"), enabled=self._developer)

        return await self._run("doc.devtools.check", op)

    @action("doc.amend")
    async def doc_amend(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.request_documents.amend(ctx, _need(payload, "doctype"), _need(payload, "name"))}

        return await self._run("doc.amend", op)

    @action("doc.trash.list")
    async def doc_trash_list(self, payload: dict) -> dict:
        return await self._run("doc.trash.list", lambda ctx: self.request_documents.trash(
            ctx, _need(payload, "doctype"), limit=payload.get("limit", 20), offset=payload.get("offset", 0)
        ))

    @action("doc.trash.restore")
    async def doc_trash_restore(self, payload: dict) -> dict:
        return await self._run("doc.trash.restore", lambda ctx: self.request_documents.restore(ctx, _need(payload, "doctype"), _need(payload, "id")))

    @action("doc.trash.purge")
    async def doc_trash_purge(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.request_documents.purge_trashed(ctx, _need(payload, "doctype"), _need(payload, "id"))
            return {}

        return await self._run("doc.trash.purge", op)

    @action("doc.delete")
    async def doc_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.request_documents.delete(ctx, _need(payload, "doctype"), _need(payload, "name"))
            return {}

        return await self._run("doc.delete", op)

    # ── Interne ───────────────────────────────────────────────
    async def _run(self, action_name: str, op: Callable[[RequestContext], Awaitable[dict]]) -> dict:
        try:
            ctx = RequestContext.from_ipc(self._settings)
            return ok(**await op(ctx))
        except DoctypeError as e:
            return error(e.message, e.code)
        except Exception as e:
            # Une erreur inattendue (base, bug) ne doit pas atteindre l'appelant : xcore renverrait
            # `str(e)`, soit ici le SQL et ses paramètres liés. On journalise côté serveur seulement.
            self.logger.error("action failed", action=action_name, error=repr(e))
            return error("Erreur interne", "internal_error")


def _stored_types(registry: DocTypeRegistry) -> Callable[[str], tuple[str, ...]]:
    """`plugin → ses types dont les documents sont en base` : ni une table de lignes (elle vit dans son parent), ni un type virtuel
    (ses documents sont ailleurs). C'est par eux qu'une tâche récurrente sait quelles organisations ce plugin concerne."""

    def of(plugin: str) -> tuple[str, ...]:
        found = []
        for name in registry.names():
            definition = registry.get(name).definition
            if definition.module == plugin and not definition.istable and definition.source is None:
                found.append(name)
        return tuple(found)

    return of


def _timezone(name: Any) -> ZoneInfo:
    """Fuseau des parties de date d'une série de numérotation (`doctype.timezone`, nom IANA)."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise ConfigurationError(f"doctype.timezone: fuseau inconnu {name!r} (attendu : nom IANA, ex. Europe/Paris)") from None


def _weakly(method: Callable[[], bool]) -> Callable[[], bool]:
    """Une méthode du plugin appelable sans retenir le plugin : une fois l'instance libérée, elle répond `False`."""
    ref = weakref.WeakMethod(method)  # type: ignore[arg-type]

    def call() -> bool:
        bound = ref()
        return bool(bound is not None and bound())

    return call


async def _done(**kw: Any) -> dict:
    return kw
