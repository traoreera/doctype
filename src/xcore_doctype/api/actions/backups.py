"""Actions `@action` du plugin — domaine `backup` (features/backups/service.py).

Le canal IPC transporte du JSON : le téléchargement rend donc l'archive en base64, comme le PDF d'impression. Les droits
sont ceux du service (créer un `Backup` pour lancer, lire pour télécharger, écrire pour restaurer, supprimer pour purger).
"""

from ._base import _need

import base64
import binascii

from xcore.sdk import action

from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.security.context import RequestContext


class _BackupActions:

    @action("doc.backup.run")
    async def doc_backup_run(self, payload: dict) -> dict:
        """DÉPOSE la sauvegarde en tâche de fond et rend la TÂCHE : son état se lit ensuite par `doc.jobs.get`.

        Une archive dépassait le délai d'un appel IPC (`resources.timeout_seconds: 30`) sur une organisation chargée.
        """

        async def op(ctx: RequestContext) -> dict:
            return await self.backups.run_later(ctx, policy=payload.get("policy"), passphrase=payload.get("passphrase"))

        return await self._run("doc.backup.run", op)

    @action("doc.backup.download")
    async def doc_backup_download(self, payload: dict) -> dict:
        """L'archive, en base64 : le contenu est chiffré, mais un canal JSON ne porte pas d'octets bruts."""

        async def op(ctx: RequestContext) -> dict:
            filename, content = await self.backups.download(ctx, _need(payload, "name"))
            return {"filename": filename, "content_type": "application/octet-stream", "size": len(content),
                    "content_base64": base64.b64encode(content).decode("ascii")}

        return await self._run("doc.backup.download", op)

    @action("doc.backup.restore")
    async def doc_backup_restore(self, payload: dict) -> dict:
        """Restaure une archive (base64) dans l'organisation de l'appelant, qui doit être vierge."""

        async def op(ctx: RequestContext) -> dict:
            content = _decode(_need(payload, "content_base64"))
            return await self.backups.restore(
                ctx, content=content, passphrase=_need(payload, "passphrase"),
                allow_foreign=payload.get("allow_foreign") is True,
            )

        return await self._run("doc.backup.restore", op)

    @action("doc.backup.purge")
    async def doc_backup_purge(self, payload: dict) -> dict:
        """Retire une archive : la ligne ET le fichier de stockage."""

        async def op(ctx: RequestContext) -> dict:
            return await self.backups.purge(ctx, _need(payload, "name"))

        return await self._run("doc.backup.purge", op)


def _decode(value: str) -> bytes:
    if not isinstance(value, str) or len(value) > 512 * 1024 * 1024 * 4 // 3 + 4:
        raise ValidationFailed("Archive absente ou trop volumineuse", code="backup_too_large")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValidationFailed("Archive illisible", code="backup_unreadable") from e
