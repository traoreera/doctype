"""Les droits fins : faits de permission, partage de documents."""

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


class _AclStore:

    # ── Permissions utilisateur et partages (permissions.py) ──
    async def permission_facts(self, scope: Scope, name: str | None) -> Facts:
        """Ce que l'interprète Python de `scope` doit savoir pour juger UNE valeur : les restrictions de l'utilisateur qui valent pour ce type,
        et si le document `name` lui est partagé au niveau de l'action. Deux lectures sous le tenant ; rien si le périmètre n'en a pas besoin."""
        if scope.user is None or not (scope.restrict or scope.share):
            return Facts()
        restrictions: dict[str, set[str]] = {}
        if scope.restrict:
            up = self._t
            applies = up.c.data["applies_to"].as_string()
            targets = sorted({t for t, _ in scope.restrict})
            stmt = select(up.c.data["allow"].as_string().label("allow"), up.c.data["for_value"].as_string().label("value")).where(
                self._scope(
                    up.c.doctype == USER_PERMISSION,
                    up.c.data["user"].as_string() == scope.user,
                    up.c.data["allow"].as_string().in_(targets),
                    or_(applies.is_(None), applies == "", applies == scope.doctype),
                )
            )
            for row in (await self._session.execute(stmt)).mappings():
                if row["allow"] is not None and row["value"] is not None:
                    restrictions.setdefault(row["allow"], set()).add(row["value"])
        shared = False
        if scope.share and name is not None and scope.doctype is not None:
            sh = self._shares
            conds = [sh.c.doctype == scope.doctype, sh.c.docname == name, sh.c.member == scope.user]
            if scope.action == "write":
                conds.append(sh.c.write == true())
            shared = (await self._session.execute(select(sh.c.member).where(self._cscope(sh, *conds)).limit(1))).first() is not None
        return Facts({k: frozenset(v) for k, v in restrictions.items()}, shared)

    async def restricted(self, scope: Scope) -> bool:
        """Une permission utilisateur vise-t-elle ce type pour `scope.user` (le type lui-même ou une cible de ses Liens) ? Alors son périmètre
        n'est pas « tout » même si un rôle le donne sans condition : `level == "all"` ne suffit plus à le dire (`/meta`, règles d'organisation)."""
        if scope.user is None or not scope.restrict:
            return False
        up = self._t
        applies = up.c.data["applies_to"].as_string()
        stmt = select(up.c.name).where(
            self._scope(
                up.c.doctype == USER_PERMISSION,
                up.c.data["user"].as_string() == scope.user,
                up.c.data["allow"].as_string().in_(sorted({t for t, _ in scope.restrict})),
                or_(applies.is_(None), applies == "", applies == scope.doctype),
            )
        ).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def share_level(self, doctype: str, member: str) -> str | None:
        """Le plus haut niveau de partage de ce type avec ce membre : « write », « read », ou `None` (aucun document partagé)."""
        sh = self._shares
        stmt = select(func.max(case((sh.c.write == true(), 1), else_=0))).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.member == member))
        found = (await self._session.execute(stmt)).scalar_one_or_none()
        return None if found is None else "write" if found else "read"

    async def shares(self, doctype: str, docname: str) -> list[dict[str, Any]]:
        """Les partages d'un document (le service a jugé que l'appelant peut l'ÉCRIRE)."""
        sh = self._shares
        stmt = select(sh).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.docname == docname)).order_by(sh.c.creation.asc(), sh.c.member.asc())
        return [self._collab_row(r) for r in (await self._session.execute(stmt)).mappings()]

    async def put_share(self, doctype: str, docname: str, member: str, *, write: bool) -> None:
        """Partage (ou change le niveau d'un partage existant) en une instruction : sûr sous concurrence."""
        sh = self._shares
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        row = {"tenant_id": self._tenant, "doctype": doctype, "docname": docname, "member": member, "write": write,
               "owner": self._owner, "creation": datetime.now(UTC)}
        stmt = insert_for(sh).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=[sh.c.tenant_id, sh.c.doctype, sh.c.docname, sh.c.member], set_={"write": stmt.excluded.write})
        await self._session.execute(stmt)

    async def remove_share(self, doctype: str, docname: str, member: str) -> bool:
        sh = self._shares
        stmt = delete(sh).where(self._cscope(sh, sh.c.doctype == doctype, sh.c.docname == docname, sh.c.member == member))
        return (await self._session.execute(stmt)).rowcount > 0

    async def shared_with(self, member: str, *, limit: int) -> list[dict[str, Any]]:
        """« Partagés avec moi » : les documents qu'on a partagés avec ce membre, les plus récents d'abord (seulement ceux qui existent)."""
        sh, d = self._shares, self._t
        stmt = (
            select(sh.c.doctype, sh.c.docname, sh.c.write, sh.c.owner, sh.c.creation, d.c.data)
            .select_from(sh.join(d, and_(d.c.tenant_id == sh.c.tenant_id, d.c.doctype == sh.c.doctype, d.c.name == sh.c.docname)))
            .where(self._cscope(sh, sh.c.member == member))
            .order_by(sh.c.creation.desc(), sh.c.doctype.asc(), sh.c.docname.asc())
            .limit(limit)
        )
        out = []
        for r in (await self._session.execute(stmt)).mappings():
            out.append({"doctype": r["doctype"], "name": r["docname"], "write": bool(r["write"]), "owner": r["owner"],
                        "creation": r["creation"].isoformat() if isinstance(r["creation"], datetime) else r["creation"], "data": r["data"]})
        return out

    # ── Étiquettes (`tags.py` ; qui les voit et qui les pose : `collaboration.py`) ──
    # Comme la collaboration, ces méthodes n'imposent que le tenant : le service a lu le document avec le périmètre de l'appelant avant.
