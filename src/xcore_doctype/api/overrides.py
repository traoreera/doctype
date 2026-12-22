"""Les habillages : ce que l'organisation (ou l'utilisateur, `scope=user`) change à l'écran d'un type ou d'un espace — formulaire,
workflow, tableau de bord, espace de travail. Celui des gabarits d'impression vit avec l'impression (`print.py`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict

from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard


class OverrideBody(BaseModel):
    """Habillage (override) : disposition d'un formulaire ou corps d'un espace de travail, validé à l'écriture."""

    model_config = ConfigDict(extra="forbid")
    config: dict[str, Any]


def build_overrides_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/override/form/{doctype}")
    async def form_override_get(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.form_override(ctx, doctype))

    @router.put("/override/form/{doctype}")
    async def form_override_put(doctype: str, body: OverrideBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.save_form_override(ctx, doctype, body.config))

    @router.delete("/override/form/{doctype}", status_code=204)
    async def form_override_delete(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete_form_override(ctx, doctype))
        return Response(status_code=204)

    @router.get("/override/workflow/{doctype}")
    async def workflow_override_get(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.workflow_override(ctx, doctype))

    @router.put("/override/workflow/{doctype}")
    async def workflow_override_put(doctype: str, body: OverrideBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.save_workflow_override(ctx, doctype, body.config))

    @router.delete("/override/workflow/{doctype}", status_code=204)
    async def workflow_override_delete(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete_workflow_override(ctx, doctype))

    @router.put("/override/dashboard/{doctype}")
    async def dashboard_override_put(doctype: str, body: OverrideBody, scope: str = Query("org"), ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.save_dashboard_override(ctx, doctype, body.config, scope))

    @router.delete("/override/dashboard/{doctype}", status_code=204)
    async def dashboard_override_delete(doctype: str, scope: str = Query("org"), ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete_dashboard_override(ctx, doctype, scope))
        return Response(status_code=204)

    @router.put("/override/workspace/{name}")
    async def workspace_override_put(name: str, body: OverrideBody, scope: str = Query("org"), ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.save_workspace_override(ctx, name, body.config, scope))

    @router.delete("/override/workspace/{name}", status_code=204)
    async def workspace_override_delete(name: str, scope: str = Query("org"), ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete_workspace_override(ctx, name, scope))
        return Response(status_code=204)

    return router
