"""Les proxys de tenant : rejouer chaque porte sur le registre de l'organisation de l'appel.

Extraits de `service.py` pour rester sous le plafond de 800 lignes de la refonte. `TenantDocumentProxy` enveloppe le
`DocumentService` racine (build_router, plugin) ; `TenantServiceProxy` fait de même pour un service secondaire.
"""

from __future__ import annotations

import inspect
from copy import copy
from typing import TYPE_CHECKING, Any

from xcore_doctype.security.context import RequestContext

if TYPE_CHECKING:  # pragma: no cover - uniquement pour les annotations
    from .service import DocumentService


class TenantDocumentProxy:
    """Lie les portes publiques de `DocumentService` au registre compilé pour le tenant de leur `RequestContext`."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    def __setattr__(self, name: str, value: Any) -> None:
        # Les services de la racine s'attribuent des collaborateurs (`documents.files`, `.notifications`, `.jobs`…) : l'écriture doit
        # atterrir sur le VRAI service, que le proxy ne fait qu'envelopper, jamais sur le proxy lui-même.
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._service, name, value)

    async def list_meta(self, ctx: RequestContext) -> list[dict[str, Any]]:
        service = await self._service.for_context(ctx)
        return await service.fetch_meta_list(ctx)

    async def for_context(self, ctx: RequestContext) -> DocumentService:
        return await self._service.for_context(ctx)

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._service, name)
        if name.startswith("_") or name == "for_context" or not inspect.iscoroutinefunction(target):
            return target

        async def invoke(*args: Any, **kwargs: Any) -> Any:
            ctx = args[0] if args and isinstance(args[0], RequestContext) else kwargs.get("ctx")
            if not isinstance(ctx, RequestContext):
                return await target(*args, **kwargs)
            service = await self._service.for_context(ctx)
            return await getattr(service, name)(*args, **kwargs)

        return invoke


class TenantServiceProxy:
    """Lie un service secondaire (fichiers, collaboration, impression) au registre du tenant de chaque opération."""

    def __init__(self, service: Any, documents: DocumentService) -> None:
        self._service, self._documents = service, documents

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._service, name)
        if name.startswith("_") or not inspect.iscoroutinefunction(target):
            return target

        async def invoke(*args: Any, **kwargs: Any) -> Any:
            ctx = args[0] if args and isinstance(args[0], RequestContext) else kwargs.get("ctx")
            if not isinstance(ctx, RequestContext):
                return await target(*args, **kwargs)
            service = copy(self._service)
            if getattr(service, "_docs", None) is self._documents:
                service._docs = await self._documents.for_context(ctx)
            for attr in ("_files", "_collab"):
                nested = getattr(service, attr, None)
                if nested is not None and not isinstance(nested, TenantServiceProxy) and hasattr(nested, "_docs"):
                    setattr(service, attr, TenantServiceProxy(nested, self._documents))
            return await getattr(service, name)(*args, **kwargs)

        return invoke
