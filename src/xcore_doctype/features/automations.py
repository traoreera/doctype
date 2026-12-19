"""Exécution post-commit des automatisations déclarées en YAML (vocabulaire fermé, aucune expression de code)."""

from __future__ import annotations

import asyncio
import re
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService, TenantServiceProxy
from xcore_doctype.security.directory import Directory
from xcore_doctype.core.expr import ExprError, compile_expr, evaluate
from xcore_doctype.features.notifications.notification_rules import DocEvent
from xcore_doctype.features.notifications.notifier import Notifier
from xcore_doctype.core.schema import AutomationAssign, AutomationNotify, AutomationSet

_AUTOMATION_ACTOR = "system:automation:"
_EVENTS = {"create", "update", "submit", "cancel"}
_TEMPLATE = re.compile(r"\{\{\s*(name|doctype|owner|doc\.[a-z][a-z0-9_]*)\s*\}\}")


class Automations:
    def __init__(
        self,
        documents: DocumentService,
        collaboration: CollaborationService | TenantServiceProxy,
        notifier: Notifier,
        directory: Directory | Any,
        *,
        logger: Any = None,
    ) -> None:
        self._docs, self._collaboration, self._notifier, self._directory, self._log = documents, collaboration, notifier, directory, logger
        self._pending: set[asyncio.Task[None]] = set()
        self._closed = False

    def dispatch_many(self, events: Sequence[DocEvent]) -> None:
        if self._closed or not events:
            return
        wanted = [event for event in events if event.kind in _EVENTS and not (event.source or "").startswith("automation:")]
        if not wanted:
            return
        task = asyncio.get_running_loop().create_task(self._run(wanted))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def settled(self) -> None:
        while self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        for task in list(self._pending):
            task.cancel()
        await asyncio.gather(*list(self._pending), return_exceptions=True)
        self._pending.clear()

    async def _run(self, events: Sequence[DocEvent]) -> None:
        for event in events:
            try:
                await self.apply(event)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - les automatismes ne défont jamais l'écriture source
                self._warn("doctype automation failed", doctype=event.doctype, name=event.name, error=repr(error))

    async def apply(self, event: DocEvent) -> int:
        ctx = RequestContext.system(event.tenant_id, f"automation:{event.doctype}")
        service = await self._docs.for_context(ctx)
        compiled = service._registry.get(event.doctype)
        data: Mapping[str, Any] = event.data
        ran = 0
        for rule in compiled.definition.automations:
            if event.kind not in rule.on or not self._matches(rule.when, compiled.definition, data):
                continue
            for action in rule.do:
                if isinstance(action, AutomationSet):
                    current = await service.get(ctx, event.doctype, event.name)
                    updated = {**current["data"], **action.values}
                    if updated != current["data"]:
                        current = await service.update(ctx, event.doctype, event.name, updated, current["version"])
                    data = current["data"]
                elif isinstance(action, AutomationAssign):
                    assignee = event.owner if action.assignee == "owner" else action.assignee
                    if action.assignee_field:
                        assignee = data.get(action.assignee_field)
                    if assignee:
                        await self._collaboration.assign(
                            ctx, event.doctype, event.name, assignee=assignee,
                            description=self._render(action.description or "", event, data), notify=action.notify,
                        )
                elif isinstance(action, AutomationNotify):
                    recipient = event.owner if action.recipient == "owner" else action.recipient
                    if action.recipient_field:
                        recipient = data.get(action.recipient_field)
                    user_ids = await self._member_ids(event.tenant_id, recipient)
                    if user_ids:
                        link = f"#/app/{quote(event.doctype, safe='')}/{quote(event.name, safe='')}"
                        await self._notifier.notify(
                            event.tenant_id, user_ids,
                            title=self._render(action.title, event, data)[:255],
                            message=self._render(action.message, event, data)[:2000],
                            link=link, kind="AUTOMATION",
                        )
                ran += 1
        return ran

    @staticmethod
    def _matches(condition: str | None, definition: Any, data: Mapping[str, Any]) -> bool:
        if not condition:
            return True
        try:
            fields = [field.fieldname for field in definition.fields]
            return bool(evaluate(compile_expr(condition, fields), data))
        except ExprError:
            return False

    @staticmethod
    def _render(text: str, event: DocEvent, data: Mapping[str, Any]) -> str:
        def substitute(match: Any) -> str:
            token = match.group(1)
            if token == "name":
                return event.name
            if token == "doctype":
                return event.doctype
            if token == "owner":
                return event.owner or ""
            return str(data.get(token[4:], ""))

        return _TEMPLATE.sub(substitute, text)

    async def _member_ids(self, tenant_id: str, recipient: Any) -> list[str]:
        if not isinstance(recipient, str) or not recipient:
            return []
        members = await self._directory.members(tenant_id) if self._directory is not None else None
        if not members:
            return []
        wanted = recipient.casefold()
        return [member.id for member in members if member.id.casefold() == wanted or (member.email and member.email.casefold() == wanted)]

    def _warn(self, message: str, **fields: Any) -> None:
        if self._log is None:
            return
        try:
            self._log.warning(message, **fields)
        except Exception:
            pass