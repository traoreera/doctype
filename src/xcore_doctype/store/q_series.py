"""Les séries de nommage."""

from __future__ import annotations


from sqlalchemy.dialects import postgresql, sqlite


from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _Series:

    async def next_number(self, doctype: str, series_key: str) -> int:
        """Prochain numéro d'une série, atomiquement : 1 à la première demande, puis +1 (D7).

        Une seule instruction `INSERT … ON CONFLICT DO UPDATE … RETURNING` : la création du compteur et son incrément ne
        peuvent pas se croiser entre deux appels concurrents (pas de « lire puis écrire »). Elle s'exécute dans la
        transaction de l'appelant : un document refusé ou une erreur après coup annule aussi son numéro (pas de trou), et
        les créations simultanées d'une même série s'enchaînent sur le verrou de la ligne du compteur jusqu'au commit.
        """
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        n = self._naming
        stmt = (
            insert_for(n)
            .values(tenant_id=self._tenant, doctype=doctype, series_key=series_key, last_number=1)
            .on_conflict_do_update(
                index_elements=[n.c.tenant_id, n.c.doctype, n.c.series_key],
                set_={"last_number": n.c.last_number + 1},
            )
            .returning(n.c.last_number)
        )
        return (await self._session.execute(stmt)).scalar_one()

