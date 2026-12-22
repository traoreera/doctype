"""La table d'unicité (xdt_unique)."""

from __future__ import annotations

from typing import Mapping

from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError


from xcore_doctype.store.qbase import UniqueViolation
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _Unique:

    # ── Unicité (`unique: true`) ──────────────────────────────
    async def sync_unique(self, doctype: str, name: str, wanted: Mapping[str, str]) -> None:
        """Fait en sorte que les valeurs `unique` de ce document soient EXACTEMENT `wanted` (`{champ: valeur}`) : retire ce qui a changé, réserve le nouveau.

        La clé primaire de `xdt_unique` est la garantie : si une autre transaction tient la même valeur, l'insertion échoue (`UniqueViolation`), sans course possible
        entre « lire » et « écrire ». À appeler DANS la transaction du document : tout se défait avec lui.
        """
        t = self._uniques
        held = {(r["fieldname"], r["value"]) for r in (await self._session.execute(select(t.c.fieldname, t.c.value).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == name)))).mappings().all()}
        want = set(wanted.items())
        for field, value in sorted(held - want):
            await self._session.execute(delete(t).where(self._cscope(t, t.c.doctype == doctype, t.c.fieldname == field, t.c.value == value, t.c.docname == name)))
        for field, value in sorted(want - held):
            try:
                await self._session.execute(insert(t).values(tenant_id=self._tenant, doctype=doctype, fieldname=field, value=value, docname=name))
            except IntegrityError:
                raise UniqueViolation(field) from None

    async def drop_unique(self, doctype: str, name: str) -> None:
        """Le document disparaît (ou est annulé) : ses valeurs redeviennent libres."""
        t = self._uniques
        await self._session.execute(delete(t).where(self._cscope(t, t.c.doctype == doctype, t.c.docname == name)))

