"""Lire PLUSIEURS documents d'un coup : la liste, les agrégats, l'arbre, la recherche. Les mêmes filtres typés partout, jugés par le service."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from xcore_doctype.security.context import ContextSettings, RequestContext, http_context
from ..document import DEFAULT_PAGE, DocumentService
from ._base import guard, parse_filters


def build_lists_router(documents: DocumentService, settings: ContextSettings) -> APIRouter:
    ctx_dep = http_context(settings)
    router = APIRouter(dependencies=[Depends(ctx_dep)])

    @router.get("/list/{doctype}")
    async def doc_list(
        doctype: str,
        filters: str | None = Query(None, description="objet JSON d'égalités, ex. {\"type\": \"Entreprise\"}"),
        order_by: str = "modified",
        order: str = Query("desc", pattern="^(asc|desc)$"),
        limit: int = DEFAULT_PAGE,
        offset: int = 0,
        ctx: RequestContext = Depends(ctx_dep),
    ):
        parsed = parse_filters(filters)
        return await guard(
            documents.list(
                ctx, doctype, filters=parsed, order_by=order_by, descending=order == "desc", limit=limit, offset=offset
            )
        )

    @router.get("/aggregate/{doctype}")
    async def doc_aggregate(
        doctype: str,
        group_by: str | None = Query(None, description="champ Select, Link, Boolean, Date, ou docstatus / owner / creation / modified"),
        group_by2: str | None = Query(None, description="second axe de regroupement (matrice : lignes × colonnes)"),
        bucket: str | None = Query(None, description="day | month | year, pour l'axe temporel"),
        metrics: str = Query("count", description="mesures séparées par des virgules : count, sum:champ, avg:champ, min:champ, max:champ"),
        filters: str | None = Query(None, description="les filtres de /list"),
        periods: int | None = Query(None, description="les N dernières périodes, l'actuelle comprise (regroupement par date)"),
        limit: int = 50,
        ctx: RequestContext = Depends(ctx_dep),
    ):
        parsed = parse_filters(filters)
        return await guard(
            documents.aggregate(
                ctx, doctype, group_by=group_by, group_by2=group_by2, bucket=bucket, metrics=[m for m in metrics.split(",") if m],
                filters=parsed, periods=periods, limit=limit,
            )
        )

    @router.get("/tree/{doctype}")
    async def doc_tree(doctype: str, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.tree(ctx, doctype))

    @router.get("/search")
    async def global_search(q: str = "", limit: int = 10, ctx: RequestContext = Depends(ctx_dep)):
        return await guard(documents.global_search(ctx, q, limit=limit))

    @router.get("/search/{doctype}")
    async def doc_search(
        doctype: str,
        q: str = "",
        limit: int = 10,
        docstatus: str | None = Query(None, description="états admis, séparés par des virgules"),
        filters: str | None = Query(None, description="filtres JSON appliqués à la recherche"),
        ctx: RequestContext = Depends(ctx_dep),
    ):
        # Tout ce qui n'est pas un état part tel quel : c'est le service qui le refuse (422). `isdigit()` laissait passer « ² » jusqu'à `int()`.
        states = None if docstatus is None else [int(s) if s.strip() in ("0", "1", "2") else s for s in docstatus.split(",")]
        parsed = parse_filters(filters)
        return await guard(documents.search(ctx, doctype, q, limit=limit, docstatus=states, filters=parsed))

    return router
