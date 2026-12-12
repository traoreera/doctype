"""Actions `@action` du plugin — domaine `doc` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
from xcore.sdk import action, error, ok
from xcore_doctype.security.context import RequestContext
from xcore_doctype.core.errors import DoctypeError, NotFound
from xcore_doctype.features.csv_import import import_csv



class _DocActions:

    @action("doc.get")
    async def doc_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.get(ctx, _need(payload, "doctype"), _need(payload, "name"))}

        return await self._run("doc.get", op)


    @action("doc.list")
    async def doc_list(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.list(
                ctx,
                _need(payload, "doctype"),
                filters=payload.get("filters"),
                order_by=payload.get("order_by", "modified"),
                descending=payload.get("order", "desc") != "asc",
                limit=payload.get("limit", 20),
                offset=payload.get("offset", 0),
            )

        return await self._run("doc.list", op)


    @action("doc.aggregate")
    async def doc_aggregate(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.aggregate(
                ctx,
                _need(payload, "doctype"),
                group_by=payload.get("group_by"),
                group_by2=payload.get("group_by2"),
                bucket=payload.get("bucket"),
                metrics=payload.get("metrics"),
                filters=payload.get("filters"),
                periods=payload.get("periods"),
                limit=payload.get("limit", 50),
            )

        return await self._run("doc.aggregate", op)


    @action("doc.search")
    async def doc_search(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.search(
                ctx, _need(payload, "doctype"), payload.get("q", ""), limit=payload.get("limit", 10),
                docstatus=payload.get("docstatus"), filters=payload.get("filters")
            )

        return await self._run("doc.search", op)


    @action("doc.global_search")
    async def doc_global_search(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.global_search(ctx, payload.get("q", ""), limit=payload.get("limit", 10))

        return await self._run("doc.global_search", op)


    @action("doc.history")
    async def doc_history(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.history(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                limit=payload.get("limit", 20), offset=payload.get("offset", 0),
            )

        return await self._run("doc.history", op)


    @action("doc.check_unique")
    async def doc_check_unique(self, payload: dict) -> dict:
        """Contrôle rétroactif de l'unicité (D25) : les valeurs `unique` déjà en double, l'installation entière ou un type.

        Appel d'opérateur (clé du plugin) : rien n'est écrit ni corrigé, le résultat nomme les documents fautifs.
        Charge : `{"doctypes"?: ["…"], "tenant"?: …}` (sous RLS, `tenant` est obligatoire).
        """
        body = payload or {}
        doctypes = body.get("doctypes")
        if doctypes is not None and (not isinstance(doctypes, list) or not doctypes or not all(isinstance(d, str) for d in doctypes)):
            return error("`doctypes` doit être une liste de noms de DocTypes", "invalid_payload")
        tenant = body.get("tenant")
        if tenant is not None and (not isinstance(tenant, str) or not tenant):
            return error("`tenant` doit être l'identifiant d'une organisation", "invalid_payload")
        try:
            conflicts = await self.documents.check_unique(doctypes=doctypes, tenant=tenant)
        except NotFound:
            return error("DocType inconnu", "doctype_not_found")
        except DoctypeError as e:  # RLS actif sans `tenant`
            return error(e.message, e.code)
        return ok(conflicts=conflicts)


    @action("doc.tree")
    async def doc_tree(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.tree(ctx, _need(payload, "doctype"))

        return await self._run("doc.tree", op)


    @action("doc.mentionable")
    async def doc_mentionable(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.mentionable(ctx, _need(payload, "doctype"), _need(payload, "name"), q=payload.get("q", ""))

        return await self._run("doc.mentionable", op)


    @action("doc.assign")
    async def doc_assign(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.assign(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                assignee=payload.get("assignee"), description=payload.get("description"), due_date=payload.get("due_date"),
            )

        return await self._run("doc.assign", op)


    @action("doc.save")
    async def doc_save(self, payload: dict) -> dict:
        """Sans `name` : création (`new_name` : le nom choisi d'un DocType `naming: prompt`). Avec `name` : mise à jour, `version` obligatoire (D15)."""

        async def op(ctx: RequestContext) -> dict:
            doctype, data = _need(payload, "doctype"), _need(payload, "data")
            name = payload.get("name")
            if name is None:
                return {"doc": await self.documents.create(ctx, doctype, data, name=payload.get("new_name"))}
            return {"doc": await self.documents.update(ctx, doctype, name, data, payload.get("version"))}

        return await self._run("doc.save", op)


    @action("doc.submit")
    async def doc_submit(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.submit(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("version"))}

        return await self._run("doc.submit", op)


    @action("doc.transitions")
    async def doc_transitions(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.available_transitions(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.transitions", op)


    @action("doc.mappings")
    async def doc_mappings(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.available_mappings(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.mappings", op)


    @action("doc.map")
    async def doc_map(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.mapped_values(
                ctx, _need(payload, "doctype"), _need(payload, "source"), _need(payload, "name")
            )

        return await self._run("doc.map", op)


    @action("doc.transition")
    async def doc_workflow_transition(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.workflow_transition(
                ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("action"), payload.get("version"))}

        return await self._run("doc.transition", op)


    @action("doc.cancel")
    async def doc_cancel(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.cancel(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("version"))}

        return await self._run("doc.cancel", op)


    @action("doc.rename")
    async def doc_rename(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.rename(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("new_name"))}

        return await self._run("doc.rename", op)


    @action("doc.connections")
    async def doc_connections(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.documents.connections(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.connections", op)


    @action("doc.bulk")
    async def doc_bulk(self, payload: dict) -> dict:
        """Une action sur plusieurs documents : `action` (`update`|`delete`|`submit`|`cancel`), `names`, `data` (pour `update`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.documents.bulk(ctx, _need(payload, "doctype"), payload.get("action"), payload.get("names"), data=payload.get("data"))

        return await self._run("doc.bulk", op)


    @action("doc.import")
    async def doc_import(self, payload: dict) -> dict:
        """Import CSV : `content` (le texte du fichier), `mode` (`insert` | `update`) ; un document par ligne, rapport ligne à ligne."""

        async def op(ctx: RequestContext) -> dict:
            return await import_csv(self.documents, ctx, _need(payload, "doctype"), payload.get("content"), payload.get("mode", "insert"))

        return await self._run("doc.import", op)


    @action("doc.amend")
    async def doc_amend(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return {"doc": await self.documents.amend(ctx, _need(payload, "doctype"), _need(payload, "name"))}

        return await self._run("doc.amend", op)


    @action("doc.delete")
    async def doc_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            await self.documents.delete(ctx, _need(payload, "doctype"), _need(payload, "name"))
            return {}

        return await self._run("doc.delete", op)

    # ── Interne ───────────────────────────────────────────────
