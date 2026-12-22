"""Ce que l'organisation écrit elle-même sur ses types : ses DocTypes propres (`tenant_doctypes.py`) et ses traductions
(`tenant_translations.py`). Les deux services exigent le grant d'administration et portent eux-mêmes sur le registre de l'organisation :
ils reçoivent donc le service racine, pas son proxy de tenant."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from xcore_doctype.features.tenant_doctypes import TenantDocTypeDefinitions
from xcore_doctype.features.tenant_translations import TenantTranslations
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DocumentService
from ._base import guard


def build_definitions_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])
    tenant_doctypes = TenantDocTypeDefinitions(documents)
    tenant_translations = TenantTranslations(documents)

    @router.get("/doctype-definitions")
    async def doctype_definitions(ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_doctypes.list(ctx))

    @router.put("/doctype-definitions")
    async def save_doctype_definition(body: dict, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_doctypes.save(ctx, body.get("definition") if isinstance(body, dict) else None))

    @router.post("/doctype-definitions/check")
    async def check_doctype_definition(body: dict, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_doctypes.check(ctx, body.get("definition") if isinstance(body, dict) else None))

    @router.delete("/doctype-definitions/{doctype}")
    async def delete_doctype_definition(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_doctypes.delete(ctx, doctype))

    @router.get("/translations/{language}")
    async def get_translations(language: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_translations.get(ctx, language))

    @router.put("/translations/{language}")
    async def save_translations(language: str, body: dict, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_translations.save(ctx, language, body.get("catalog")))

    @router.delete("/translations/{language}")
    async def delete_translations(language: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(tenant_translations.delete(ctx, language))

    return router
