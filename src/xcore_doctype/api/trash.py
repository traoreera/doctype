"""La corbeille (process/programme.md groupe 2, élément 7) : ce qu'on pouvait lire, restaurer (créer), purger (supprimer)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DEFAULT_PAGE, DocumentService
from ._base import guard


def build_trash_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/trash/{doctype}")
    async def trash_list(doctype: str, limit: int = DEFAULT_PAGE, offset: int = 0, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.trash(ctx, doctype, limit=limit, offset=offset))

    @router.post("/trash/{doctype}/{trash_id}/restore")
    async def trash_restore(doctype: str, trash_id: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.restore(ctx, doctype, trash_id))

    @router.delete("/trash/{doctype}/{trash_id}", status_code=204)
    async def trash_purge(doctype: str, trash_id: str, ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.purge_trashed(ctx, doctype, trash_id))
        return Response(status_code=204)

    return router
