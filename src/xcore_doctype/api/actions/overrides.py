"""Actions `@action` du plugin — domaine `overrides` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext



class _OverrideActions:

    @action("doc.override.form.get")
    async def doc_override_form_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.form_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.form.get", op)


    @action("doc.override.form.save")
    async def doc_override_form_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.save_form_override(ctx, _need(payload, "doctype"), payload.get("config"))

        return await self._run("doc.override.form.save", op)


    @action("doc.override.form.delete")
    async def doc_override_form_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.delete_form_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.form.delete", op)


    @action("doc.override.workflow.get")
    async def doc_override_workflow_get(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.documents.workflow_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.workflow.get", op)


    @action("doc.override.workflow.save")
    async def doc_override_workflow_save(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.documents.save_workflow_override(ctx, _need(payload, "doctype"), payload.get("config"))

        return await self._run("doc.override.workflow.save", op)


    @action("doc.override.workflow.delete")
    async def doc_override_workflow_delete(self, payload: dict) -> dict:
        async def op(ctx):
            return await self.documents.delete_workflow_override(ctx, _need(payload, "doctype"))

        return await self._run("doc.override.workflow.delete", op)


    @action("doc.override.dashboard.save")
    async def doc_override_dashboard_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.save_dashboard_override(ctx, _need(payload, "doctype"), payload.get("config"), payload.get("scope", "org"))

        return await self._run("doc.override.dashboard.save", op)


    @action("doc.override.dashboard.delete")
    async def doc_override_dashboard_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.delete_dashboard_override(ctx, _need(payload, "doctype"), payload.get("scope", "org"))

        return await self._run("doc.override.dashboard.delete", op)


    @action("doc.override.workspace.save")
    async def doc_override_workspace_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.save_workspace_override(ctx, _need(payload, "name"), payload.get("config"), payload.get("scope", "org"))

        return await self._run("doc.override.workspace.save", op)


    @action("doc.override.workspace.delete")
    async def doc_override_workspace_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.delete_workspace_override(ctx, _need(payload, "name"), payload.get("scope", "org"))

        return await self._run("doc.override.workspace.delete", op)

