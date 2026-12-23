"""Routes de sauvegarde (process/sauvegarde.md) : lancer une archive, la TÉLÉCHARGER, restaurer une organisation, purger.

Un routeur à part parce que le téléchargement ne rend pas du JSON mais les octets de l'archive (en-têtes binaires comme pour
le PDF). Les droits ne se jugent pas ici : le service (`features/backups/service.py`) exige de créer un `Backup` pour lancer,
d'écrire pour restaurer, de lire pour télécharger, de supprimer pour purger — en contexte appelant, puis lit et écrit en
contexte SYSTÈME, seule façon de sauvegarder ce que l'appelant ne voit pas.

La restauration remplit une organisation VIERGE (le service refuse une base déjà peuplée) : elle vise toujours l'organisation
de l'appelant, jamais une autre. L'archive voyage en base64 dans le corps JSON (un canal IPC transporte du JSON) ; le
téléchargement, lui, rend les octets bruts.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from xcore_doctype.core.errors import DoctypeError, PermissionDenied
from xcore_doctype.features.backups.service import BackupService
from xcore_doctype.features.files.files import content_disposition
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context

PLATFORM_ADMIN = "admin:*"  # le grant qu'xauth donne à l'administrateur de la plateforme
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024  # au-delà, on refuse AVANT de décoder : une organisation de cette taille se sauvegarde malgré tout


class RunBody(BaseModel):
    """Lancer une archive : soit d'après une politique (`policy`, sa phrase scellée sert), soit à la main (`passphrase`)."""

    model_config = ConfigDict(extra="forbid")
    policy: str | None = None
    passphrase: str | None = None


class RestoreBody(BaseModel):
    """Une archive `.xdtbk` (base64) et la phrase qui l'ouvre ; l'organisation de l'appelant doit être vierge.

    `allow_foreign` : reprendre l'archive d'une AUTRE organisation (cloner, migrer). Faux par défaut — se tromper d'archive
    pendant une reprise après sinistre peuplait l'organisation en silence avec les documents d'une autre.
    """

    model_config = ConfigDict(extra="forbid")
    content: str
    passphrase: str
    allow_foreign: bool = False


def build_backups_router(backups: BackupService, settings: ContextSettings, *, instance: Callable[[], dict[str, Any] | None] = lambda: None) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.post("/backups/run", status_code=202)
    async def run_backup(body: RunBody, ctx: RequestContext = Depends(ctx_dep)):
        """DÉPOSE la sauvegarde en tâche de fond et rend la tâche (202) : l'écran suit son état par `GET /jobs/{id}`.

        Demande de pouvoir créer un `Backup`, jugé ici et maintenant. Une archive est un calcul de plusieurs secondes, et une
        organisation chargée dépassait le délai d'un appel : la requête ne l'attend plus.
        """
        try:
            return await backups.run_later(ctx, policy=body.policy, passphrase=body.passphrase)
        except DoctypeError as e:
            _raise(e)

    @router.get("/backups/download/{name}")
    async def download_backup(name: str = Path(..., max_length=140), ctx: RequestContext = Depends(ctx_dep)):
        """Les octets de l'archive. Lire le `Backup` suffit ; le service refuse une ligne qui ne vient pas de cette organisation."""
        try:
            filename, content = await backups.download(ctx, name)
        except DoctypeError as e:
            _raise(e)
        return _archive_response(content, filename)

    @router.post("/backups/restore")
    async def restore_backup(body: RestoreBody, ctx: RequestContext = Depends(ctx_dep)):
        """Restaure l'archive dans l'organisation de l'appelant (qui doit être vierge). Demande d'écrire sur `Backup`."""
        content = _decode(body.content)
        try:
            return await backups.restore(ctx, content=content, passphrase=body.passphrase, allow_foreign=body.allow_foreign)
        except DoctypeError as e:
            _raise(e)

    @router.get("/instance/backup")
    async def instance_backup(ctx: RequestContext = Depends(ctx_dep)):
        """L'état de la sauvegarde de nuit de l'INSTANCE : la dernière, la prochaine, et la raison d'un échec. Elle contient toutes les organisations
        et des chemins du serveur : réservé à l'administrateur de la plateforme."""
        if not ctx.permissions & {PLATFORM_ADMIN, settings.cross_tenant_grant}:
            _raise(PermissionDenied())
        found = instance()
        for part in (found or {}).get("failure"), (found or {}).get("copy"):  # les raisons sont écrites la nuit, sans lecteur : sa langue se sait ici
            if part and part.get("error"):
                part["error"] = backups.said(ctx, part["error"])
        alert = (found or {}).get("alert")
        if alert and alert.get("unavailable"):
            alert["unavailable"] = backups.said(ctx, alert["unavailable"])
        return {"nightly": found}

    @router.delete("/backups/{name}")
    async def purge_backup(name: str, ctx: RequestContext = Depends(ctx_dep)):
        """Retire une archive : la ligne ET le fichier. Demande de pouvoir supprimer un `Backup`."""
        try:
            return await backups.purge(ctx, name)
        except DoctypeError as e:
            _raise(e)

    return router


def _decode(value: str) -> bytes:
    if not isinstance(value, str) or len(value) > MAX_ARCHIVE_BYTES * 4 // 3 + 4:
        raise HTTPException(status_code=422, detail={"code": "backup_too_large", "message": "Archive absente ou trop volumineuse"})
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(status_code=422, detail={"code": "backup_unreadable", "message": "Archive illisible"}) from e


def _archive_response(content: bytes, filename: str) -> Response:
    return Response(
        content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(filename, inline=False),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def _raise(e: DoctypeError) -> None:
    raise HTTPException(status_code=e.status, detail=e.as_detail()) from e
