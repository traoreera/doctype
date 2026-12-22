"""Mode développeur (devtools.py) : fermé par défaut (`doctype.desk.developer_mode`), il ne fait que lire et juger, jamais enregistrer."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from xcore_doctype.features import devtools
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard_sync


class DefinitionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    definition: Any


def build_devtools_router(documents: DocumentService, settings: ContextSettings, *, developer: bool = False) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/devtools/doctype/{doctype}")
    async def devtools_definition(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return guard_sync(lambda: devtools.definition(documents, ctx, doctype, enabled=developer))

    @router.post("/devtools/check")
    async def devtools_check(body: DefinitionBody, ctx: RequestContext = Depends(ctx_dep)):
        return guard_sync(lambda: devtools.check(documents, ctx, body.definition, enabled=developer))

    return router
