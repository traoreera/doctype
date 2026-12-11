"""Assignation automatique après commit, par règles déclaratives sans code ni contournement de l'annuaire."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Mapping, Sequence

from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService, TenantServiceProxy
from xcore_doctype.core.errors import DoctypeError, DocumentValidationError
from xcore_doctype.core.expr import ExprError, compile_expr, evaluate, referenced_fields
from xcore_doctype.features.notifications.notification_rules import DocEvent
from xcore_doctype.security.permissions import scope_for
from xcore_doctype.core.schema import DECIMAL_TYPES

RULE_DOCTYPE = "Assignment Rule"
RULE_HOOK = "doctype.assignment_rule"
MAX_RULES = 100
RULES_TTL = 30.0
EVENTS = {"Création": "create", "Modification": "update", "Soumission": "submit", "Annulation": "cancel"}


def assignment_rule_problems(registry: Any, data: Mapping[str, Any]) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []

    def bad(field: str, message: str) -> None:
        problems.append({"field": field, "msg": message, "type": "invalid_assignment_rule"})

    doctype = data.get("document_type")
    if not isinstance(doctype, str) or not registry.has(doctype):
        bad("document_type", "Type de document inconnu")
        return problems
    definition = registry.get(doctype).definition
    if doctype == RULE_DOCTYPE or definition.istable or definition.single or definition.source is not None:
        bad("document_type", "Une assignation cible un DocType stocké, non unique, et pas une règle d'assignation")
        return problems
    event = data.get("event")
    if event not in EVENTS:
        bad("event", "Événement inconnu")
    elif event in ("Soumission", "Annulation") and not definition.submittable:
        bad("event", f"{doctype} n'est pas soumettable")

    fields = definition.field_map
    condition = data.get("condition")
    if isinstance(condition, str) and condition.strip():
        try:
            used = referenced_fields(compile_expr(condition, fields))
        except ExprError as error:
            bad("condition", str(error))
        else:
            opaque = sorted(field for field in used if fields[field].fieldtype in ("Table", "Password", "JSON", *DECIMAL_TYPES))
            if opaque:
                bad("condition", f"{', '.join(opaque)} ne peut pas servir dans une condition")
            elif any(fields[field].read_grants is not None for field in used):
                bad("condition", "Une condition ne peut pas lire un champ réservé")

    recipient = data.get("assignee_field")
    fixed = data.get("assignee")
    if bool(recipient) == bool(fixed):
        bad("assignee", "Indiquez exactement un membre fixe ou un champ destinataire")
    if recipient:
        field = fields.get(recipient) if isinstance(recipient, str) else None
        if field is None or field.fieldtype not in ("Text", "Link"):
            bad("assignee_field", "Le destinataire doit venir d'un champ Texte ou Lien")
        elif field.read_grants is not None:
            bad("assignee_field", "Un champ réservé ne peut pas désigner un destinataire")
    if fixed is not None and (not isinstance(fixed, str) or not fixed.strip() or len(fixed) > 255):
        bad("assignee", "Le destinataire fixe doit être un identifiant ou un e-mail valide")
    description = data.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 500):
        bad("description", "500 caractères au plus")
    return problems


def make_assignment_rule_hook(
    documents: DocumentService, collaboration: CollaborationService | TenantServiceProxy
) -> Callable[[Any], Any]:
    async def validate(event: Any) -> None:
        service = await documents.for_context(event.ctx)
        problems = assignment_rule_problems(service._registry, event.data)
        if not problems and not event.ctx.is_system:
            target = service._registry.get(event.data["document_type"]).definition
            read, write = scope_for(target, event.ctx, "read"), scope_for(target, event.ctx, "write")
            async with service._query(event.ctx) as q:
                read_restricted, write_restricted = await q.restricted(read), await q.restricted(write)
            if read.level != "all" or read_restricted or write.level != "all" or write_restricted:
                problems.append({"field": "document_type", "msg": "Il faut lire et écrire tous les documents de ce type", "type": "invalid_assignment_rule"})
            fixed = event.data.get("assignee")
            if not problems and fixed:
                try:
                    await collaboration._assignee(event.ctx, fixed)
                except DoctypeError as error:
                    problems.append({"field": "assignee", "msg": error.message, "type": "invalid_assignment_rule"})
        if problems:
            raise DocumentValidationError("La règle d'assignation est incomplète ou incohérente", code="invalid_assignment_rule", details=problems)

    return validate


class AutoAssignments:
    def __init__(
        self, documents: DocumentService, collaboration: CollaborationService | TenantServiceProxy, *, logger: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._docs, self._collaboration, self._log, self._clock = documents, collaboration, logger, clock
        self._pending: set[asyncio.Task[None]] = set()
        self._cache: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
        self._generation: dict[str, int] = {}
        self._closed = False

    def dispatch_many(self, events: Sequence[DocEvent]) -> None:
        if self._closed or not events or not self._docs._registry.has(RULE_DOCTYPE):
            return
        for event in events:
            if event.doctype == RULE_DOCTYPE:
                self._cache.pop(event.tenant_id, None)
                self._generation[event.tenant_id] = self._generation.get(event.tenant_id, 0) + 1
        wanted = [event for event in events if event.doctype != RULE_DOCTYPE and not (event.source or "").startswith("automation:")]
        if not wanted:
            return
        task = asyncio.get_running_loop().create_task(self._guarded(wanted))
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
        self._cache.clear()

    async def _guarded(self, events: Sequence[DocEvent]) -> None:
        for event in events:
            if event.kind not in set(EVENTS.values()):
                continue
            try:
                await self.apply(event)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - les assignations ne défont jamais l'écriture source
                self._warn("automatic assignment rule failed", doctype=event.doctype, name=event.name, error=repr(error))

    async def apply(self, event: DocEvent) -> int:
        rules = await self._rules(event.tenant_id, event.doctype)
        if not rules:
            return 0
        system = RequestContext.system(event.tenant_id, "automatic assignment")
        service = await self._docs.for_context(system)
        compiled = service._registry.get(event.doctype)
        assigned = 0
        for rule in rules:
            if assignment_rule_problems(service._registry, rule):
                self._warn("invalid automatic assignment rule ignored", rule=rule.get("rule_name"), doctype=event.doctype)
                continue
            if EVENTS.get(rule.get("event")) != event.kind:
                continue
            if not self._condition(rule, compiled.definition, event.data):
                continue
            field = rule.get("assignee_field")
            member = event.data.get(field) if field else rule.get("assignee")
            if not member:
                continue
            try:
                await self._collaboration.assign(
                    system, event.doctype, event.name, assignee=member, description=rule.get("description"),
                    notify=rule.get("notify", True),
                )
                assigned += 1
            except DoctypeError as error:
                if error.code != "already_assigned":
                    self._warn("automatic assignment was refused", rule=rule.get("rule_name"), doctype=event.doctype, name=event.name, error=error.code)
        return assigned

    async def _rules(self, tenant_id: str, doctype: str) -> list[dict[str, Any]]:
        now = self._clock()
        hit = self._cache.get(tenant_id)
        if hit is None or hit[0] <= now:
            generation = self._generation.get(tenant_id, 0)
            system = RequestContext.system(tenant_id, "automatic assignment rules")
            service = await self._docs.for_context(system)
            page = await service.list(system, RULE_DOCTYPE, filters={"enabled": True}, limit=MAX_RULES)
            by_type: dict[str, list[dict[str, Any]]] = {}
            for item in page["items"]:
                data = item["data"]
                by_type.setdefault(data.get("document_type", ""), []).append(data)
            hit = (now + RULES_TTL, by_type)
            if self._generation.get(tenant_id, 0) == generation:
                self._cache[tenant_id] = hit
        return hit[1].get(doctype, [])

    @staticmethod
    def _condition(rule: Mapping[str, Any], definition: Any, data: Mapping[str, Any]) -> bool:
        condition = rule.get("condition")
        if not isinstance(condition, str) or not condition.strip():
            return True
        try:
            fields = [field.fieldname for field in definition.fields]
            return evaluate(compile_expr(condition, fields), data)
        except ExprError:
            return False

    def _warn(self, message: str, **fields: Any) -> None:
        if self._log is None:
            return
        try:
            self._log.warning(message, **fields)
        except Exception:
            pass