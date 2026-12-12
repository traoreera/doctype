"""Rapports planifiés par e-mail, avec membership, droits du DocType et envois idempotents par destinataire."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import re
from datetime import date
from typing import Any, Mapping

from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DoctypeError, DocumentValidationError, NotFound, ValidationFailed
from xcore_doctype.security.permissions import field_access, scope_for
from xcore_doctype.features.recurring_documents import MAX_RULES, _next_date
from xcore_doctype.features.reports import ReportRegistry, ReportService
from xcore_doctype.core.schema import FILE_TYPES

RULE_DOCTYPE = "Email Report"
RUN_DOCTYPE = "Email Report Run"
RULE_HOOK = "doctype.email_report"
TASK_NAME = "system.email_reports"
MAX_RECIPIENTS = 50
MAX_ATTACHMENT_BYTES = 4_000_000
_EMAIL = re.compile(r"^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$")


def recipients(value: Any) -> list[str]:
    if not isinstance(value, str):
        return []
    parts = [part.strip().lower() for part in re.split(r"[,;\n]+", value) if part.strip()]
    if len(parts) > MAX_RECIPIENTS or len(set(parts)) != len(parts) or any(not _EMAIL.fullmatch(part) for part in parts):
        return []
    return parts


def report_csv(result: Mapping[str, Any]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    columns = result["columns"]
    writer.writerow([column["label"] for column in columns])
    for row in result["items"]:
        values = []
        for column in columns:
            value = row["data"].get(column["fieldname"])
            text = "" if value is None else str(value)
            if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
                text = "'" + text
            values.append(text)
        writer.writerow(values)
    return out.getvalue().encode("utf-8-sig")


def email_run_name(rule: str, run_date: str) -> str:
    digest = hashlib.sha256(f"{rule}\x00{run_date}".encode()).hexdigest()[:32]
    return f"email-{digest}"


def email_report_problems(registry: Any, reports: ReportRegistry, data: Mapping[str, Any]) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []

    def bad(field: str, message: str) -> None:
        problems.append({"field": field, "msg": message, "type": "invalid_email_report"})

    report_name = data.get("report")
    try:
        report = reports.get(report_name) if isinstance(report_name, str) else None
    except DoctypeError:
        report = None
    if report is None:
        bad("report", "Rapport plugin inconnu")
        return problems
    if not registry.has(report.doctype):
        bad("report", "Le DocType du rapport n'est plus chargé")
        return problems
    definition = registry.get(report.doctype).definition
    if definition.istable or definition.source is not None:
        bad("report", "Le rapport ne porte pas sur un DocType stocké")
    access = definition.field_map
    if any(field not in access or access[field].hidden or access[field].fieldtype in ("Table", *FILE_TYPES, "Password", "JSON", "TextEditor") for field in (*report.columns, *report.filters)):
        bad("report", "Le rapport contient un champ non publiable")
    filters = data.get("filters")
    if filters is None:
        filters = {}
    if not isinstance(filters, dict) or set(filters) - set(report.filters):
        bad("filters", "Les filtres doivent respecter les filtres déclarés par le rapport")
    if not recipients(data.get("recipients")):
        bad("recipients", f"Indiquez de 1 à {MAX_RECIPIENTS} adresses distinctes, séparées par une virgule")
    if data.get("frequency") not in ("daily", "weekly", "monthly"):
        bad("frequency", "Choisissez une fréquence quotidienne, hebdomadaire ou mensuelle")
    interval = data.get("interval")
    if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= 365:
        bad("interval", "L'intervalle doit être compris entre 1 et 365")
    try:
        start, next_run = date.fromisoformat(data.get("start_date", "")), date.fromisoformat(data.get("next_run", ""))
        if next_run < start:
            bad("next_run", "La prochaine date ne peut précéder la date de départ")
    except (TypeError, ValueError):
        bad("next_run", "Les dates doivent être des dates ISO valides")
    subject = data.get("subject")
    if subject is not None and (not isinstance(subject, str) or not subject.strip() or len(subject) > 160 or "\n" in subject or "\r" in subject):
        bad("subject", "L'objet doit faire de 1 à 160 caractères, sans retour à la ligne")
    return problems


def make_email_report_hook(documents: DocumentService, reports: ReportRegistry, directory: Any, email_service: Any):
    async def validate(event: Any) -> None:
        service = await documents.for_context(event.ctx)
        problems = email_report_problems(service._registry, reports, event.data)
        if not problems and not event.ctx.is_system:
            report = reports.get(event.data["report"])
            definition = service._registry.get(report.doctype).definition
            read, email = scope_for(definition, event.ctx, "read"), scope_for(definition, event.ctx, "email")
            async with service._query(event.ctx) as q:
                read_restricted, email_restricted = await q.restricted(read), await q.restricted(email)
            if read.level != "all" or read_restricted or email.level != "all" or email_restricted:
                problems.append({"field": "report", "msg": "Il faut lire tous les documents du rapport et posséder le droit email sur le type", "type": "invalid_email_report"})
            fields = (*report.columns, *report.filters)
            if set(fields).intersection(field_access(definition, event.ctx).hidden):
                problems.append({"field": "report", "msg": "Le rapport utilise un champ réservé", "type": "invalid_email_report"})
            if not problems:
                from . import aggregation

                try:
                    aggregation.validate_filters(service._registry.get(report.doctype), event.data["filters"])
                except ValidationFailed as error:
                    problems.append({"field": "filters", "msg": str(error), "type": "invalid_email_report"})
            addresses = recipients(event.data.get("recipients"))
            members = await directory.members(event.ctx.tenant_id) if directory is not None else None
            known = {person.email.lower() for person in (members or []) if person.email}
            if not known or any(address not in known for address in addresses):
                problems.append({"field": "recipients", "msg": "Chaque destinataire doit être membre de l'organisation et avoir une adresse e-mail", "type": "invalid_email_report"})
            if email_service is None:
                problems.append({"field": "recipients", "msg": "L'extension de messagerie n'est pas disponible", "type": "invalid_email_report"})
        if problems:
            raise DocumentValidationError("La règle d'envoi de rapport est incomplète ou incohérente", code="invalid_email_report", details=problems)

    return validate


class EmailReports:
    def __init__(self, documents: DocumentService, reports: ReportRegistry, email_service: Any, directory: Any, *, logger: Any = None) -> None:
        self._docs, self._reports, self._email, self._directory, self._log = documents, reports, email_service, directory, logger

    async def run(self, job: Any) -> None:
        if job.period is None:
            raise ValidationFailed("L'envoi de rapports doit être planifié par période", code="email_report_period_missing")
        today = date.fromisoformat(job.period)
        ctx = RequestContext.system(job.tenant_id, "email reports")
        service = await self._docs.for_context(ctx)
        rules = await service.list(ctx, RULE_DOCTYPE, filters={"enabled": True}, limit=MAX_RULES)
        failures = []
        for item in rules["items"]:
            try:
                await self._run_rule(service, ctx, item["name"], item["data"], today)
            except DoctypeError as error:
                failures.append((item["name"], error.code))
                self._log_error(
                    "email report run failed", rule=item["name"], code=error.code, details=getattr(error, "details", None)
                )
                run_name = email_run_name(item["name"], item["data"].get("next_run", ""))
                try:
                    run = await service.get(ctx, RUN_DOCTYPE, run_name)
                    if run["data"].get("status") != "sent":
                        await service.update(ctx, RUN_DOCTYPE, run_name, {**run["data"], "status": "failed", "error": error.code}, run["version"])
                except DoctypeError:
                    pass
                try:
                    fresh = await service.get(ctx, RULE_DOCTYPE, item["name"])
                    await service.update(ctx, RULE_DOCTYPE, item["name"], {**fresh["data"], "last_error": error.code}, fresh["version"])
                except DoctypeError:
                    pass
        if failures:
            raise DoctypeError("email_report_failed", "Un ou plusieurs rapports n'ont pas pu être envoyés", status=503)

    async def _run_rule(self, service: DocumentService, ctx: RequestContext, name: str, data: Mapping[str, Any], today: date) -> None:
        if self._email is None:
            raise DoctypeError("email_unavailable", "L'extension de messagerie n'est pas disponible", status=503)
        problems = email_report_problems(service._registry, self._reports, data)
        if problems:
            raise ValidationFailed("La règle d'envoi de rapport est invalide", code="invalid_email_report", details=problems)
        report = self._reports.get(data["report"])
        for _ in range(MAX_RULES):
            due = date.fromisoformat(data["next_run"])
            if due > today or not data.get("enabled"):
                return
            due_text = due.isoformat()
            run_name = email_run_name(name, due_text)
            try:
                run = await service.get(ctx, RUN_DOCTYPE, run_name)
            except NotFound:
                run = await service.create(ctx, RUN_DOCTYPE, {
                    "report_rule": name, "run_date": due_text, "status": "sending", "sent_to": [], "error": "",
                }, name=run_name)
            if run["data"].get("status") != "sent":
                members = await self._directory.members(ctx.tenant_id) if self._directory is not None else None
                known = {person.email.lower() for person in (members or []) if person.email}
                recipients_list = recipients(data.get("recipients"))
                if not known or any(address not in known for address in recipients_list):
                    raise DoctypeError("email_recipient_unavailable", "Un destinataire n'est plus membre de l'organisation", status=422)
                result = await ReportService(service, self._reports).run(ctx, report.name, data.get("filters", {}), limit=200)
                attachment = report_csv(result)
                if len(attachment) > MAX_ATTACHMENT_BYTES:
                    raise ValidationFailed("Le CSV dépasse la taille maximale des pièces jointes", code="email_report_too_large")
                sent_to = list(run["data"].get("sent_to") or [])
                subject = data.get("subject") or f"{report.label} — {due_text}"
                subject = subject.replace("\r", " ").replace("\n", " ")
                run = await service.update(ctx, RUN_DOCTYPE, run_name, {**run["data"], "status": "sending", "error": ""}, run["version"])
                for address in recipients_list:
                    if address in sent_to:
                        continue
                    sent = await asyncio.wait_for(
                        self._email.send(
                            to=address,
                            subject=subject,
                            body=f"Rapport : {report.label}\nÉchéance : {due_text}\nLignes jointes : {len(result['items'])} sur {result['total']}",
                            is_html=False,
                            attachments=[{"filename": f"{report.name}-{due_text}.csv", "content": attachment, "mimetype": "text/csv; charset=utf-8"}],
                        ),
                        timeout=15,
                    )
                    if not sent:
                        raise DoctypeError("email_send_failed", "L'extension de messagerie a refusé le rapport", status=503)
                    sent_to.append(address)
                    run = await service.update(ctx, RUN_DOCTYPE, run_name, {**run["data"], "sent_to": sent_to}, run["version"])
                run = await service.update(ctx, RUN_DOCTYPE, run_name, {**run["data"], "status": "sent", "error": ""}, run["version"])
            fresh = await service.get(ctx, RULE_DOCTYPE, name)
            if fresh["data"].get("next_run") != due_text:
                return
            start = date.fromisoformat(fresh["data"]["start_date"])
            following = _next_date(due, start, fresh["data"]["frequency"], fresh["data"]["interval"])
            data = {**fresh["data"], "next_run": following.isoformat(), "last_run": due_text, "last_error": ""}
            await service.update(ctx, RULE_DOCTYPE, name, data, fresh["version"])

    def _log_error(self, message: str, **fields: Any) -> None:
        if self._log is not None:
            try:
                self._log.error(message, **fields)
            except Exception:
                pass