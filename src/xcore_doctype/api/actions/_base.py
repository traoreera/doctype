"""Briques partagées des actions `@action` : `_need` et les noms de services exportés.

Déplacées de `plugin.py` pour que les mixins d'actions n'aient pas à importer
le module plugin (cycle d'imports)."""

from typing import Any

from xcore_doctype.core.errors import ValidationFailed


HOOKS_SERVICE = "doctype_hooks"  # service exporté : `self.get_service("doctype_hooks").register(...)`
SCOPES_SERVICE = "doctype_scopes"  # service exporté : les périmètres par utilisateur d'un plugin, `.register(plugin, "<plugin>.<nom>", coroutine)`
GRANTS_SERVICE = "doctype_grants"  # service exporté : `self.get_service("doctype_grants").for_plugin(nom)`
CHANNELS_SERVICE = "doctype_channels"  # service exporté : les canaux de notification des plugins (WhatsApp, SMS…), voir channels.py
NOTIFIER_SERVICE = "doctype_notifier"  # service exporté : prévenir des membres (cloche), `await .notify(tenant, [id ou e-mail], title=…, link=…)`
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
