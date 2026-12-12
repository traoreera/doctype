"""Actions `@action` du plugin — domaine `shares` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext



class _ShareActions:

    @action("doc.shares.get")
    async def doc_shares_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.shares(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.shares.get", op)


    @action("doc.shares.add")
    async def doc_shares_add(self, payload: dict) -> dict:
        """`{doctype, name, member, write?}` : partager un document (il faut pouvoir l'écrire)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.share(ctx, _need(payload, "doctype"), _need(payload, "name"), member=payload.get("member"), write=payload.get("write", False))

        return await self._run("doc.shares.add", op)


    @action("doc.shares.remove")
    async def doc_shares_remove(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.collaboration.unshare(ctx, _need(payload, "doctype"), _need(payload, "name"), member=payload.get("member"))
            return {}

        return await self._run("doc.shares.remove", op)


    @action("doc.shares.mine")
    async def doc_shares_mine(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.shared_with_me(ctx, limit=payload.get("limit", 100))

        return await self._run("doc.shares.mine", op)

