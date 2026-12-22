"""Un document : le lire et l'écrire, le faire changer d'état, et ce qui en traite une série (en lot, par CSV).

Trois routeurs, un par geste, que `http.py` monte ensemble. Droits, hooks et transactions sont l'affaire de `DocumentService` : ici, la
requête se lit et l'erreur se rend.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict

from xcore_doctype.features.csv_import import import_csv
from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DEFAULT_PAGE, DocumentService
from ._base import guard


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, Any]
    name: Any = None  # le nom choisi, pour un DocType `naming: prompt` (refusé pour tout autre nommage)


class UpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int
    data: dict[str, Any]


class RenameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_name: Any


class TransitionBody(BaseModel):
    """Soumettre ou annuler : la version lue par le client, comme pour une modification (D15)."""

    model_config = ConfigDict(extra="forbid")
    version: int


class WorkflowBody(TransitionBody):
    """Une transition de workflow : son nom, et la version lue — le serveur refuse si le document a bougé depuis."""

    action: str


class BulkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Any
    names: Any
    data: Any = None


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: Any
    mode: Any = "insert"


def build_documents_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    """Un document à la fois : ses valeurs, son nom, et ce qui l'entoure (historique, citations, brouillons qu'on peut en tirer)."""
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/doc/{doctype}/{name}")
    async def doc_get(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.get(ctx, doctype, name))

    @router.post("/doc/{doctype}", status_code=201)
    async def doc_create(doctype: str, body: CreateBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.create(ctx, doctype, body.data, name=body.name))

    @router.put("/doc/{doctype}/{name}")
    async def doc_update(doctype: str, name: str, body: UpdateBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.update(ctx, doctype, name, body.data, body.version))

    @router.post("/doc/{doctype}/{name}/rename")
    async def doc_rename(doctype: str, name: str, body: RenameBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.rename(ctx, doctype, name, body.new_name))

    @router.delete("/doc/{doctype}/{name}", status_code=204)
    async def doc_delete(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        await guard(documents.delete(ctx, doctype, name))
        return Response(status_code=204)

    @router.get("/history/{doctype}/{name}")
    async def doc_history(
        doctype: str, name: str, limit: int = DEFAULT_PAGE, offset: int = 0, ctx: RequestContext = Depends(ctx_dep)
    ):
        return await guard(documents.history(ctx, doctype, name, limit=limit, offset=offset))

    @router.get("/connections/{doctype}/{name}")
    async def connections(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.connections(ctx, doctype, name))

    @router.get("/mappings/{doctype}/{name}")
    async def doc_mappings(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        """Ce que l'appelant peut CRÉER depuis ce document (le menu « Créer > »). Une source entièrement servie n'offre rien."""
        return await guard(documents.available_mappings(ctx, doctype, name))

    @router.get("/map/{doctype}/{source}/{name}")
    async def doc_map(doctype: str, source: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        """Les valeurs d'un brouillon de `doctype` prérempli depuis `source`/`name`. N'ÉCRIT RIEN : le client enregistre ensuite."""
        return await guard(documents.mapped_values(ctx, doctype, source, name))

    return router


def build_document_states_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    """L'état d'un document : soumettre, annuler, amender, ou suivre son workflow."""
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.post("/doc/{doctype}/{name}/submit")
    async def doc_submit(doctype: str, name: str, body: TransitionBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.submit(ctx, doctype, name, body.version))

    @router.post("/doc/{doctype}/{name}/cancel")
    async def doc_cancel(doctype: str, name: str, body: TransitionBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.cancel(ctx, doctype, name, body.version))

    @router.post("/doc/{doctype}/{name}/amend", status_code=201)
    async def doc_amend(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.amend(ctx, doctype, name))

    @router.get("/transitions/{doctype}/{name}")
    async def doc_transitions(doctype: str, name: str, ctx: RequestContext = Depends(ctx_dep)):
        """Ce que l'appelant peut faire maintenant sur ce document : l'état courant et les transitions ouvertes."""
        return await guard(documents.available_transitions(ctx, doctype, name))

    @router.post("/doc/{doctype}/{name}/transition")
    async def doc_workflow_transition(doctype: str, name: str, body: WorkflowBody, ctx: RequestContext = Depends(ctx_dep)):
        """Fait passer le document à l'état suivant du workflow. C'est ce qui remplace `/submit` sur un type qui en a un."""
        return await guard(documents.workflow_transition(ctx, doctype, name, body.action, body.version))

    return router


def build_document_batches_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    """Une série de documents : chacun est écrit seul, la réponse rend compte de chacun."""
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.post("/bulk/{doctype}")
    async def doc_bulk(doctype: str, body: BulkBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.bulk(ctx, doctype, body.action, body.names, data=body.data))

    @router.post("/import/{doctype}")
    async def doc_import(doctype: str, body: ImportBody, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(import_csv(documents, ctx, doctype, body.content, body.mode))

    return router
