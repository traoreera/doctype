"""Le vocabulaire de l'éditeur d'automatisations : le catalogue des nœuds et des événements, et les nœuds que l'organisation décrit à
l'écran (`flow_nodes_service.py`). De la description seulement : rien ne s'exécute ici."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from xcore_doctype.features.workflows.flow_nodes_service import FlowNodes
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard


def build_flow_nodes_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])
    flow_nodes = FlowNodes(documents)

    @router.get("/flow-catalog")
    async def flow_catalog(ctx: RequestContext = Depends(ctx_dep)):
        # Ce que les plugins ET l'organisation ouvrent à l'éditeur d'automatisations (flownodes.py, flow_nodes_service.py) : de la
        # description, rien d'exécutable ni de secret. C'est xflow qui juge ensuite qui peut déployer et lancer un flux.
        return await guard(flow_nodes.catalog(ctx))

    @router.get("/flow-nodes")
    async def flow_nodes_list(ctx: RequestContext = Depends(ctx_dep)):
        """Les nœuds que l'organisation a décrits à l'écran, et si l'appelant peut les modifier."""
        return await guard(flow_nodes.list(ctx))

    @router.put("/flow-nodes")
    async def flow_nodes_save(body: dict, ctx: RequestContext = Depends(ctx_dep)):
        """`{node: {...}, replacing?: {plugin, action}}` : créer ou remplacer un nœud de l'organisation."""
        body = body or {}
        old = body.get("replacing") if isinstance(body.get("replacing"), dict) else None
        replacing = (str(old.get("plugin", "")), str(old.get("action", ""))) if old else None
        return await guard(flow_nodes.save(ctx, body.get("node"), replacing=replacing))

    @router.delete("/flow-nodes/{plugin}/{action}")
    async def flow_nodes_delete(plugin: str, action: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(flow_nodes.delete(ctx, plugin, action))

    return router
