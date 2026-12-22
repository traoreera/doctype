"""Les vues sauvegardées d'une liste (phase C) : chacun les siennes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict

from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard


class SaveViewBody(BaseModel):
    """Vue sauvegardée (phase C) : configuration d'une liste, privée à son propriétaire."""

    model_config = ConfigDict(extra="forbid")
    label: str
    kind: str = "list"
    config: dict[str, Any] | None = None
    is_default: bool = False
    previous: str | None = None  # renommage : l'ancien nom est supprimé


def build_views_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/views/{doctype}")
    async def saved_view_list(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.list_saved_views(ctx, doctype))

    @router.post("/views/{doctype}/{name}")
    async def saved_view_save(doctype: str, name: str, body: SaveViewBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(
            documents.save_saved_view(
                ctx, doctype, name, label=body.label, kind=body.kind, config=body.config,
                is_default=body.is_default, previous=body.previous,
            )
        )

    @router.delete("/views/{doctype}/{name}", status_code=204)
    async def saved_view_delete(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete_saved_view(ctx, doctype, name))
        return Response(status_code=204)

    return router
