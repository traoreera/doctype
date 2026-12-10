"""Les fichiers : dépôt, citations, détachement."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Collection, Mapping, Sequence

from sqlalchemy import JSON, Integer, SmallInteger, String, and_, case, cast, column, delete, exists, false, func, insert, literal, literal_column, null, or_, select, true, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from xcore_doctype.features.aggregation import BUCKET_WIDTH, SYSTEM_CATEGORIES, SYSTEM_TIMES, Group, Metric
from xcore_doctype.core.builder import FILTER_OPS, SYSTEM_FILTERS, Filter, RowFilter
from xcore_doctype.core.decimals import MAX_DIGITS
from xcore_doctype.security.context import RequestContext
from xcore_doctype.store.tables import SystemTables
from xcore_doctype.core.errors import AlreadyExists, DocumentLocked, InvalidDocStatus, NotFound, ValidationFailed, VersionConflict
from xcore_doctype.features.files.files import ATTACHMENT_FIELD
from xcore_doctype.security.permissions import USER_PERMISSION, Facts, Scope
from xcore_doctype.core.schema import DECIMAL_TYPES, DocTypeDef
from xcore_doctype.features.tags import TAG_FILTER
from xcore_doctype.core.versions import KEPT_ACTIONS

from .qbase import *  # noqa: F401,F403
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _FileStore:

    # ── Fichiers (files.py) ───────────────────────────────────
    async def add_file(
        self, file_id: str, *, doctype: str, fieldname: str, filename: str, content_type: str, size: int, namespace: str, blob_id: str, stored_name: str
    ) -> None:
        await self._session.execute(
            insert(self._files).values(
                tenant_id=self._tenant, id=file_id, doctype=doctype, fieldname=fieldname, filename=filename, content_type=content_type,
                size=size, namespace=namespace, blob_id=blob_id, stored_name=stored_name, owner=self._owner, creation=datetime.now(UTC),
            )
        )

    async def get_files(self, ids: Collection[str]) -> dict[str, dict[str, Any]]:
        """Les lignes de ces fichiers DANS CE TENANT (un identifiant d'un autre tenant est simplement absent)."""
        if not ids:
            return {}
        f = self._files
        stmt = select(f).where(and_(f.c.tenant_id == self._tenant, f.c.id.in_(sorted(ids))))
        return {r["id"]: dict(r) for r in (await self._session.execute(stmt)).mappings().all()}

    async def file_cited(self, doctype: str, fieldname: str, file_id: str, *, scope: Scope) -> bool:
        """Un document que `scope` permet de lire cite-t-il ce fichier dans ce champ ? C'est ce qui donne le droit de le lire."""
        await self._know_restrictions(scope)
        stmt = select(literal(1)).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.data[fieldname].as_string() == file_id, scope=scope)
        ).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def remove_files(self, ids: Collection[str]) -> int:
        if not ids:
            return 0
        f = self._files
        result = await self._session.execute(delete(f).where(and_(f.c.tenant_id == self._tenant, f.c.id.in_(sorted(ids)))))
        return result.rowcount


    # ── L'écran « Fichiers » (file_library.py) ────────────────
    async def cited_files(
        self, citers: Sequence[FileCiters], *, doctype: str | None, search: str | None, order_by: str, descending: bool, limit: int, offset: int
    ) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
        """Les fichiers que des documents LISIBLES citent : une ligne par citation (un fichier cité par deux documents en donne deux).

        Le droit se juge sur le document citant, dans le SQL (jamais de filtrage après coup) : chaque `FileCiters` apporte le périmètre de lecture de
        l'appelant sur SON DocType, appliqué à la ligne de `xdt_document` qui cite le fichier, par un champ Image/Attach (`data[champ] = id`) ou par une pièce
        jointe (`xdt_attachment`). Un fichier qu'aucun document lisible ne cite n'existe pas ici, ni dans le total, ni dans les comptes par type.
        `doctype` restreint la page et le total ; les comptes par DocType (de quoi proposer le filtre) ne suivent que la recherche. Rend `(page, total, comptes)`.
        """
        counts: dict[str, int] = {}
        await self._know_restrictions(*(c.read for c in citers), *(c.write for c in citers))
        places = await self._file_places()
        parts = self._citations(citers, search, places)
        if parts:
            u = self._union(parts)
            rows = (await self._session.execute(select(u.c.doctype, func.count()).group_by(u.c.doctype))).all()
            counts = {r[0]: int(r[1]) for r in rows}
        total = counts.get(doctype, 0) if doctype is not None else sum(counts.values())
        if not total:
            return [], total, counts
        chosen = [c for c in citers if doctype is None or c.doctype == doctype]
        u = self._union(self._citations(chosen, search, places, data=True))
        sort = u.c[order_by].desc().nulls_last() if descending else u.c[order_by].asc().nulls_last()
        # Départage complet : sans lui la pagination peut dupliquer ou perdre des lignes (deux fichiers déposés dans la même seconde).
        stmt = select(u).order_by(sort, u.c.file_id.asc(), u.c.doctype.asc(), u.c.docname.asc(), u.c.fieldname.asc()).limit(limit).offset(offset)
        page = [self._citation(r) for r in (await self._session.execute(stmt)).mappings().all()]
        return page, total, counts

    async def attachment_doctypes(self, doctypes: Collection[str]) -> set[str]:
        """Parmi `doctypes`, ceux dont au moins un document de ce tenant a une pièce jointe (avant de demander ses documents à la source d'un DocType virtuel)."""
        if not doctypes:
            return set()
        t = self._attachments
        stmt = select(t.c.doctype).where(self._cscope(t, t.c.doctype.in_(sorted(doctypes)))).distinct()
        return {r[0] for r in (await self._session.execute(stmt)).all()}

    async def _file_places(self) -> set[tuple[str, str]]:
        """Où ce tenant a des fichiers : `(DocType, champ)` de ses fichiers de champ, `(DocType, "_attachment")` des types qui ont des pièces jointes.

        `_citations` ne bâtit une partie de l'union que pour ces places : sinon il y en aurait une par champ Image/Attach et une par type lisibles, qu'ils
        aient des fichiers ou non (pour qui lit 251 types à un champ Attach, plus de 500 termes : SQLite refuse l'instruction en entier)."""
        f, a = self._files, self._attachments
        fields = select(f.c.doctype, f.c.fieldname).where(and_(f.c.tenant_id == self._tenant, f.c.fieldname != ATTACHMENT_FIELD)).distinct()
        attached = select(a.c.doctype, literal(ATTACHMENT_FIELD, String).label("fieldname")).where(self._cscope(a)).distinct()
        return {(r[0], r[1]) for r in (await self._session.execute(fields.union(attached))).all()}

    @staticmethod
    def _union(parts: Sequence[Any]) -> Any:
        """L'UNION ALL des parties, en sous-requêtes d'au plus `UNION_CHUNK` termes : SQLite refuse une instruction composée de plus de 500 termes
        (SQLITE_LIMIT_COMPOUND_SELECT), même quand chacune a des fichiers (une organisation qui en a dans plus de 250 types)."""
        if len(parts) == 1:
            return parts[0].subquery()
        if len(parts) <= UNION_CHUNK:
            return parts[0].union_all(*parts[1:]).subquery()
        return _FileStore._union([select(_FileStore._union(parts[i : i + UNION_CHUNK])) for i in range(0, len(parts), UNION_CHUNK)])

    def _citations(self, citers: Sequence[FileCiters], search: str | None, places: Collection[tuple[str, str]], *, data: bool = False) -> list[Any]:
        """Une instruction par façon de citer un fichier : un champ fichier d'un DocType, ou ses pièces jointes, là seulement où le tenant a des fichiers
        (`places`). Toutes ont les mêmes colonnes (union). `data` : avec les données du document qui cite par un champ (`FileLibrary` y évalue les
        conditions du champ avant de proposer de le vider) ; jamais pour compter."""
        f, d, a = self._files, self._t, self._attachments
        found = [f.c.filename.ilike(f"%{self._like_escape(search)}%", escape="\\")] if search else []
        parts: list[Any] = []
        no_data = cast(null(), d.c.data.type)

        # `owner` / `creation` : qui a déposé le fichier d'un champ, quand ; pour une pièce jointe, qui l'a JOINTE et quand (c'est l'auteur qui peut la
        # retirer, `CollaborationService.detach`).
        def columns(doctype: Any, docname: Any, attachment: Any, version: Any, docstatus: Any, writable: Any, by: Any = f, doc_data: Any = no_data) -> list[Any]:
            return [
                f.c.id.label("file_id"), f.c.filename.label("filename"), f.c.content_type.label("content_type"), f.c.size.label("size"),
                by.c.owner.label("owner"), by.c.creation.label("creation"), doctype.label("doctype"), docname.label("docname"),
                f.c.fieldname.label("fieldname"), attachment.label("attachment_id"), version.label("version"), docstatus.label("docstatus"),
                case((writable, 1), else_=0).label("writable"), *((doc_data.label("data"),) if data else ()),
            ]

        for c in citers:
            if not c.read.granted and c.names is None:
                continue
            attached = c.attachments and (c.doctype, ATTACHMENT_FIELD) in places
            if c.names is None:
                write = self._permission_clause(c.write)
                for field in (x for x in c.fields if (c.doctype, x) in places):
                    # Le document cite le fichier par la valeur de son champ ; le fichier a été déposé POUR ce champ de ce type (`_check_files`).
                    joined = f.join(d, and_(d.c.tenant_id == f.c.tenant_id, d.c.doctype == f.c.doctype, d.c.data[field].as_string() == f.c.id))
                    parts.append(
                        select(*columns(d.c.doctype, d.c.name, cast(null(), String(32)), d.c.version, d.c.docstatus, write, doc_data=d.c.data))
                        .select_from(joined)
                        .where(and_(f.c.tenant_id == self._tenant, f.c.doctype == c.doctype, f.c.fieldname == field, self._scope(d.c.doctype == c.doctype, scope=c.read), *found))
                    )
                if attached:
                    joined = a.join(f, and_(f.c.tenant_id == a.c.tenant_id, f.c.id == a.c.file_id)).join(
                        d, and_(d.c.tenant_id == a.c.tenant_id, d.c.doctype == a.c.doctype, d.c.name == a.c.docname)
                    )
                    parts.append(
                        select(*columns(a.c.doctype, a.c.docname, a.c.id, d.c.version, d.c.docstatus, write, by=a))
                        .select_from(joined)
                        .where(and_(self._cscope(a, a.c.doctype == c.doctype), f.c.tenant_id == self._tenant, f.c.fieldname == ATTACHMENT_FIELD, self._scope(d.c.doctype == c.doctype, scope=c.read), *found))
                    )
            elif attached and c.names:
                # DocType virtuel : ses documents ne sont pas ici, sa source a dit lesquels l'appelant lit (et écrit).
                joined = a.join(f, and_(f.c.tenant_id == a.c.tenant_id, f.c.id == a.c.file_id))
                writable = a.c.docname.in_(sorted(c.writable)) if c.writable else false()
                parts.append(
                    select(*columns(a.c.doctype, a.c.docname, a.c.id, cast(null(), Integer), literal(DRAFT, SmallInteger), writable, by=a))
                    .select_from(joined)
                    .where(and_(self._cscope(a, a.c.doctype == c.doctype, a.c.docname.in_(sorted(c.names))), f.c.tenant_id == self._tenant, f.c.fieldname == ATTACHMENT_FIELD, *found))
                )
        return parts

    @staticmethod
    def _citation(row: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(row)
        out["writable"] = bool(out["writable"])
        out["size"] = int(out["size"])
        out["docstatus"] = int(out["docstatus"])
        if isinstance(out.get("creation"), datetime):
            out["creation"] = _utc(out["creation"]).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return out

    # ── Collaboration : commentaires, assignations, pièces jointes (collaboration.py) ─────────────────────
    # Aucune de ces méthodes ne juge un DROIT : elles imposent le tenant (`_cscope`) et rien d'autre. Savoir si l'appelant peut lire le document

    # ── Collaboration : commentaires, assignations, pièces jointes (collaboration.py) ─────────────────────
    # Aucune de ces méthodes ne juge un DROIT : elles imposent le tenant (`_cscope`) et rien d'autre. Savoir si l'appelant peut lire le document
    # auquel une ligne se rattache est l'affaire du service, qui lit d'abord le document avec son périmètre.
    def _cscope(self, table: Any, *conds: Any) -> Any:
        return and_(table.c.tenant_id == self._tenant, *conds)
