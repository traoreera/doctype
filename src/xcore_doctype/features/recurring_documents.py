"""Documents récurrents : échéance déclarative, occurrence idempotente et hook de création dans la même transaction."""

from __future__ import annotations

import calendar
import hashlib
from datetime import date, timedelta
from typing import Any, Mapping

from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import AlreadyExists, DoctypeError, DocumentValidationError, NotFound, ValidationFailed
from xcore_doctype.security.permissions import field_access, scope_for
from xcore_doctype.core.builder import required_defaults

RULE_DOCTYPE = "Recurring Document"
RUN_DOCTYPE = "Recurring Run"
RULE_HOOK = "doctype.recurring_document"
RUN_HOOK = "doctype.recurring_run"
TASK_NAME = "system.recurring_documents"
MAX_CATCH_UP = 20
MAX_RULES = 100


def recurring_rule_problems(registry: Any, data: Mapping[str, Any]) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []

    def bad(field: str, message: str) -> None:
        problems.append({"field": field, "msg": message, "type": "invalid_recurrence"})

    doctype = data.get("document_type")
    if not isinstance(doctype, str) or not registry.has(doctype):
        bad("document_type", "Type de document inconnu")
        return problems
    compiled = registry.get(doctype)
    definition = compiled.definition
    if definition.istable or definition.single or definition.source is not None or doctype in {RULE_DOCTYPE, RUN_DOCTYPE}:
        bad("document_type", "Une récurrence vise un DocType stocké, non unique, et pas un document de récurrence")
        return problems
    frequency = data.get("frequency")
    if frequency not in ("daily", "weekly", "monthly"):
        bad("frequency", "Choisissez une fréquence quotidienne, hebdomadaire ou mensuelle")
    interval = data.get("interval")
    if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= 365:
        bad("interval", "L'intervalle doit être compris entre 1 et 365")
    try:
        start = date.fromisoformat(data.get("start_date", ""))
        next_run = date.fromisoformat(data.get("next_run", ""))
        if next_run < start:
            bad("next_run", "La prochaine date ne peut précéder la date de départ")
    except (TypeError, ValueError):
        bad("next_run", "Les dates doivent être des dates ISO valides")

    payload = data.get("data")
    if not isinstance(payload, dict):
        bad("data", "Les données à créer doivent être un objet")
        return problems
    fields = definition.field_map
    for key in payload:
        field = fields.get(key)
        if field is None:
            continue  # `validate_data` donne le message précis de champ inconnu
        if field.fieldtype == "Password" or field.permissions is not None or field.hidden:
            bad("data", f"Le champ {key!r} est réservé et ne peut pas être mémorisé dans une récurrence")
        if field.fetch_from or field.compute:
            bad("data", f"Le champ calculé {key!r} ne peut pas être fourni par une récurrence")
    return problems


def _next_date(previous: date, start: date, frequency: str, interval: int) -> date:
    if frequency == "daily":
        return previous + timedelta(days=interval)
    if frequency == "weekly":
        return previous + timedelta(days=7 * interval)
    months = start.year * 12 + start.month - 1 + (previous.year - start.year) * 12 + previous.month - start.month + interval
    year, month = months // 12, months % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def deterministic_run_name(rule: str, run_date: str) -> str:
    digest = hashlib.sha256(f"{rule}\x00{run_date}".encode()).hexdigest()[:32]
    return f"rec-{digest}"


def make_recurring_rule_hook(documents: DocumentService):
    async def validate(event: Any) -> None:
        service = await documents.for_context(event.ctx)
        problems = recurring_rule_problems(service._registry, event.data)
        if not problems and not event.ctx.is_system:
            target = service._registry.get(event.data["document_type"])
            create = scope_for(target.definition, event.ctx, "create")
            async with service._query(event.ctx) as q:
                restricted = await q.restricted(create)
            if create.level != "all" or restricted:
                problems.append({"field": "document_type", "msg": "Il faut pouvoir créer tous les documents de ce type", "type": "invalid_recurrence"})
            payload = event.data.get("data", {})
            access = field_access(target.definition, event.ctx)
            if any(name in access.locked for name in payload if name in target.definition.field_map):
                problems.append({"field": "data", "msg": "L'administrateur ne peut pas écrire l'un des champs fournis", "type": "invalid_recurrence"})
            if not problems:
                try:
                    clean = target.validate_data(service._with_today(target, {**required_defaults(target.definition), **payload}))
                    async with service._query(event.ctx) as q:
                        await service._check_link_filters(event.ctx, q, target, clean, None)
                        await service._check_links(event.ctx, q, target, clean, None)
                        await service._check_files(q, target, clean, None)
                except ValidationFailed as error:
                    problems.append({
                        "field": "data",
                        "msg": "; ".join(item.get("msg", "données invalides") for item in error.details) or "Données invalides",
                        "type": "invalid_recurrence",
                    })
        if problems:
            raise DocumentValidationError("La règle de récurrence est incomplète ou incohérente", code="invalid_recurrence", details=problems)

    return validate


def make_recurring_run_hook(documents: DocumentService):
    async def create_occurrence(event: Any) -> None:
        if not event.ctx.is_system:
            raise DocumentValidationError("Une occurrence ne peut être créée que par le planificateur", code="recurrence_system_only")
        if event.tx is None:
            raise DocumentValidationError("La création de l'occurrence doit être transactionnelle", code="recurrence_transaction_required")
        rule_doc = await event.tx.get(RULE_DOCTYPE, event.data["rule"], lock=True)
        if rule_doc is None:
            raise DocumentValidationError("La règle de récurrence n'existe plus", code="recurrence_stale")
        rule = rule_doc.get("data") if isinstance(rule_doc, Mapping) else None
        if not isinstance(rule, Mapping):
            raise DocumentValidationError("Les données de la règle de récurrence sont introuvables", code="recurrence_stale")
        if not rule.get("enabled") or rule.get("next_run") != event.data["run_date"]:
            raise DocumentValidationError("La règle n'est plus active pour cette date", code="recurrence_stale")
        target_data = rule.get("data")
        if not isinstance(target_data, Mapping):
            raise DocumentValidationError("Les données du document récurrent sont introuvables", code="recurrence_target_invalid")
        try:
            created = await event.tx.create(rule["document_type"], target_data)
        except DoctypeError:
            raise
        except Exception as error:
            raise DocumentValidationError(
                f"Le document cible n'a pas été créé ({type(error).__name__})", code="recurrence_target_failed"
            ) from None
        run = await event.tx.get(RUN_DOCTYPE, event.name, lock=True)
        if run is None:
            raise DocumentValidationError("L'occurrence récurrente a disparu", code="recurrence_stale")
        await event.tx.update(RUN_DOCTYPE, event.name, {**run["data"], "target_name": created["name"]}, run["version"])

    return create_occurrence


class RecurringDocuments:
    def __init__(self, documents: DocumentService, *, logger: Any = None) -> None:
        self._documents, self._log = documents, logger

    async def run(self, job: Any) -> None:
        if job.period is None:
            raise ValidationFailed("La tâche de documents récurrents doit être planifiée par période", code="recurrence_period_missing")
        today = date.fromisoformat(job.period)
        ctx = RequestContext.system(job.tenant_id, "recurring documents")
        service = await self._documents.for_context(ctx)
        page = await service.list(ctx, RULE_DOCTYPE, filters={"enabled": True}, limit=MAX_RULES)
        for item in page["items"]:
            await self._run_rule(service, ctx, item["name"], item["data"], today)

    async def _run_rule(self, service: DocumentService, ctx: RequestContext, name: str, data: Mapping[str, Any], today: date) -> None:
        try:
            for _ in range(MAX_CATCH_UP):
                due = date.fromisoformat(data["next_run"])
                if due > today or not data.get("enabled"):
                    return
                due_text = due.isoformat()
                run_name = deterministic_run_name(name, due_text)
                run_data = {"rule": name, "run_date": due_text}
                try:
                    run = await service.get(ctx, RUN_DOCTYPE, run_name)
                except NotFound:
                    try:
                        run = await service.create(ctx, RUN_DOCTYPE, run_data, name=run_name)
                    except AlreadyExists:
                        run = await service.get(ctx, RUN_DOCTYPE, run_name)
                if run["docstatus"] == 0:
                    run = await service.submit(ctx, RUN_DOCTYPE, run_name, run["version"])
                fresh = await service.get(ctx, RULE_DOCTYPE, name)
                if not fresh["data"].get("enabled") or fresh["data"].get("next_run") != due_text:
                    return
                frequency, interval = fresh["data"]["frequency"], fresh["data"]["interval"]
                start = date.fromisoformat(fresh["data"]["start_date"])
                following = _next_date(due, start, frequency, interval)
                updated = {
                    **fresh["data"],
                    "next_run": following.isoformat(),
                    "last_run": due_text,
                    "last_document": run["data"].get("target_name", ""),
                    "last_error": "",
                }
                await service.update(ctx, RULE_DOCTYPE, name, updated, fresh["version"])
                data = updated
        except DoctypeError as error:
            self._log_error("recurring document rule failed", rule=name, code=error.code)
            try:
                fresh = await service.get(ctx, RULE_DOCTYPE, name)
                await service.update(
                    ctx, RULE_DOCTYPE, name, {**fresh["data"], "last_error": "La création a échoué; vérifiez la règle et ses données."}, fresh["version"]
                )
            except DoctypeError:
                pass

    def _log_error(self, message: str, **fields: Any) -> None:
        if self._log is None:
            return
        try:
            self._log.error(message, **fields)
        except Exception:
            pass