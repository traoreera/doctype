"""Actions `@action` du plugin — domaine `views` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext



class _ViewActions:

    @action("doc.views.list")
    async def doc_views_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.list_saved_views(ctx, _need(payload, "doctype"))

        return await self._run("doc.views.list", op)


    @action("doc.views.save")
    async def doc_views_save(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.save_saved_view(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                label=payload.get("label"), kind=payload.get("kind", "list"), config=payload.get("config"),
                is_default=payload.get("is_default", False), previous=payload.get("previous"),
            )

        return await self._run("doc.views.save", op)


    @action("doc.views.delete")
    async def doc_views_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.delete_saved_view(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.views.delete", op)

