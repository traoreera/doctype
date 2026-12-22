"""Actions `@action` du plugin — régler une règle de notification (features/notifications/rule_trial.py)."""

from xcore.sdk import action

from xcore_doctype.features.notifications.rule_trial import choices, try_rule
from xcore_doctype.security.context import RequestContext
from ._base import _need


class _NotificationRuleActions:

    @action("doc.notification_choices")
    async def doc_notification_choices(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await choices(self.documents.notifications, ctx)

        return await self._run("doc.notification_choices", op)

    @action("doc.notification_rule.try")
    async def doc_notification_rule_try(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            data = _need(payload, "data")
            return await try_rule(self.documents.notifications, ctx, data, name=payload.get("name"), send=payload.get("send", False))

        return await self._run("doc.notification_rule.try", op)
