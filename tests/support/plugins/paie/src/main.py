"""Fixture `paie` : un type à champs réservés (`process/champs-reserves.md`), sans aucun code métier. Elle n'existe que pour le scénario de
navigateur `ui/e2e/field-access.e2e.mjs` : la même fiche vue par qui a les droits du salaire et par qui ne les a pas."""

from pathlib import Path

from xcore.sdk import AutoDispatchMixin, TrustedBase

DOCTYPES = Path(__file__).resolve().parent.parent / "doctypes"


class Plugin(AutoDispatchMixin, TrustedBase):
    async def on_load(self) -> None:
        me = self.ctx.name
        self.get_service("doctype_registry").load_dir(me, DOCTYPES)
        grants = self.get_service("doctype_grants").for_plugin(me)
        await self.ctx.events.emit("rbac.declare", {"plugin": me, "grants": grants}, source=me)

    async def on_unload(self) -> None:
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)
