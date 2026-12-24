"""Classe `Plugin` d'xcore-doctype (appelée par le shim `plugin_dir/src/main.py`).

Tout l'état (registre, MetaData, service) est créé dans `on_load` et rendu dans `on_unload` (D8) :
au reload, xcore ne purge de `sys.modules` que le shim `xcore_plugin_xcore-doctype.*`, jamais ce package.
"""

from __future__ import annotations

import weakref
from dataclasses import replace

import os
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from xcore.sdk import AutoDispatchMixin, TrustedBase, error, ok

from xcore_doctype import __version__
from .api.apikeys import build_apikeys_router
from .api.desk import DeskSettings, build_desk_router
from xcore_doctype.features.desk_extensions import DeskExtensions
from .api.collab import build_collab_router
from .api.files import build_file_library_router, build_files_router, build_preferences_router, build_public_files_router
from xcore_doctype.features.apikeys import ApiKeyService
from .api.http import build_router
from .api.jobs import build_jobs_router
from .api.notification_rules import build_notification_rules_router
from .api.backups import build_backups_router
from .api.print import build_print_router
from xcore_doctype.security.context import (
    ContextSettings,
    resolve_scopes,
    RequestContext,
    install_api_key_auth_backend,
    register_api_key_resolver,
    remove_api_key_auth_backend,
    unregister_api_key_resolver,
)
from xcore_doctype.store.access import create_system_tables, ensure_async_database
from xcore_doctype.store.indexes import IndexKeeper
from xcore_doctype.store.rls import ensure_rls
from xcore_doctype.store.tables import SystemTables, build_system_tables
from .document import TenantDocumentProxy, TenantServiceProxy
from xcore_doctype.document import DocumentService, SystemReaders
from xcore_doctype.document.writer import DocumentWriters
from xcore_doctype.features.files.file_library import FileLibrary
from xcore_doctype.features.files.file_service import FileService
from xcore_doctype.features.backups.service import BackupService
from xcore_doctype.features.instance.nightly import Nightly, NightlySettings
from xcore_doctype.features.jobs import DEFAULT_KEEP_DAYS, JobService, keep_days_setting
from xcore_doctype.features.printing.print_service import DataPrinters, PrintService
from xcore_doctype.features.files.files import BlobStore, LocalBlobStore, UrlSigner
from xcore_doctype.core.errors import ConfigurationError, DoctypeError
from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.security.directory import DEFAULT_ACTION, DEFAULT_PLUGIN, DEFAULT_TTL, Directory, NoDirectory, XauthDirectory
from xcore_doctype.security.grants import GrantCatalog
from xcore_doctype.features.notifications.channels import ChannelNotifier, ChannelRegistry
from xcore_doctype.features.workflows.flows import FlowLauncher, NoFlows
from xcore_doctype.features.notifications.realtime import NoRealtime, Realtime, RealtimeNotifier
from xcore_doctype.features.notifications.notifier import DEFAULT_ACTION as NOTIFY_ACTION, DEFAULT_PLUGIN as NOTIFY_PLUGIN, NoNotifier, Notifier, XauthNotifier
from xcore_doctype.features.notifications.plugin_notifier import PluginNotifier
from xcore_doctype.security.user_permissions import make_user_permission_hooks
from xcore_doctype.features.notifications.notification_rules import (
    EMAIL_SWITCHED_OFF, RULE_HOOK, RULE_NAME_HOOK, ExtensionMailer, Mailer, NoMailer, NotificationRules, make_rule_hook, make_rule_name_hook,
)
from xcore_doctype.features.auto_assignments import AutoAssignments, RULE_HOOK as ASSIGNMENT_RULE_HOOK, make_assignment_rule_hook
from xcore_doctype.features.automations import Automations
from xcore_doctype.features.recurring_documents import RecurringDocuments, RULE_HOOK as RECURRENCE_RULE_HOOK, RUN_HOOK as RECURRENCE_RUN_HOOK, make_recurring_rule_hook, make_recurring_run_hook
from xcore_doctype.features.email_reports import EmailReports, RULE_HOOK as EMAIL_REPORT_RULE_HOOK, TASK_NAME as EMAIL_REPORT_TASK, make_email_report_hook
from xcore_doctype.features.preferences import Preferences
from xcore_doctype.features.error_texts import localized_errors
from xcore_doctype.features.translations import default_language
from xcore_doctype.document.hooks import ActionHooks, HookRegistry, HookSettings
from xcore_doctype.core.registry import DocTypeChannel, DocTypeRegistry
from xcore_doctype.security.sealing import Sealer
from xcore_doctype.security.scopes import ScopeProviders
from xcore_doctype.features.sources import DocumentSources


from .api.actions.meta import _MetaActions
from .api.actions.doc import _DocActions
from .api.actions.tags import _TagActions
from .api.actions.shares import _ShareActions
from .api.actions.views import _ViewActions
from .api.actions.trash import _TrashActions
from .api.actions.printing import _PrintActions
from .api.actions.overrides import _OverrideActions
from .api.actions.flow_nodes import _FlowNodeActions
from .api.actions.backups import _BackupActions
from .api.actions.notification_rules import _NotificationRuleActions
from .api.actions.misc import _MiscActions
from xcore_doctype.api.actions._base import (
    CHANNELS_SERVICE,
    DOCUMENTS_SERVICE,
    GRANTS_SERVICE,
    HOOKS_SERVICE,
    JOBS_SERVICE,
    NOTIFIER_SERVICE,
    PRINT_SERVICE,
    REGISTRY_SERVICE,
    SCOPES_SERVICE,
    SOURCES_SERVICE,
    WRITER_SERVICE,
    XPULSE,
)


BOOTED = "xcore.plugins.booted"  # l'hôte a chargé tous ses plugins


class Plugin(_MetaActions, _DocActions, _TagActions, _ShareActions, _ViewActions, _TrashActions, _PrintActions, _OverrideActions, _FlowNodeActions, _BackupActions, _NotificationRuleActions, _MiscActions, AutoDispatchMixin, TrustedBase):
    registry: DocTypeRegistry | None = None
    hook_registry: HookRegistry | None = None
    grant_catalog: GrantCatalog | None = None
    collaboration: CollaborationService | None = None
    _developer: bool = False  # `doctype.desk.developer_mode` (devtools.py) : fermé tant que le manifeste ne l'ouvre pas
    file_library: FileLibrary | None = None
    printer: PrintService | None = None
    jobs: JobService | None = None
    index_keeper: IndexKeeper | None = None
    nightly: Nightly | None = None
    _booted: Any = None
    backups: BackupService | None = None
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
        mailer: Mailer = NoMailer() if email else NoMailer(EMAIL_SWITCHED_OFF)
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
        # Les périmètres des plugins (#96) : le service se remplit à leur `on_load`, chaque porte le résout.
        scopes = ScopeProviders(self.logger)
        self._settings = replace(ContextSettings.from_plugin_config(config), scopes=scopes)
        self.ctx.services[SCOPES_SERVICE] = scopes

        db = self.get_service("db")
        dialect = await ensure_async_database(db)  # D11 : échoue ici, clairement, sinon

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

        language = default_language(block)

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
        self.documents.default_language = language
        # Chaque porte publique rejoue sur le registre compilé pour l'organisation de l'appel (DocTypes d'organisation) ; les attributs
        # du service (`files`, `notifications`…) restent sur le service, le proxy les délègue.
        self.documents = TenantDocumentProxy(self.documents)
        store = self._blob_store(block.get("files"))  # le même stockage pour les fichiers et pour les archives de sauvegarde
        file_service = FileService(self.documents, store, self._url_signer(block.get("files")))
        self.request_documents = TenantDocumentProxy(self.documents)
        tenant_files = TenantServiceProxy(file_service, self.documents)
        self.documents.files = file_service  # pour libérer les fichiers qu'un document ne cite plus
        desk = DeskSettings.from_plugin_config(config)
        self._developer = desk.developer_mode
        desk_extensions = DeskExtensions(desk.extensions, self.logger)  # D28 : ce que les plugins livrent au Desk, filtré par l'opérateur
        # Deux routeurs frères : l'API exige une identité sur chaque route, le Desk est public (fichiers statiques seulement).
        # Ce qu'une route de l'API refuse part dans la langue de la requête. Le Desk et les fichiers publics, hors de `api`, n'ont rien à dire.
        spoken = [Depends(localized_errors(self.documents.translations))]
        api = APIRouter(dependencies=spoken)
        root = APIRouter()
        api.include_router(build_router(self.documents, self._settings, developer=desk.developer_mode, desk_extensions=desk_extensions))
        api.include_router(build_files_router(tenant_files, self._settings))  # téléverser, liens signés : une identité est exigée
        self.documents.realtime = self._realtime(block.get("realtime"))
        self.documents.flows = self._flows(block.get("flows"))  # ce qui suit une transition (`flow:` dans le workflow), chez xflow
        directory = self._directory(block.get("directory"))
        bell = RealtimeNotifier(self._notifier(block.get("notifications")), self.documents.realtime)
        self.channels = ChannelRegistry(self.logger)
        notifier = ChannelNotifier(bell, self.channels, directory)  # assignations, mentions, partages : la cloche, puis les canaux qui écoutent tout
        collab = CollaborationService(self.documents, file_service, directory, notifier)
        self.request_collaboration = TenantServiceProxy(collab, self.documents)
        self.ctx.services[NOTIFIER_SERVICE] = PluginNotifier(notifier, directory, self.logger)  # un plugin prévient quelqu'un
        # Les règles de notification de l'organisation (DocType `Notification Rule` du plugin `system`) : cloche et e-mail, après le commit.
        rules = NotificationRules(self.documents, directory=directory, notifier=bell, channels=self.channels, logger=self.logger,
                                  **self._rule_delivery(block.get("notifications")))
        self.documents.notifications = rules
        hook_registry.register(RULE_HOOK, make_rule_hook(self.documents, self.channels), owner=self.ctx.name)
        hook_registry.register(RULE_NAME_HOOK, make_rule_name_hook(self.documents), owner=self.ctx.name)
        api.include_router(build_notification_rules_router(rules, self._settings))  # ce que le formulaire propose, et l'essai d'une règle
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
        api.include_router(build_collab_router(self.request_collaboration, self._settings))  # commentaires, assignations, pièces jointes
        self.file_library = FileLibrary(self.documents, collab)
        self.request_file_library = TenantServiceProxy(self.file_library, self.documents)
        api.include_router(build_file_library_router(self.request_file_library, self._settings))  # l'écran « Fichiers » : lister, détacher
        api.include_router(build_preferences_router(Preferences(self.documents, file_service), self._settings))  # nom, logo, couleur de l'organisation
        self.printer = PrintService(self.documents, file_service)
        # Les sauvegardes (process/sauvegarde.md) : les archives vivent dans le MÊME stockage que les fichiers, sous `backups/<tenant>`.
        self.backups = BackupService(self.documents, store, version=__version__, timezone=_timezone(block.get("timezone", "UTC")), logger=self.logger)
        api.include_router(build_backups_router(self.backups, self._settings, instance=_weakly(self._nightly_summary)))
        self.request_printer = TenantServiceProxy(self.printer, self.documents)
        api.include_router(build_print_router(self.request_printer, self._settings))  # imprimer : aperçu HTML et PDF (process/impression.md)
        root.include_router(api)
        root.include_router(build_public_files_router(file_service))  # servir : la signature de l'URL fait foi (pas de jeton dans une balise <img>)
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
        # Les index que les DocTypes déclarent (`indexes:`) : posés en tâche de fond après chaque chargement, jamais pendant (indexes.py).
        self.index_keeper = IndexKeeper(db, dialect, lambda: [registry.get(n).definition for n in registry.names()], self.logger, rls=rls, hold=30.0)
        self._booted = self.index_keeper.booted  # une seule référence : `unsubscribe` compare par identité, et chaque accès à une méthode en crée une
        self.ctx.events.subscribe(BOOTED, self._booted)
        self.documents.on_types = self.index_keeper.request
        self.index_keeper.request()
        nightly = NightlySettings.read(block.get("nightly_backup"))
        if nightly is not None:  # l'instance entière, chaque nuit (features/instance/nightly.py)
            self.nightly = Nightly(
                Path.cwd(), nightly, timezone=_timezone(block.get("timezone", "UTC")), logger=self.logger, mailer=self._alert_mailer(nightly),
                # La nuit, personne ne lit : l'alerte s'écrit dans la langue de l'installation (`doctype.language`).
                say=lambda text: self.documents.translations.error(self.documents.default_language, text),
            )
            self.nightly.start()
        # ...et y apportent leurs propres DocTypes (module == leur nom, voir registry.DocTypeChannel).
        self.ctx.services[REGISTRY_SERVICE] = DocTypeChannel(
            registry, self.logger, unique_check=self.documents.ensure_unique_clean, desk=desk_extensions,
            translations=self.documents.translations, flows=self.documents.flow_catalog, on_types=self.index_keeper.request,
        )
        self.documents.translations.load_dir(self.ctx.name, Path(__file__).resolve().parent / "translations")  # les messages du moteur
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
            # Une tâche ordinaire finie reste lisible `doctype.jobs.keep_days` jours (90), puis sort du journal ; `false` : jamais.
            keep_days=_job_keep_days(jobs_block.get("keep_days", DEFAULT_KEEP_DAYS)),
        )
        recurring_documents = RecurringDocuments(self.documents, logger=self.logger)
        self.jobs.register("system", "recurring_documents", recurring_documents.run, daily_at="02:30", keep_days=30)
        email_reports = EmailReports(self.documents, registry.reports(), email_service, directory, logger=self.logger)
        self.jobs.register("system", EMAIL_REPORT_TASK.rsplit(".", 1)[1], email_reports.run, daily_at="03:30", keep_days=30)
        self.documents.jobs = self.jobs
        self.ctx.services[JOBS_SERVICE] = self.jobs
        # Une politique de sauvegarde n'est pas une tâche : UNE tâche récurrente relit les politiques de l'organisation et n'exécute
        # que celles dont l'échéance est venue (le rythme est porté par la politique). Elle vise la tâche `system` : le moteur ne
        # sauvegarde que les organisations qui ont des documents du plugin `system` (où vivent `Backup` et `Backup Policy`).
        self.jobs.register("system", "backup", self.backups.scheduled, every=3600, keep_days=30)
        # La sauvegarde demandée MAINTENANT (le bouton de l'écran) est aussi une tâche : une archive est un calcul de plusieurs
        # secondes, et une organisation chargée dépassait le délai d'un appel. `max_attempts=1` : un essai raté laisse déjà sa
        # ligne `Backup` en « Échec », et réessayer produirait une seconde archive au lieu de reprendre la première.
        self.backups.jobs = self.jobs  # le service de tâches naît après le service de sauvegarde (motif de `documents.jobs`)
        self.jobs.register("system", "backup_now", self.backups.queued, max_attempts=1, timeout=3600.0)
        root.include_router(build_jobs_router(self.jobs, self._settings), dependencies=spoken)
        # Clés d'API (apikeys.py) : la gestion en routes `/api-keys`, et le résolveur qui fait d'un `Bearer xdtk_…` un principal
        # sur TOUTES les routes HTTP (le `http_context` de chaque routeur passe par lui).
        self.api_keys = ApiKeyService(db, self._tables, caller=self.ctx.caller, plugin_name=self.ctx.name, logger=self.logger)
        register_api_key_resolver(self.api_keys.principal)
        # xcore 2.11 résout le principal au middleware, avant les routes : sans ce relais une clé serait refusée en 401.
        self._api_key_auth = install_api_key_auth_backend(self.api_keys.principal_by_token)
        root.include_router(build_apikeys_router(self.api_keys, self._settings), dependencies=spoken)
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

    def _alert_mailer(self, nightly: NightlySettings) -> ExtensionMailer | None:
        """Le facteur de l'alerte de sauvegarde : l'extension `ext.email` de l'hôte. Il ne dépend PAS de `doctype.notifications.email`, qui
        coupe les e-mails des règles d'une organisation : prévenir l'opérateur que ses sauvegardes échouent est une autre affaire."""
        if not nightly.alert_email:
            return None
        try:
            service = self.get_service("ext.email")
        except Exception:  # noqa: BLE001 - pas d'extension : l'écran des sauvegardes le dit, à côté de l'adresse
            service = None
        if service is None or not callable(getattr(service, "send", None)):
            self.logger.warning("instance backup alerts will not be sent: no ext.email extension", to=list(nightly.alert_email))
            return None
        return ExtensionMailer(service, logger=self.logger)

    def _nightly_summary(self) -> dict[str, Any] | None:
        return self.nightly.summary() if self.nightly is not None else None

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
        remove_api_key_auth_backend(getattr(self, "_api_key_auth", None))
        self._api_key_auth = None
        unregister_api_key_resolver()
        self.api_keys = None
        if self.nightly is not None:
            await self.nightly.close()
            self.nightly = None
        if self.index_keeper is not None:
            self.ctx.events.unsubscribe(BOOTED, self._booted)
            self._booted = None
            await self.index_keeper.close()
            self.index_keeper = None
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
            self.ctx.services.pop(NOTIFIER_SERVICE, None)
        if self.registry is not None:
            self.registry.clear()
        if self.hook_registry is not None:
            self.hook_registry.clear()
            self.ctx.services.pop(HOOKS_SERVICE, None)
        if self._settings is not None:
            self._settings.scopes.clear()
            self.ctx.services.pop(SCOPES_SERVICE, None)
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

    async def _run(self, action_name: str, op: Callable[[RequestContext], Awaitable[dict]]) -> dict:
        try:
            ctx = await resolve_scopes(self._settings, RequestContext.from_ipc(self._settings))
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


def _job_keep_days(value: Any) -> int | None:
    try:
        return keep_days_setting(value)
    except ValueError as e:
        raise ConfigurationError(str(e)) from None


def _weakly(method: Callable[[], Any]) -> Callable[[], Any]:
    """Une méthode du plugin appelable sans retenir le plugin : une fois l'instance libérée, elle répond `None`."""
    ref = weakref.WeakMethod(method)  # type: ignore[arg-type]

    def call() -> Any:
        bound = ref()
        return bound() if bound is not None else None

    return call


async def _done(**kw: Any) -> dict:
    return kw
