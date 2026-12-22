"""Ce que le Desk demande pour se dessiner : les types que l'appelant peut voir, la description de l'un d'eux, les espaces de travail
et les extensions JavaScript. Le service filtre chaque réponse par les droits de l'appelant."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard, guard_sync


def build_meta_router(documents: DocumentService, settings: ContextSettings, desk_extensions: DeskExtensions | None = None) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/meta")
    async def meta_list(ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.list_meta(ctx))

    @router.get("/meta/{doctype}")
    async def meta_get(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.fetch_meta(ctx, doctype))

    @router.get("/workspaces")
    async def workspaces(ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.fetch_workspaces(ctx))

    @router.get("/extensions")
    async def desk_extensions_visible(ctx: RequestContext = Depends(ctx_dep)):
        """D28 : les extensions du Desk que l'appelant peut voir (écriture sur un DocType du plugin)."""
        served = [e.name for e in desk_extensions.served()] if desk_extensions is not None else []
        service = await documents.for_context(ctx)  # le registre de l'organisation : ses DocTypes propres comptent aussi
        return {"items": guard_sync(lambda: service.desk_extensions_visible(ctx, served))}

    return router
