"""Per-organisation translation overlays, with plugin catalogues as their fallback."""

from __future__ import annotations

import json
from typing import Any

from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DoctypeError, InvalidDefinition, PermissionDenied, ValidationFailed
from xcore_doctype.features.overrides import KIND_TRANSLATION
from xcore_doctype.features.translations import LANGUAGE_RE, parse_catalog

MAX_CATALOG_BYTES = 256_000
_ADMIN_GRANT = "system:system_settings:write"


class TenantTranslations:
    def __init__(self, documents: DocumentService) -> None:
        self._documents = documents

    def _authorize(self, ctx: RequestContext) -> None:
        self._documents._enter(ctx, "translations.manage")
        if not ctx.is_system and _ADMIN_GRANT not in ctx.permissions:
            raise PermissionDenied()

    @staticmethod
    def _language(language: str) -> str:
        if not isinstance(language, str) or not LANGUAGE_RE.fullmatch(language):
            raise ValidationFailed("La langue doit être un code de deux lettres, par exemple `fr` ou `en`", code="invalid_language")
        return language

    async def get(self, ctx: RequestContext, language: str) -> dict[str, Any]:
        self._authorize(ctx)
        language = self._language(language)
        async with self._documents._query(ctx) as q:
            stored = await q.get_override(KIND_TRANSLATION, language)
        organization = stored.get("config", {}) if stored else {"messages": {}, "context": {}}
        try:
            own_messages, own_context = parse_catalog(organization, source=f"organisation:{ctx.tenant_id}/{language}")
        except InvalidDefinition:
            raise DoctypeError("translation_invalid", "Le catalogue de l'organisation est invalide", status=503) from None
        inherited_messages, inherited_context = self._documents.translations.catalog(language)
        effective = {"messages": {**inherited_messages, **own_messages}, "context": {**inherited_context, **own_context}}
        return {
            "language": language,
            "inherited": {"messages": inherited_messages, "context": inherited_context},
            "organization": {"messages": own_messages, "context": own_context},
            "catalog": effective,
        }

    async def save(self, ctx: RequestContext, language: str, raw: Any) -> dict[str, Any]:
        self._authorize(ctx)
        language = self._language(language)
        try:
            messages, context = parse_catalog(raw, source=f"organisation:{ctx.tenant_id}/{language}")
        except InvalidDefinition as error:
            raise ValidationFailed(str(error), code="invalid_translation") from None
        catalog = {"messages": messages, "context": context}
        if len(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_CATALOG_BYTES:
            raise ValidationFailed(f"Le catalogue dépasse {MAX_CATALOG_BYTES} octets", code="translation_too_large")
        async with self._documents._query(ctx) as q:
            await q.put_override(KIND_TRANSLATION, language, owner="org", config=catalog)
        return await self.get(ctx, language)

    async def delete(self, ctx: RequestContext, language: str) -> dict[str, bool]:
        self._authorize(ctx)
        language = self._language(language)
        async with self._documents._query(ctx) as q:
            await q.delete_override(KIND_TRANSLATION, language)
        return {"deleted": True}