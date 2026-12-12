"""Actions `@action` du plugin — domaine `flow_nodes` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.features.workflows.flow_nodes_service import FlowNodes



class _FlowNodeActions:

    @action("doc.flow_nodes.list")
    async def doc_flow_nodes_list(self, payload: dict) -> dict:
        return await self._run("doc.flow_nodes.list", lambda ctx: FlowNodes(self.documents).list(ctx))


    @action("doc.flow_nodes.save")
    async def doc_flow_nodes_save(self, payload: dict) -> dict:
        old = payload.get("replacing") if isinstance(payload.get("replacing"), dict) else None
        replacing = (str(old.get("plugin", "")), str(old.get("action", ""))) if old else None
        return await self._run("doc.flow_nodes.save", lambda ctx: FlowNodes(self.documents).save(ctx, payload.get("node"), replacing=replacing))


    @action("doc.flow_nodes.delete")
    async def doc_flow_nodes_delete(self, payload: dict) -> dict:
        return await self._run(
            "doc.flow_nodes.delete", lambda ctx: FlowNodes(self.documents).delete(ctx, str(payload.get("plugin", "")), str(payload.get("action", "")))
        )

