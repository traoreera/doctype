"""Le service de sauvegarde : construire une archive, la sceller, la ranger, la relire, la restaurer (process/sauvegarde.md §1-§6).

Deux DocTypes du plugin `system` portent la trace de ce que fait ce service, et rien d'autre :

- `Backup` : une archive produite (politique d'origine, date, taille, état, et l'objet de stockage qui la contient) ;
- `Backup Policy` : quand et comment sauvegarder (rythme, rétention, phrase secrète).

Le service écrit TOUJOURS en contexte SYSTÈME (`RequestContext.system`) : une sauvegarde n'appartient à personne et doit lire
tout ce que l'organisation a écrit, y compris ce que l'appelant ne lit pas. Les DROITS, eux, se jugent AVANT : lancer une
sauvegarde demande de pouvoir créer un `Backup`, restaurer et purger demandent d'écrire sur `Backup` (le même geste qu'un
administrateur de l'organisation). Une restauration remplit une organisation VIERGE : elle ne touche jamais aux droits des
utilisateurs, elle remet des documents.

La tâche récurrente `system.backup` (enregistrée par le plugin moteur) passe ici à chaque tour : elle relit les politiques
actives de l'organisation courante et n'exécute que celles dont l'échéance est venue. Le rythme est porté par la politique
(`every_minutes` ou `daily_at`), pas par une tâche par politique — `register` est lié au cycle de vie du plugin, on ne peut
pas créer une tâche à l'exécution.
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta, tzinfo
from secrets import token_urlsafe  # la bibliothèque standard : le `secrets.py` de cette feature n'est atteignable qu'en `.secrets`
from typing import Any, Callable, Mapping

from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.core.fieldtypes import format_instant
from xcore_doctype.document.tx import SystemReaders
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.permissions import Scope, require, scope_for

from . import crypto
from .archive import ArchiveError, ForeignArchive, build_archive, restore_archive
from .secrets import BackupSecrets

BACKUP = "Backup"
POLICY = "Backup Policy"

# La tâche de fond d'une sauvegarde demandée MAINTENANT (le bouton de l'écran), à côté de la tâche récurrente `system.backup`
# qui relit les politiques. Déclarée depuis `plugin.py`, où vit le service de tâches.
MANUAL_TASK = "system.backup_now"

# Les phrases en attente d'une tâche, en MÉMOIRE DE PROCESSUS (voir `run_later`). Bornées : une phrase dont la tâche n'a jamais
# tourné n'a pas à s'accumuler. On jette la plus ancienne, jamais la plus récente — c'est celle qu'on vient de promettre.
MAX_PENDING_SECRETS = 32


# Sous les 10 Mo que le stockage livré accepte par défaut, en-tête du zip compris.
PART_BYTES = 8 * 1024 * 1024


def _wrap(entry: str, content: bytes) -> bytes:
    """Un zip d'UNE entrée, sans compression : le contenu est chiffré, il ne se réduit pas."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(entry, content)
    return buffer.getvalue()


def _unwrap(content: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return zf.read(zf.namelist()[0])


def _parts_of(data: Mapping[str, Any]) -> list[dict[str, str]]:
    """Les objets d'une archive, dans l'ordre. Une ligne d'avant les morceaux n'en désigne qu'un, l'archive elle-même."""
    listed = data.get("parts") or [{"blob_id": data.get("blob_id"), "stored_name": data.get("stored_name")}]
    return [{"blob_id": str(p.get("blob_id") or ""), "stored_name": str(p.get("stored_name") or "")} for p in listed]


def _namespace(tenant: str) -> str:
    """Où vivent les archives d'une organisation : un espace à part, ni les fichiers d'un champ, ni ceux d'un autre tenant."""
    return f"backups/{tenant}"


class BackupService:
    """Les quatre gestes de la sauvegarde, et l'ordonnancement d'une politique."""

    def __init__(
        self,
        documents: Any,
        store: Any,
        *,
        version: str,
        timezone: tzinfo,
        logger: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._documents = documents
        self._store = store
        self._version = version
        self._tz = timezone
        self._log = logger
        self._now = clock or (lambda: datetime.now(self._tz))
        self._secrets = BackupSecrets(SystemReaders(documents))
        # Posé par `plugin.py` APRÈS la création du service de tâches (il naît plus tard) : le motif de `documents.jobs`.
        self.jobs: Any | None = None
        self._pending: dict[str, str] = {}

    # ── Sauvegarder ──────────────────────────────────────────
    async def run(self, ctx: RequestContext, *, policy: str | None = None, passphrase: str | None = None) -> dict[str, Any]:
        """Construit, scelle et range une archive ; en garde la trace dans `Backup`. Rend le document créé.

        `policy` : la politique qui commande ce run (sa phrase secrète et sa rétention) ; sans elle, un run manuel, et la phrase
        vient de `passphrase` — jamais de la base. Un échec de construction est enregistré (`status: Échec`) puis relevé : l'appelant
        (route ou tâche) sait que le run a échoué, et la trace dit pourquoi.
        """
        if not ctx.is_system:
            require(scope_for(self._documents._doctype(BACKUP).definition, ctx, "create"))
        tenant = ctx.tenant_id
        system = RequestContext.system(tenant, "backup")
        started = self._now()
        keep_last = 0
        if policy is not None:
            record = await self._documents.get(system, POLICY, policy)
            keep_last = int(record["data"].get("keep_last") or 0)
            phrase = passphrase if passphrase is not None else await self._secrets.policy_passphrase(tenant, policy)
        else:
            phrase = passphrase if passphrase is not None else ""
        BackupSecrets.check(phrase)

        namespace = _namespace(tenant)
        parts: list[dict[str, str]] = []
        try:
            async with self._documents._query(system) as q:
                plain = await build_archive(q, self._store, tenant, engine_version=self._version, now=started)
            sealed = await crypto.seal_async(plain, phrase)
            filename = f"backup-{started.astimezone(UTC):%Y%m%d-%H%M%S}.xdtbk"
            await self._put(sealed, filename, namespace, parts)
            created = await self._documents.create(
                system,
                BACKUP,
                {
                    "policy": policy or "",
                    "created_at": format_instant(started),
                    "status": "Succès",
                    "size_bytes": len(sealed),
                    **parts[0],
                    "namespace": namespace,
                    **({"parts": parts} if self._knows_parts() else {}),
                },
            )
        except Exception as e:
            await self._drop(parts, namespace)
            await self._record_failure(system, policy, started, e)
            raise
        if keep_last > 0:
            await self._prune(system, policy, keep_last)
        return created

    # ── Sauvegarder EN TÂCHE DE FOND ─────────────────────────
    async def run_later(self, ctx: RequestContext, *, policy: str | None = None, passphrase: str | None = None) -> dict[str, Any]:
        """Dépose la sauvegarde en tâche de fond et rend la TÂCHE (l'écran suit son état). Les droits sont jugés ICI, maintenant.

        Pourquoi une tâche : une archive est un calcul de plusieurs secondes et une organisation chargée dépasse le délai d'un
        appel (`resources.timeout_seconds: 30` du manifeste). Depuis que le calcul a quitté la boucle d'événements
        (`offload.py`), le serveur ne gèle plus — mais la REQUÊTE, elle, attendait toujours la fin. Elle ne l'attend plus.

        **La phrase ne va JAMAIS dans le payload**, parce qu'un payload est écrit dans `xdt_job`, donc dans la base, et que
        `secrets.py` promet le contraire d'une phrase apportée par une requête. Elle reste en mémoire de CE processus, sous un
        jeton opaque que le payload transporte à sa place. Conséquence assumée, et c'est la bonne : un redémarrage entre le
        dépôt et l'exécution perd la phrase, et la tâche le DIT au lieu de produire une archive scellée par autre chose. La
        phrase d'une politique, elle, est déjà scellée au repos : sa tâche survit à tout.

        `key` : tant qu'une sauvegarde de la même politique (ou une manuelle) est active, on rend CELLE-LÀ au lieu d'en lancer
        une seconde — deux archives simultanées de la même organisation ne font que doubler le travail et le pic mémoire.
        """
        if self.jobs is None:
            raise ValidationFailed(
                "Les tâches de fond ne tournent pas sur ce serveur : la sauvegarde ne peut pas être déposée",
                code="backup_jobs_unavailable",
            )
        if not ctx.is_system:
            require(scope_for(self._documents._doctype(BACKUP).definition, ctx, "create"))
        token = ""
        if passphrase is not None:
            BackupSecrets.check(passphrase)
            token = token_urlsafe(24)
        elif policy is None:
            BackupSecrets.check(None)  # ni phrase ni politique : le même refus qu'un run manuel sans phrase
        if token:
            self._remember(token, str(passphrase))
        job = await self.jobs.enqueue(
            ctx.tenant_id,
            MANUAL_TASK,
            {"policy": policy or "", "secret": token},
            key=f"backup:{policy or '*'}",
            owner=ctx.owner_id,
        )
        if token and job.get("created") is False:
            self._pending.pop(token, None)  # une sauvegarde tourne déjà : cette phrase ne servira pas, elle ne reste pas en mémoire
        return job

    async def queued(self, job: Any) -> dict[str, Any]:
        """La tâche déposée par `run_later` : une sauvegarde, celle que le payload décrit."""
        policy = str(job.payload.get("policy") or "") or None
        token = str(job.payload.get("secret") or "")
        phrase = self._pending.pop(token, None) if token else None
        if token and phrase is None:
            raise ValidationFailed(
                "La phrase d'une sauvegarde lancée à la main ne va jamais en base : le serveur a redémarré depuis le dépôt, "
                "relancez la sauvegarde",
                code="backup_secret_lost",
            )
        created = await self.run(RequestContext.system(job.tenant_id, "backup"), policy=policy, passphrase=phrase)
        return {"backup": created["name"]}

    def _remember(self, token: str, phrase: str) -> None:
        if len(self._pending) >= MAX_PENDING_SECRETS:
            del self._pending[next(iter(self._pending))]
        self._pending[token] = phrase

    async def scheduled(self, job: Any) -> dict[str, Any]:
        """Le tour d'une tâche récurrente : ce qui est DÛ dans cette organisation, une politique à la fois.

        Une politique qui échoue n'arrête pas les autres (elle a sa trace `Échec`) ; la tâche, elle, ne relève rien — elle a fait son
        travail, l'échec est enregistré. Le rythme est celui de la politique, jugé sur la dernière ligne `Backup` (un échec compte
        comme un essai : on ne réessaie pas toutes les minutes une phrase absente).
        """
        if not self._documents._registry.has(POLICY):
            return {"policies": 0, "ran": 0}
        tenant = job.tenant_id
        system = RequestContext.system(tenant, "backup")
        now = self._now()
        policies = await self._policies(system)
        ran = 0
        for record in policies:
            if not await self._due(system, record["name"], record["data"], now):
                continue
            try:
                await self.run(system, policy=record["name"])
                ran += 1
            except Exception as e:  # noqa: BLE001 - une politique cassée ne doit pas empêcher les autres de tourner
                if self._log is not None:
                    self._log.error("backup policy failed", tenant=tenant, policy=record["name"], error=repr(e))
        return {"policies": len(policies), "ran": ran}

    async def _policies(self, system: RequestContext) -> list[dict[str, Any]]:
        return await self._documents.find(system, POLICY, None, order_by="name", limit=100_000)

    async def _last_run(self, system: RequestContext, policy: str) -> datetime | None:
        rows = await self._documents.find(system, BACKUP, {"policy": policy}, order_by="created_at", descending=True, limit=1)
        if not rows:
            return None
        return _moment(rows[0]["data"].get("created_at"))

    async def _due(self, system: RequestContext, name: str, data: Mapping[str, Any], now: datetime) -> bool:
        if not bool(data.get("enabled", True)):
            return False
        every = int(data.get("every_minutes") or 0)
        last = await self._last_run(system, name)
        if every > 0:
            return last is None or now - last >= timedelta(minutes=every)
        at = _hhmm(str(data.get("daily_at") or "02:30"))
        local = now.astimezone(self._tz)
        if last is None:
            return (local.hour, local.minute) >= (at[0], at[1])
        last_local = last.astimezone(self._tz)
        candidate = last_local.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
        if candidate <= last_local:
            candidate += timedelta(days=1)
        return local >= candidate

    def said(self, ctx: RequestContext, message: str) -> str:
        """Un message écrit en français, dans la langue de qui le lit."""
        return self._documents.translations.error(ctx.language, message)

    # ── Relire, restaurer, purger ────────────────────────────
    async def download(self, ctx: RequestContext, name: str) -> tuple[str, bytes]:
        """Le contenu scellé d'une archive, et son nom de fichier. Lire l'archive demande de lire la ligne `Backup`."""
        record = await self._documents.get(ctx, BACKUP, name)
        data = record["data"]
        if data.get("status") != "Succès" or not data.get("blob_id"):
            raise ValidationFailed(f"La sauvegarde {name!r} n'a pas d'archive : elle a échoué", code="backup_empty")
        namespace = str(data.get("namespace") or "")
        if namespace != _namespace(ctx.tenant_id):
            # Une ligne forgée qui pointerait vers les archives d'une AUTRE organisation : on ne la sert pas.
            raise ValidationFailed(f"La sauvegarde {name!r} ne désigne pas le stockage de cette organisation", code="backup_foreign")
        pieces = []
        for part in _parts_of(data):
            content = await self._store.read(part["blob_id"], namespace, part["stored_name"] or None)
            if content is None:
                raise ValidationFailed(f"Le fichier de la sauvegarde {name!r} est absent du stockage", code="backup_missing")
            pieces.append(_unwrap(content) if part["stored_name"].endswith(".zip") else content)
        return f"{name}.xdtbk", b"".join(pieces)

    async def restore(
        self, ctx: RequestContext, *, content: bytes, passphrase: str, allow_foreign: bool = False
    ) -> dict[str, Any]:
        """Ouvre une archive et remplit une organisation VIERGE avec son contenu. Exige d'écrire sur `Backup`.

        Le refus d'une cible non vide vient d'`archive.restore_archive` : il intervient AVANT toute écriture, blobs compris.
        `allow_foreign` : reprendre l'archive d'une AUTRE organisation, refusé par défaut (voir `restore_archive`). Le cas est
        JOURNALISÉ quand il est accepté : repeupler une organisation avec les documents d'une autre ne doit pas être muet.
        """
        require(scope_for(self._documents._doctype(BACKUP).definition, ctx, "write"))
        BackupSecrets.check(passphrase)
        try:
            plain = await crypto.open_async(content, passphrase)
        except crypto.BackupCryptoError as e:
            raise ValidationFailed(str(e), code="backup_unreadable") from None
        system = RequestContext.system(ctx.tenant_id, "restore")
        saved: list[tuple[str, str, str]] = []
        try:
            async with self._documents._query(system) as q:
                report = await restore_archive(q, self._store, ctx.tenant_id, plain, allow_foreign=allow_foreign, saved=saved)
        except ForeignArchive as e:
            # Un code à part : ce n'est pas une archive abîmée, et l'écran doit pouvoir proposer de confirmer.
            raise ValidationFailed(str(e), code="backup_foreign_tenant") from None
        except ArchiveError as e:
            await self._undo(saved)
            raise ValidationFailed(str(e), code="backup_unreadable") from None
        except Exception:
            await self._undo(saved)
            raise
        self._documents.on_types()  # la reprise a pu écarter un index que d'anciennes valeurs dépassaient
        if allow_foreign and self._log is not None:
            self._log.info("backup restored from another organisation", tenant=ctx.tenant_id, actor=ctx.owner_id)
        return report.as_dict()

    async def purge(self, ctx: RequestContext, name: str) -> None:
        """Retire une archive : sa ligne `Backup` et l'objet de stockage qu'elle désigne."""
        record = await self._documents.get(ctx, BACKUP, name)
        require(scope_for(self._documents._doctype(BACKUP).definition, ctx, "delete"))
        await self._remove(RequestContext.system(ctx.tenant_id, "backup"), name, record["data"])

    # ── Coulisses ────────────────────────────────────────────
    async def _prune(self, system: RequestContext, policy: str, keep_last: int) -> None:
        """Ne garde que les `keep_last` archives les plus récentes de cette politique (les autres partent, blob compris)."""
        rows = await self._documents.find(system, BACKUP, {"policy": policy}, order_by="created_at", descending=True, limit=100_000)
        for row in rows[keep_last:]:
            await self._remove(system, row["name"], row["data"])

    async def _remove(self, system: RequestContext, name: str, data: Mapping[str, Any]) -> None:
        # Suppression DIRECTE (ni corbeille ni historique) : une archive élaguée n'est pas un document qu'on restaure, et sa ligne
        # ne doit pas revenir hanter l'écran. Le blob d'abord absent est sans conséquence (on tolère un objet déjà parti).
        async with self._documents._query(system) as q:
            await q.delete(BACKUP, name, scope=Scope.everything("delete"))
        if data.get("blob_id") and data.get("namespace"):
            await self._drop(_parts_of(data), str(data["namespace"]))

    def _knows_parts(self) -> bool:
        """Le DocType `Backup` INSTALLÉ connaît-il `parts` ? Un moteur mis à jour sans relancer l'installation garde l'ancien."""
        return "parts" in self._documents._doctype(BACKUP).definition.field_map

    async def _put(self, sealed: bytes, filename: str, namespace: str, parts: list[dict[str, str]]) -> None:
        """Range l'archive scellée, en morceaux de `PART_BYTES`, chacun dans un vrai `.zip` ; `parts` reçoit chacun dès qu'il est écrit.

        Le stockage est celui de l'hôte, avec SES règles : l'extension livrée refuse par défaut `.xdtbk` et tout fichier de plus de 10 Mo. Vu sur une
        vraie installation : aucune sauvegarde ne se faisait. Un `.zip` de 8 Mo passe partout, et s'ouvre sans nous."""
        total = max(1, -(-len(sealed) // PART_BYTES))
        if total > 1 and not self._knows_parts():
            raise ValidationFailed(
                "Cette sauvegarde demande la dernière version du plugin `system` : relancez `xcore-doctype upgrade`", code="backup_upgrade_needed"
            )
        for n in range(total):
            piece = sealed[n * PART_BYTES : (n + 1) * PART_BYTES]
            entry = filename if total == 1 else f"{filename}.{n + 1:03}"
            blob = await self._store.save(_wrap(entry, piece), f"{entry}.zip", namespace)
            parts.append({"blob_id": str(blob.file_id), "stored_name": str(blob.stored_name)})

    async def _drop(self, parts: list[dict[str, str]], namespace: str) -> None:
        """Retire les morceaux d'une archive. Un objet orphelin vaut mieux qu'une ligne qui pointe dans le vide : un échec se journalise."""
        await self._undo([(part["blob_id"], namespace, part["stored_name"]) for part in parts])

    async def _undo(self, saved: list[tuple[str, str, str]]) -> None:
        for blob_id, namespace, stored_name in saved:
            try:
                await self._store.delete(blob_id, namespace, stored_name or None)
            except Exception as e:  # noqa: BLE001
                if self._log is not None:
                    self._log.error("backup blob delete failed", blob=blob_id, error=repr(e))

    async def _record_failure(self, system: RequestContext, policy: str | None, started: datetime, error: Exception) -> None:
        """La trace d'un échec — au mieux : si même elle échoue, le run a déjà échoué, on ne masque pas l'erreur d'origine."""
        message = str(error)[:4000] or type(error).__name__
        try:
            await self._documents.create(
                system,
                BACKUP,
                {
                    "policy": policy or "",
                    "created_at": format_instant(started),
                    "status": "Échec",
                    "size_bytes": 0,
                    "error": message,
                },
            )
        except Exception as e:  # noqa: BLE001
            if self._log is not None:
                self._log.error("backup failure could not be recorded", error=repr(e))


def _moment(value: Any) -> datetime | None:
    """Une date stockée (ISO 8601) en `datetime` conscient, ou `None`. Une valeur illisible ne fait pas échouer l'ordonnanceur."""
    if not isinstance(value, str) or not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else found.replace(tzinfo=UTC)


def _hhmm(value: str) -> tuple[int, int]:
    hour, _, minute = value.partition(":")
    try:
        return int(hour), int(minute)
    except ValueError:
        return 2, 30
