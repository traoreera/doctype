"""Plugin-declared, bounded document reports; their rows still pass through `DocumentService.list`."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints
from typing_extensions import Annotated

from xcore_doctype.security.context import RequestContext
from xcore_doctype.core.errors import DoctypeError, InvalidDefinition, NotFound, PermissionDenied, ValidationFailed
from xcore_doctype.security.permissions import field_access, scope_for
from xcore_doctype.core.schema import FILE_TYPES, DocTypeDef

if TYPE_CHECKING:
    from xcore_doctype.document import DocumentService

_OWNER = re.compile(r"^[a-z0-9_]+$")
_NAME = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
_DOCTYPE = Annotated[str, StringConstraints(min_length=1, max_length=63)]
_FIELD = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]


class _ReportYAML(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: StrictInt
    name: _NAME
    label: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    doctype: _DOCTYPE
    columns: Annotated[list[_FIELD], Field(min_length=1, max_length=50)]
    filters: Annotated[list[_FIELD], Field(max_length=25)] = Field(default_factory=list)
    order_by: _FIELD | None = None
    descending: StrictBool = False
    page_size: Annotated[StrictInt, Field(ge=1, le=200)] = 50


@dataclass(frozen=True, slots=True)
class ReportDefinition:
    name: str
    owner: str
    label: str
    doctype: str
    columns: tuple[str, ...]
    filters: tuple[str, ...]
    order_by: str | None
    descending: bool
    page_size: int


def parse_report(raw: Any, *, owner: str, source: str) -> ReportDefinition:
    if not _OWNER.fullmatch(owner):
        raise InvalidDefinition(f"{source}: propriétaire de rapport invalide {owner!r}")
    try:
        spec = _ReportYAML.model_validate(raw)
    except Exception as error:
        raise InvalidDefinition(f"{source}: définition de rapport invalide ({error})") from error
    if spec.schema_version != 1:
        raise InvalidDefinition(f"{source}: schema_version attendu : 1")
    if len(set(spec.columns)) != len(spec.columns) or len(set(spec.filters)) != len(spec.filters):
        raise InvalidDefinition(f"{source}: colonnes et filtres sans doublons")
    if spec.order_by is not None and spec.order_by not in spec.columns:
        raise InvalidDefinition(f"{source}: order_by doit être une colonne du rapport")
    return ReportDefinition(f"{owner}.{spec.name}", owner, spec.label, spec.doctype, tuple(spec.columns), tuple(spec.filters), spec.order_by, spec.descending, spec.page_size)


def check_report(report: ReportDefinition, definition: DocTypeDef, *, source: str) -> None:
    if definition.istable or definition.source is not None:
        raise InvalidDefinition(f"{source}: un rapport vise un DocType stocké, pas une table de lignes ou un type virtuel")
    fields = definition.field_map
    for field in (*report.columns, *report.filters):
        item = fields.get(field)
        if item is None:
            raise InvalidDefinition(f"{source}: champ inconnu {field!r} sur {definition.name}")
        if item.hidden or item.fieldtype in ("Table", *FILE_TYPES, "Password", "JSON", "TextEditor"):
            raise InvalidDefinition(f"{source}: champ non publiable {field!r} sur {definition.name}")


class ReportRegistry:
    def __init__(self) -> None:
        self._reports: dict[str, ReportDefinition] = {}

    def clone(self) -> "ReportRegistry":
        copy = ReportRegistry()
        copy._reports = self._reports.copy()
        return copy

    def register(self, report: ReportDefinition, *, source: str) -> None:
        if report.name in self._reports:
            raise InvalidDefinition(f"{source}: rapport {report.name!r} déjà défini")
        self._reports[report.name] = report

    def get(self, name: str) -> ReportDefinition:
        found = self._reports.get(name)
        if found is None:
            raise NotFound(f"Rapport {name!r} introuvable", code="report_not_found")
        return found

    def all(self) -> list[ReportDefinition]:
        return sorted(self._reports.values(), key=lambda item: (item.owner, item.name))

    def unregister_owner(self, owner: str) -> None:
        self._reports = {name: report for name, report in self._reports.items() if report.owner != owner}

    def load_dir(self, directory: Path, *, owner: str, definitions: Mapping[str, DocTypeDef]) -> list[str]:
        if not directory.is_dir():
            return []
        parsed: list[tuple[ReportDefinition, str]] = []
        for path in sorted(p for p in directory.iterdir() if p.suffix in (".yaml", ".yml", ".json")):
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
                report = parse_report(raw, owner=owner, source=str(path))
                definition = definitions.get(report.doctype)
                if definition is None:
                    raise InvalidDefinition(f"{path}: DocType inconnu {report.doctype!r} (le plugin doit le `requires`)")
                check_report(report, definition, source=str(path))
                if report.name in self._reports or any(r.name == report.name for r, _ in parsed):
                    raise InvalidDefinition(f"{path}: rapport {report.name!r} déjà défini")
                parsed.append((report, str(path)))
            except (OSError, ValueError, yaml.YAMLError, InvalidDefinition) as error:
                raise InvalidDefinition(str(error)) from error
        for report, _ in parsed:
            self._reports[report.name] = report
        return [report.name for report, _ in parsed]


class ReportService:
    def __init__(self, documents: "DocumentService", reports: ReportRegistry) -> None:
        self._documents, self._reports = documents, reports

    async def available(self, ctx: RequestContext) -> dict[str, Any]:
        self._documents._enter(ctx, "reports.list")
        service = await self._documents.for_context(ctx)
        items = []
        for report in self._reports.all():
            try:
                compiled = service._doctype(report.doctype)
                if not self._readable(report, compiled.definition, ctx):
                    continue
            except DoctypeError:
                continue
            items.append({"name": report.name, "label": report.label, "doctype": report.doctype, "filters": list(report.filters), "page_size": report.page_size})
        return {"items": items}

    async def run(self, ctx: RequestContext, name: str, filters: Any = None, limit: Any = None, offset: Any = 0) -> dict[str, Any]:
        self._documents._enter(ctx, "reports.run", name)
        report = self._reports.get(name)
        service = await self._documents.for_context(ctx)
        compiled = service._doctype(report.doctype)
        definition = compiled.definition
        if not self._readable(report, definition, ctx):
            raise PermissionDenied()
        if filters is None:
            filters = {}
        if not isinstance(filters, dict) or set(filters) - set(report.filters):
            raise ValidationFailed("Le rapport refuse un filtre non déclaré", code="report_filter")
        page_size = report.page_size if limit is None else min(report.page_size, limit) if isinstance(limit, int) else 0
        if page_size < 1 or not isinstance(offset, int) or offset < 0:
            raise ValidationFailed("pagination de rapport invalide", code="report_pagination")
        order_by = report.order_by or "modified"
        descending = report.descending if report.order_by is not None else True
        page = await service.list(ctx, report.doctype, filters=filters, order_by=order_by, descending=descending, limit=page_size, offset=offset)
        fields = {field.fieldname: field for field in definition.fields}
        columns = [{"fieldname": name, "label": fields[name].label or name, "fieldtype": fields[name].fieldtype} for name in report.columns]
        rows = [{"name": item["name"], "data": {name: item["data"].get(name) for name in report.columns}} for item in page["items"]]
        return {"name": report.name, "label": report.label, "doctype": report.doctype, "columns": columns, "items": rows, "total": page["total"], "limit": page_size, "offset": offset}

    @staticmethod
    def _readable(report: ReportDefinition, definition: DocTypeDef, ctx: RequestContext) -> bool:
        if not scope_for(definition, ctx, "read").granted:
            return False
        access = field_access(definition, ctx)
        return not set(report.columns + report.filters).intersection(access.hidden)