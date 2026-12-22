"""Actions `@action` du plugin — domaine `misc` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import OPS_HISTORY_PURGE, OPS_TRASH_PURGE, _need

from datetime import UTC, datetime
from xcore.sdk import action, error, ok
from xcore_doctype.features import devtools
from xcore_doctype.security.context import RequestContext, ipc_operator
from xcore_doctype.core.errors import DoctypeError, ValidationFailed


class _MiscActions:

    @action("doc.collab.get")
    async def doc_collab_get(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.get(ctx, _need(payload, "doctype"), _need(payload, "name"))

        return await self._run("doc.collab.get", op)


    @action("doc.comment.add")
    async def doc_comment_add(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.add_comment(ctx, _need(payload, "doctype"), _need(payload, "name"), payload.get("content"))

        return await self._run("doc.comment.add", op)


    @action("doc.users.resolve")
    async def doc_users_resolve(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.resolve(ctx, payload.get("ids"))

        return await self._run("doc.users.resolve", op)


    @action("doc.notify")
    async def doc_notify(self, payload: dict) -> dict:
        """`{users, message, title?, doctype?, name?}` : écrire à des membres, au nom de l'appelant (la cloche ; voir `CollaborationService.notify`)."""

        async def op(ctx: RequestContext) -> dict:
            known = ("users", "message", "title", "doctype", "name")
            if extra := sorted(k for k in payload if k not in known):
                raise ValidationFailed(f"champs inconnus : {', '.join(extra)}")
            return await self.collaboration.notify(ctx, **{k: payload.get(k) for k in known})

        return await self._run("doc.notify", op)


    @action("doc.assign.many")
    async def doc_assign_many(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.assign_many(
                ctx, _need(payload, "doctype"), payload.get("names"),
                assignee=payload.get("assignee"), description=payload.get("description"), due_date=payload.get("due_date"),
            )

        return await self._run("doc.assign.many", op)


    @action("doc.assignment.update")
    async def doc_assignment_update(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            fields = {k: v for k, v in payload.items() if k != "id"}
            return await self.collaboration.update_assignment(ctx, _need(payload, "id"), **fields)

        return await self._run("doc.assignment.update", op)


    @action("doc.assignments.mine")
    async def doc_assignments_mine(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.collaboration.mine(ctx, status=payload.get("status", "open"), limit=payload.get("limit", 100))

        return await self._run("doc.assignments.mine", op)


    @action("doc.files.list")
    async def doc_files_list(self, payload: dict) -> dict:
        """L'écran « Fichiers » : les fichiers que des documents lisibles par l'appelant citent (voir `file_library.py`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.file_library.list(
                ctx,
                doctype=payload.get("doctype"),
                q=payload.get("q"),
                order_by=payload.get("order_by", "creation"),
                descending=payload.get("order", "desc") != "asc",
                limit=payload.get("limit", 20),
                offset=payload.get("offset", 0),
            )

        return await self._run("doc.files.list", op)


    @action("doc.files.detach")
    async def doc_files_detach(self, payload: dict) -> dict:
        """Détacher par l'écriture ordinaire : `{attachment}` ou `{doctype, name, field, file_id, version}`."""

        async def op(ctx: RequestContext) -> dict:
            known = ("attachment", "doctype", "name", "field", "file_id", "version")
            extra = sorted(k for k in payload if k not in known)
            if extra:
                raise ValidationFailed(f"champs inconnus : {', '.join(extra)}", code="detach_target")
            return await self.file_library.detach(ctx, **{k: payload.get(k) for k in known})

        return await self._run("doc.files.detach", op)


    @action("doc.devtools.check")
    async def devtools_check(self, payload: dict) -> dict:
        """Mode développeur : juger une définition de DocType comme au chargement, et rendre son YAML (rien n'est enregistré)."""

        async def op(ctx: RequestContext) -> dict:
            return devtools.check(self.documents, ctx, payload.get("definition"), enabled=self._developer)

        return await self._run("doc.devtools.check", op)

    @action(OPS_HISTORY_PURGE)
    async def ops_history_purge(self, payload: dict) -> dict:
        """Purge l'historique du tenant plus vieux qu'une date (D24) : `{"tenant": …, "before": "2026-01-01T00:00:00+00:00", "doctype"?: …}`.

        Action d'OPÉRATEUR, hors de `doc.*` : elle efface l'historique de n'importe quel tenant, alors que `allowed_callers: ["*"]` laisse
        tout plugin appeler ce plugin. Deux verrous, donc. (1) La ressource `ops.history.purge` n'est pas ouverte par le manifeste livré :
        PermissionEngine la refuse (`permission_denied`) tant que l'opérateur ne l'ajoute pas à SA copie du manifeste. (2) Le principal de
        l'appel doit porter le grant transverse (`doctype.cross_tenant_grant`, `admin:*` avec xauth) : un appel sans jeton, ou un plugin qui
        relaie la requête d'un utilisateur ordinaire, est refusé (`forbidden`). La rétention par document (`max_versions`) ne purge qu'à
        l'écriture du document ; celle-ci atteint les documents qu'on n'écrit plus et les documents supprimés. Renvoie le nombre d'entrées
        supprimées.
        """
        parsed = self._purge_request(payload)
        if isinstance(parsed, dict):
            return parsed
        tenant, before, doctype = parsed
        deleted = await self.documents.purge_history(tenant, before, doctype=doctype)
        return ok(deleted=deleted)

    @action(OPS_TRASH_PURGE)
    async def ops_trash_purge(self, payload: dict) -> dict:
        """Vide la corbeille du tenant de ce qui y est depuis avant une date, fichiers des champs compris :
        `{"tenant": …, "before": "2026-01-01T00:00:00+00:00", "doctype"?: …}`. Mêmes deux verrous que `ops.history.purge` (ressource
        fermée par le manifeste livré, grant transverse exigé). La corbeille n'a pas d'autre rétention : sans cette action, planifiée par
        l'opérateur, un document supprimé y reste. Renvoie le nombre de documents purgés."""
        parsed = self._purge_request(payload)
        if isinstance(parsed, dict):
            return parsed
        tenant, before, doctype = parsed
        try:
            purged = await self.documents.purge_trash(tenant, before, doctype=doctype)
        except DoctypeError as e:
            return error(e.message, e.code)
        return ok(purged=purged)

    def _purge_request(self, payload: dict) -> tuple[str, datetime, str | None] | dict:
        """`(tenant, before, doctype)` d'une purge d'opérateur, ou la réponse d'erreur à rendre telle quelle."""
        if not ipc_operator(self._settings):
            return error("Réservé à l'opérateur de la plateforme", "forbidden")
        body = payload or {}
        tenant = body.get("tenant")
        if not isinstance(tenant, str) or not tenant:
            return error("`tenant` est obligatoire", "missing_field")
        raw = body.get("before")
        if not isinstance(raw, str) or not raw:
            return error("`before` est obligatoire (ISO 8601, ex. 2026-01-01T00:00:00+00:00)", "missing_field")
        try:
            before = datetime.fromisoformat(raw)
        except ValueError:
            return error("`before` doit être une date ISO 8601", "invalid_payload")
        if before.tzinfo is None:
            before = before.replace(tzinfo=UTC)
        doctype = body.get("doctype")
        if doctype is not None and (not isinstance(doctype, str) or not doctype):
            return error("`doctype` doit être un nom de DocTypes", "invalid_payload")
        return tenant, before, doctype
