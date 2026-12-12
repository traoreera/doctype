"""Actions `@action` du plugin — domaine `trash` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext



class _TrashActions:

    @action("doc.trash.list")
    async def doc_trash_list(self, payload: dict) -> dict:
        return await self._run("doc.trash.list", lambda ctx: self.documents.trash(
            ctx, _need(payload, "doctype"), limit=payload.get("limit", 20), offset=payload.get("offset", 0)
        ))


    @action("doc.trash.restore")
    async def doc_trash_restore(self, payload: dict) -> dict:
        return await self._run("doc.trash.restore", lambda ctx: self.documents.restore(ctx, _need(payload, "doctype"), _need(payload, "id")))


    @action("doc.trash.purge")
    async def doc_trash_purge(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.documents.purge_trashed(ctx, _need(payload, "doctype"), _need(payload, "id"))
            return {}

        return await self._run("doc.trash.purge", op)

