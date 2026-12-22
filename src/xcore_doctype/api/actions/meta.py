"""Actions `@action` du plugin — domaine `meta` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext
from xcore_doctype.features.workflows.flow_nodes_service import FlowNodes



class _MetaActions:

    @action("meta.list")
    async def meta_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"items": await self.documents.list_meta(ctx)}

        return await self._run("meta.list", op)


    @action("meta.flow_catalog")
    async def meta_flow_catalog(self, payload: dict) -> dict:
        return await self._run("meta.flow_catalog", lambda ctx: FlowNodes(self.documents).catalog(ctx))


    @action("meta.workspaces")
    async def meta_workspaces(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"items": await self.documents.fetch_workspaces(ctx)}

        return await self._run("meta.workspaces", op)


    @action("meta.get")
    async def meta_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"meta": await self.documents.fetch_meta(ctx, _need(payload, "doctype"))}

        return await self._run("meta.get", op)

