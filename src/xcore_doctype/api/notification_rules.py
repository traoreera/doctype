"""Les règles de notification côté formulaire : ce que ce serveur sait envoyer, et l'essai d'une règle avant (ou après) de l'enregistrer.

La règle elle-même est un document ordinaire (`Notification Rule`) : elle s'écrit par les routes de document.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from xcore_doctype.features.notifications.notification_rules import NotificationRules
from xcore_doctype.features.notifications.rule_trial import choices, try_rule
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ._base import guard


class TryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, Any]
    name: Any = None
    send: Any = False


def build_notification_rules_router(rules: NotificationRules, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/notification-choices")
    async def notification_choices(ctx: RequestContext = Depends(ctx_dep)):
        return await guard(choices(rules, ctx))

    @router.post("/notification-rules/try")
    async def try_notification_rule(body: TryBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(try_rule(rules, ctx, body.data, name=body.name, send=body.send))

    return router
