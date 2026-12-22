"""La corbeille : liste, restauration, purge."""

from __future__ import annotations


from dataclasses import replace
from datetime import datetime
from typing import Any, Mapping, Sequence


from xcore_doctype.core.builder import CompiledDocType
from xcore_doctype.security.context import RequestContext
from xcore_doctype.core.errors import (
    DoctypeError,
    NotFound,
    ValidationFailed,
)
from xcore_doctype.store.query import Query
from xcore_doctype.core.schema import FILE_TYPES

from xcore_doctype.document.common import MAX_TRASH_PAGE
from .common import _sealed  # noqa: F401


class _Trash:

    # ── Corbeille (process/programme.md groupe 2, élément 7) ──
    @staticmethod
    def _field_files(compiled: CompiledDocType, data: Mapping[str, Any]) -> list[str]:
        return [str(data[f.fieldname]) for f in compiled.definition.fields if f.fieldtype in FILE_TYPES and data.get(f.fieldname)]

    def _trash_type(self, doctype: str) -> CompiledDocType:
        """Un type dont les documents passent par la corbeille : stocké ici (pas unique, pas virtuel ; un enfant n'existe pas seul)."""
        compiled = self._doctype(doctype)
        d = compiled.definition
        if d.single or d.source is not None:
            raise ValidationFailed(f"{doctype} n'a pas de corbeille (document unique ou virtuel)", code="no_trash")
        return compiled

    def _trash_item(self, compiled: CompiledDocType, row: Mapping[str, Any]) -> dict[str, Any]:
        d = compiled.definition
        title = row["data"].get(d.title_field) if d.title_field else None
        return {
            "id": row["id"], "name": row["name"], "title": title if isinstance(title, str) and title else None,
            "owner": row["owner"], "deleted_by": row["deleted_by"], "deleted_at": row["deleted_at"].isoformat(),
            "creation": row["creation"].isoformat(), "workflow_state": row["workflow_state"],
            "data": self._masked(d.secret_fields, row["data"]),  # un secret ne sort pas plus de la corbeille que du document
        }

    async def trash(self, ctx: RequestContext, doctype: str, *, offset: Any = 0, limit: Any = 20) -> dict[str, Any]:
        """Les documents de ce type à la corbeille que l'appelant pouvait LIRE (son périmètre, jugé sur le document tel qu'il était)."""
        self._enter(ctx, "doc.trash.list", doctype)
        compiled = self._trash_type(doctype)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValidationFailed("offset : un entier positif", code="invalid_page")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_TRASH_PAGE:
            raise ValidationFailed(f"limit : de 1 à {MAX_TRASH_PAGE}", code="invalid_page")
        read = replace(self._scope(ctx, compiled, "read"), share=False)  # les partages sont partis avec le document
        async with self._query(ctx) as q:
            rows, total = await q.trash_page(doctype, scope=read, offset=offset, limit=limit)
        access = self._access(ctx, compiled)  # la corbeille montre le document tel qu'il était : sans ce qu'il n'aurait pas lu
        items = [self._trash_item(compiled, r) for r in rows]
        return {"items": [{**i, "data": access.readable(i["data"])} for i in items], "total": total, "offset": offset, "limit": limit}

    async def _trashed(self, ctx: RequestContext, q: Query, compiled: CompiledDocType, trash_id: Any, *, lock: bool = False) -> dict[str, Any]:
        if not isinstance(trash_id, str) or not trash_id:
            raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        read = replace(self._scope(ctx, compiled, "read"), share=False)
        row = await q.trash_get(compiled.definition.name, trash_id, scope=read, lock=lock)
        if row is None:  # absent, ou hors de ce que l'appelant pouvait lire : la même réponse
            raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        return row

    async def restore(self, ctx: RequestContext, doctype: str, trash_id: Any) -> dict[str, Any]:
        """Remet un document de la corbeille à sa place, sous son NOM, à son PROPRIÉTAIRE, dans son état de workflow.

        C'est une CRÉATION ordinaire (`_create`) : la définition d'aujourd'hui, les liens (une cible supprimée depuis le refuse), les
        valeurs uniques (reprises depuis : refusé), les hooks du type. Il faut le droit `restore` sur ce document-là (celui de
        créer quand le type n'en déclare pas, jugé sur son propriétaire) et avoir pu le lire. Seule la plus récente suppression d'un nom se restaure (`trash_superseded`).
        """
        self._enter(ctx, "doc.trash.restore", doctype, trash_id if isinstance(trash_id, str) else None)
        compiled = self._trash_type(doctype)
        allowed = self._scope(ctx, compiled, "restore")
        self._require_hooks(compiled)
        async with self._query(ctx) as q:
            row = await self._trashed(ctx, q, compiled, trash_id)
            if await q.trash_newer(doctype, row["name"], row["deleted_at"]):
                raise DoctypeError(
                    "trash_superseded",
                    f"{doctype} {row['name']!r} : un document plus récent de ce nom a été supprimé après celui-ci ; restaurez ou purgez d'abord celui-là",
                    status=409,
                )
        facts = await self._facts(ctx, allowed, row["name"])
        self._check_written(allowed, row["owner"], row["data"], facts, row["name"])
        secrets_ = {f: v for f, v in row["data"].items() if f in compiled.definition.secret_fields or _sealed(v)}
        data = {k: v for k, v in row["data"].items() if k not in secrets_}
        return await self._create(ctx, compiled, allowed, data, name=row["name"], restoring={**row, "secrets": secrets_})

    async def purge_trashed(self, ctx: RequestContext, doctype: str, trash_id: Any) -> None:
        """Supprime DÉFINITIVEMENT un document de la corbeille (et les fichiers de ses champs) : le droit de le supprimer, comme avant."""
        self._enter(ctx, "doc.trash.purge", doctype, trash_id if isinstance(trash_id, str) else None)
        compiled = self._trash_type(doctype)
        delete_scope = replace(self._scope(ctx, compiled, "delete"), share=False)
        async with self._query(ctx) as q:
            row = await self._trashed(ctx, q, compiled, trash_id, lock=True)
            facts = await q.permission_facts(delete_scope, row["name"]) if delete_scope.restrict else None
            self._check_written(delete_scope, row["owner"], row["data"], facts, row["name"])
            if not await q.trash_remove(doctype, row["id"]):
                raise NotFound("trash_not_found", "Document introuvable dans la corbeille")
        await self._release_trash_files(ctx, compiled.definition.name, row["files"])

    async def purge_trash(self, tenant: str, before: datetime, doctype: str | None = None) -> int:
        """Vide la corbeille du tenant de ce qui y est depuis avant `before` (action opérateur `ops.trash.purge`). Rend le nombre purgé."""
        ctx = RequestContext.system(tenant, "trash purge")
        if doctype is not None:
            self._trash_type(doctype)
        async with self._query(ctx) as q:
            gone = await q.purge_trash_before(before, doctype=doctype)
        for item in gone:
            await self._release_trash_files(ctx, item["doctype"], item["files"])
        return len(gone)

    async def _release_trash_files(self, ctx: RequestContext, doctype: str, files: Sequence[str]) -> None:
        """Les fichiers des champs d'un document purgé. `FileService.release` relit le champ de chaque fichier et ne supprime que ce que
        plus aucun document ne cite. Au mieux : un fichier orphelin vaut mieux qu'une purge qui échoue après coup."""
        if not files or self.files is None:
            return
        try:
            await self.files.release(ctx, {fid: (doctype, "") for fid in files})
        except Exception as e:  # noqa: BLE001
            self._log.error("trash file release failed", doctype=doctype, error=repr(e))
