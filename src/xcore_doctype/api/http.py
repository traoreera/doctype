"""Routes HTTP génériques (process/doctype.md §10) : l'assemblage des routeurs, un par domaine.

Ces routes contournent le pipeline xcore (rate limit, audit IPC, `ContextVar`). Toutes dépendent
de `http_context` : chaque routeur la porte, donc une route ajoutée sans paramètre `ctx` reste couverte.
"""

from __future__ import annotations

from fastapi import APIRouter

from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.security.context import ContextSettings
from ..document import DocumentService, TenantDocumentProxy
from .definitions import build_definitions_router
from .devtools import build_devtools_router
from .documents import build_document_batches_router, build_document_states_router, build_documents_router
from .flow_nodes import build_flow_nodes_router
from .lists import build_lists_router
from .meta import build_meta_router
from .overrides import build_overrides_router
from .reports import build_reports_router
from .trash import build_trash_router
from .views import build_views_router


def build_router(documents: DocumentService, settings: ContextSettings, *, developer: bool = False, desk_extensions: DeskExtensions | None = None) -> APIRouter:
    base_documents = documents._service if isinstance(documents, TenantDocumentProxy) else documents
    if not isinstance(documents, TenantDocumentProxy):
        documents = TenantDocumentProxy(documents)  # type: ignore[assignment]
    router = APIRouter()
    # Aucun motif d'un domaine n'en recouvre un autre : l'ordre ne décide que de celui de la documentation OpenAPI.
    for part in (
        build_meta_router(documents, settings, desk_extensions),
        build_definitions_router(base_documents, settings),
        build_reports_router(base_documents, settings),
        build_flow_nodes_router(documents, settings),
        build_lists_router(documents, settings),
        build_trash_router(documents, settings),
        build_views_router(documents, settings),
        build_overrides_router(documents, settings),
        build_documents_router(documents, settings),
        build_document_states_router(documents, settings),
        build_document_batches_router(documents, settings),
        build_devtools_router(documents, settings, developer=developer),
    ):
        router.include_router(part)
    return router
