"""Tenant-scoped DocType definitions, stored as organisation overrides."""

from __future__ import annotations

import json
from typing import Any, Mapping

from xcore_doctype.security.context import RequestContext
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DoctypeError, InvalidDefinition, PermissionDenied, ValidationFailed
from xcore_doctype.features.overrides import KIND_TENANT_DOCTYPE
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import DocTypeDef, parse_definition

ADMIN_GRANT = "system:system_settings:write"
_ACTIONS = ("read", "write", "create", "delete", "import", "export", "print", "email")
_SUBMIT_ACTIONS = ("submit", "cancel")


class TenantDocTypeDefinitions:
    def __init__(self, documents: DocumentService) -> None:
        self._documents = documents

    def _authorize(self, ctx: RequestContext) -> None:
        self._documents._enter(ctx, "doctype.definitions")
        if not ctx.is_system and ADMIN_GRANT not in ctx.permissions:
            raise PermissionDenied()

    async def list(self, ctx: RequestContext) -> dict[str, Any]:
        self._authorize(ctx)
        async with self._documents._query(ctx) as q:
            stored = await q.overrides(KIND_TENANT_DOCTYPE)
        items = [
            {"name": item["target"], "definition": item.get("config", {}).get("definition")}
            for item in stored
            if isinstance(item.get("config"), dict) and isinstance(item["config"].get("definition"), dict)
        ]
        return {"items": sorted(items, key=lambda item: item["name"])}

    async def check(self, ctx: RequestContext, raw: Any) -> dict[str, Any]:
        self._authorize(ctx)
        candidate, definition = self._normalize(ctx, raw)
        stored = await self._stored(ctx)
        self._compile({**stored, definition.name: candidate})
        return {"name": definition.name, "views": definition.available_views(), "grants": sorted(definition.grant_specs())}

    async def save(self, ctx: RequestContext, raw: Any) -> dict[str, Any]:
        self._authorize(ctx)
        candidate, definition = self._normalize(ctx, raw)
        name = definition.name
        stored = await self._stored(ctx)
        if name in stored:
            previous = parse_definition(stored[name], source=f"organisation:{ctx.tenant_id}/{name}", stored=True)
            if self._schema_signature(previous) != self._schema_signature(definition):
                await self._require_unused(ctx, name)
        self._compile({**stored, name: candidate})
        async with self._documents._query(ctx) as q:
            await q.put_override(KIND_TENANT_DOCTYPE, name, owner="org", config={"definition": candidate})
        self._documents.on_types()  # un plugin parti a pu laisser des index sous ce nom : ils ne sont pas faits pour ce type
        return {"name": name, "definition": candidate, "views": definition.available_views(), "grants": sorted(definition.grant_specs())}

    def _normalize(self, ctx: RequestContext, raw: Any) -> tuple[dict[str, Any], DocTypeDef]:
        if not isinstance(raw, dict):
            raise ValidationFailed("definition doit être un objet", code="invalid_definition")
        candidate = dict(raw)
        name = candidate.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValidationFailed("Le DocType doit avoir un nom", code="invalid_definition")
        if self._documents._registry.has(name):
            raise ValidationFailed(f"{name!r} appartient déjà à un plugin", code="doctype_exists")
        if candidate.get("indexes"):
            # Un index se pose sur la table que TOUTES les organisations partagent : ce n'est pas à l'une d'elles de le décider.
            raise ValidationFailed("Une définition d'organisation ne déclare pas d'index", code="invalid_definition")
        if candidate.get("istable") is not True:
            if candidate.get("module") not in (None, "custom"):
                raise ValidationFailed("Une définition d'organisation doit appartenir au module `custom`", code="invalid_definition")
            candidate["module"] = "custom"
            permissions = candidate.get("permissions")
            if permissions is None:
                permissions = {}
            if not isinstance(permissions, dict):
                raise ValidationFailed("permissions doit être un objet", code="invalid_definition")
            permissions = dict(permissions)
            for action in _ACTIONS + (_SUBMIT_ACTIONS if candidate.get("submittable") is True else ()):
                permissions.setdefault(action, [ADMIN_GRANT])
            candidate["permissions"] = permissions
        try:
            definition = parse_definition(candidate, source=f"organisation:{ctx.tenant_id}/{name}")
            if definition.source is not None or definition.hooks.all_refs():
                raise InvalidDefinition("Les DocTypes d'organisation n'acceptent ni source virtuelle ni hooks")
        except DoctypeError:
            raise
        except Exception as error:
            raise ValidationFailed(str(error), code="invalid_definition") from None
        return candidate, definition

    async def delete(self, ctx: RequestContext, name: str) -> dict[str, bool]:
        self._authorize(ctx)
        stored = await self._stored(ctx)
        if name not in stored:
            raise DoctypeError("doctype_not_found", f"DocType {name!r} introuvable", status=404)
        await self._require_unused(ctx, name)
        registry = self._compile(stored)
        if self._table_parents(registry, name):
            raise DoctypeError("doctype_in_use", "Un autre DocType de l'organisation utilise cette table", status=409)
        referrers = [ref.doctype for ref in registry.referrers(name) if ref.doctype != name]
        if referrers:
            raise DoctypeError("doctype_in_use", "Un autre DocType de l'organisation le référence", status=409)
        async with self._documents._query(ctx) as q:
            await q.delete_override(KIND_TENANT_DOCTYPE, name)
        return {"deleted": True}

    async def _stored(self, ctx: RequestContext) -> dict[str, dict[str, Any]]:
        async with self._documents._query(ctx) as q:
            items = await q.overrides(KIND_TENANT_DOCTYPE)
        return {
            item["target"]: item["config"]["definition"]
            for item in items
            if isinstance(item.get("config"), dict) and isinstance(item["config"].get("definition"), dict)
        }

    async def _require_unused(self, ctx: RequestContext, name: str) -> None:
        system = RequestContext.system(ctx.tenant_id, "custom-doctype-definition")
        service = await self._documents.for_context(ctx)
        compiled = service._registry.get(name)
        # A schema change after the first document (or child row) would reinterpret stored data without a migration.
        parents = self._table_parents(service._registry, name) if compiled.definition.istable else {name}
        for parent in parents:
            page = await service.list(system, parent, limit=1)
            if page["total"]:
                raise DoctypeError("doctype_in_use", "Cette définition a déjà des documents et ne peut plus être modifiée", status=409)

    @staticmethod
    def _table_parents(registry: DocTypeRegistry, child: str) -> set[str]:
        return {
            name
            for name in registry.names()
            if not registry.get(name).definition.istable
            and any(field.fieldtype == "Table" and field.options == child for field in registry.get(name).definition.fields)
        }

    @staticmethod
    def _schema_signature(definition: DocTypeDef) -> str:
        value = definition.model_dump(mode="json", exclude_none=True)
        # Ni l'affichage (l'aide à la saisie comprise), ni les droits, ni les automatisations ne changent la lecture des documents déjà enregistrés.
        for key in ("label", "icon", "title_field", "layout", "views", "permissions", "automations"):
            value.pop(key, None)
        for field in value["fields"]:
            for key in ("label", "description", "in_list_view", "picker", "picker_from", "picker_types"):
                field.pop(key, None)
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _compile(self, definitions: Mapping[str, dict[str, Any]]) -> DocTypeRegistry:
        registry = self._documents._registry.clone()
        parsed: list[tuple[DocTypeDef, str]] = []
        for name, raw in definitions.items():
            definition = parse_definition(raw, source=f"organisation:{name}", stored=True)  # `_normalize` a jugé la nouvelle
            if definition.name != name:
                raise InvalidDefinition(f"{name!r}: le nom du DocType ne correspond pas à sa clé")
            if definition.source is not None or definition.hooks.all_refs():
                raise InvalidDefinition(f"{name!r}: les DocTypes d'organisation n'acceptent ni source virtuelle ni hooks")
            if not definition.istable and definition.module != "custom":
                raise InvalidDefinition(f"{name!r}: `module` doit être `custom`")
            parsed.append((definition, name))
        for definition, source in sorted(parsed, key=lambda item: not item[0].istable):
            registry.register(definition, source=f"organisation:{source}", owner="custom")
        registry.validate_links([definition.name for definition, _ in parsed])
        return registry