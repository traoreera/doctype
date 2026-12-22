"""Les rapports déclarés par les plugins (`reports.py`) : la liste de ceux que l'appelant peut lancer, et leur résultat."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query

from xcore_doctype.features.reports import ReportService
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard


def build_reports_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])
    report_service = ReportService(documents, documents._registry.reports())

    @router.get("/reports")
    async def reports(ctx: RequestContext = Depends(ctx_dep)):
        return await guard(report_service.available(ctx))

    @router.get("/reports/{report_name}")
    async def run_report(
        report_name: str,
        filters: str | None = None,
        limit: int | None = Query(None, ge=1, le=200),
        offset: int = Query(0, ge=0, le=100_000),
        ctx: RequestContext = Depends(ctx_dep),
    ):
        try:
            parsed = json.loads(filters) if filters else {}
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "report_filter", "message": "filters doit être un objet JSON"}) from None
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=422, detail={"code": "report_filter", "message": "filters doit être un objet JSON"})
        return await guard(report_service.run(ctx, report_name, parsed, limit=limit, offset=offset))

    return router
