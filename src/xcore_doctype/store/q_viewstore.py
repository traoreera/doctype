"""Les vues enregistrées et les habillages (overrides)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping

from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql, sqlite


from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _ViewStore:

    # ── Vues sauvegardées (phase C) ───────────────────────────
    async def saved_views(self, doctype: str, owner: str) -> list[dict[str, Any]]:
        """Les vues sauvegardées d'UN propriétaire. Toujours borné au tenant ET au propriétaire (jamais ceux d'un autre)."""
        v = self._views
        stmt = (
            select(v)
            .where(self._svscope(v.c.doctype == doctype, v.c.owner == owner))
            .order_by(v.c.is_default.desc(), v.c.label.asc())
        )
        return [self._saved_view(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def get_saved_view(self, doctype: str, name: str, owner: str) -> dict[str, Any] | None:
        v = self._views
        stmt = select(v).where(self._svscope(v.c.doctype == doctype, v.c.name == name, v.c.owner == owner))
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return self._saved_view(row) if row is not None else None

    async def put_saved_view(
        self, doctype: str, name: str, *, owner: str, label: str, kind: str, config: Mapping[str, Any], is_default: bool
    ) -> dict[str, Any]:
        """Crée ou remplace une vue (même tenant, même propriétaire). Une vue par défaut désarme les autres du même propriétaire."""
        v = self._views
        if is_default:
            await self._session.execute(
                update(v)
                .where(self._svscope(v.c.doctype == doctype, v.c.owner == owner, v.c.name != name))
                .values(is_default=False)
            )
        now = datetime.now(UTC)
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = (
            insert_for(v)
            .values(
                tenant_id=self._tenant, doctype=doctype, name=name, owner=owner, label=label, kind=kind,
                config=dict(config), is_default=is_default, creation=now, modified=now,
            )
            .on_conflict_do_update(
                index_elements=[v.c.tenant_id, v.c.doctype, v.c.name],
                set_={"label": label, "kind": kind, "config": dict(config), "is_default": is_default, "modified": now},
            )
        )
        await self._session.execute(stmt)
        found = await self.get_saved_view(doctype, name, owner)
        assert found is not None
        return found

    async def delete_saved_view(self, doctype: str, name: str, owner: str) -> bool:
        v = self._views
        stmt = delete(v).where(self._svscope(v.c.doctype == doctype, v.c.name == name, v.c.owner == owner))
        return (await self._session.execute(stmt)).rowcount > 0


    # ── Habillages (overrides d'espace / de formulaire, phase C) ─────────
    async def get_override(self, kind: str, target: str) -> dict[str, Any] | None:
        """L'habillage d'un espace ou d'un type pour le tenant courant, s'il existe. Jamais celui d'un autre tenant."""
        o = self._overrides
        stmt = select(o).where(self._ovscope(o.c.kind == kind, o.c.target == target))
        row = (await self._session.execute(stmt)).mappings().one_or_none()
        return self._override(row) if row is not None else None

    async def overrides(self, kind: str, *, suffix: str | None = None) -> list[dict[str, Any]]:
        """Tous les habillages d'un genre (ex. tous les espaces) pour le tenant courant. `suffix` : seulement ceux dont la cible s'y termine
        (`@<empreinte>` : les habillages personnels d'UN utilisateur ; l'empreinte est hexadécimale, aucun caractère joker n'y figure)."""
        o = self._overrides
        conds = [o.c.kind == kind]
        if suffix is not None:
            conds.append(o.c.target.like(f"%{suffix}"))
        stmt = select(o).where(self._ovscope(*conds)).order_by(o.c.target.asc())
        return [self._override(r) for r in (await self._session.execute(stmt)).mappings().all()]

    async def put_override(self, kind: str, target: str, *, owner: str, config: Mapping[str, Any]) -> dict[str, Any]:
        o = self._overrides
        now = datetime.now(UTC)
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = (
            insert_for(o)
            .values(tenant_id=self._tenant, kind=kind, target=target, owner=owner, config=dict(config), creation=now, modified=now)
            .on_conflict_do_update(
                index_elements=[o.c.tenant_id, o.c.kind, o.c.target],
                set_={"owner": owner, "config": dict(config), "modified": now},
            )
        )
        await self._session.execute(stmt)
        found = await self.get_override(kind, target)
        assert found is not None
        return found

    async def delete_override(self, kind: str, target: str) -> bool:
        o = self._overrides
        stmt = delete(o).where(self._ovscope(o.c.kind == kind, o.c.target == target))
        return (await self._session.execute(stmt)).rowcount > 0

