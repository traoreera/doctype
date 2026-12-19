"""Routes des clés d'API (apikeys.py) : créer, lister, révoquer — chacun SES clés, avec une session.

Le secret complet n'est rendu qu'à la création (`POST /api-keys`) ; ensuite la liste ne montre que le préfixe. Une clé
s'authentifie ensuite comme `Authorization: Bearer xdtk_…` sur les routes HTTP (voir `context.http_context`).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xcore_doctype.features.apikeys import ApiKeyService
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from xcore_doctype.core.errors import DoctypeError


class CreateKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=140)


def build_apikeys_router(keys: ApiKeyService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/api-keys")
    async def list_keys(ctx: RequestContext = Depends(ctx_dep)):
        try:
            return {"items": await keys.list(ctx)}
        except DoctypeError as e:
            _raise(e)

    @router.post("/api-keys", status_code=201)
    async def create_key(body: CreateKeyBody, ctx: RequestContext = Depends(ctx_dep)):
        try:
            return await keys.create(ctx, body.label)
        except DoctypeError as e:
            _raise(e)

    @router.delete("/api-keys/{key_id}")
    async def revoke_key(key_id: str, ctx: RequestContext = Depends(ctx_dep)):
        try:
            return await keys.revoke(ctx, key_id)
        except DoctypeError as e:
            _raise(e)

    return router


def _raise(e: DoctypeError) -> None:
    raise HTTPException(status_code=e.status, detail=e.as_detail()) from e
