"""L'historique des versions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping

from sqlalchemy import delete, func, insert, select


from xcore_doctype.core.versions import KEPT_ACTIONS
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _Versions:

    async def add_version(
        self, doctype: str, docname: str, *, version: int, action: str, user: str, doc_owner: str, changes: Mapping[str, Any]
    ) -> None:
        """Ajoute une entrée d'historique. Dans la transaction du document : tout ou rien (voir `versions.py`)."""
        await self._session.execute(
            insert(self._versions).values(
                tenant_id=self._tenant, doctype=doctype, docname=docname, version=version, action=action, changed_by=user,
                doc_owner=doc_owner, creation=datetime.now(UTC), changes=dict(changes),
            )
        )

    async def versions(
        self, doctype: str, docname: str, *, limit: int, offset: int, deleted: bool = False
    ) -> tuple[list[dict[str, Any]], int]:
        """Les entrées d'UNE génération du nom, la plus récente d'abord, et leur nombre total. Les droits se jugent AVANT, sur le document.

        Un nom se réutilise (un document supprimé, puis un autre du même nom) : chaque suppression clôt une génération, et un document ne
        montre jamais l'historique d'un homonyme disparu. `deleted=False` : le document qui existe, soit les entrées postérieures à la
        dernière suppression de ce nom. `deleted=True` : le document supprimé, soit la dernière génération close (jusqu'à sa suppression).
        """
        v = self._versions
        where = self._vscope(v.c.doctype == doctype, v.c.docname == docname, *await self._generation(doctype, docname, closed=deleted))
        page = select(v).where(where).order_by(v.c.id.desc()).limit(limit).offset(offset)
        total = (await self._session.execute(select(func.count()).select_from(v).where(where))).scalar_one()
        rows = (await self._session.execute(page)).mappings().all()
        return [self._version(r) for r in rows], total

    def _deletion_ids(self, doctype: str, docname: str) -> Any:
        """La requête des entrées de suppression du nom, la plus récente d'abord : ce qui borne ses générations.

        Une suppression que la corbeille a DÉFAITE (l'entrée suivante du nom est un `restore`) ne borne rien : le document restauré
        retrouve son historique d'avant. La restauration n'est permise que pour la plus récente suppression d'un nom
        (`trash_superseded`), ce qui rend « l'entrée suivante » exacte."""
        v = self._versions
        after = self._versions.alias("after_delete")
        following = (
            select(after.c.action)
            .where(after.c.tenant_id == v.c.tenant_id, after.c.doctype == v.c.doctype, after.c.docname == v.c.docname, after.c.id > v.c.id)
            .order_by(after.c.id)
            .limit(1)
            .scalar_subquery()
        )
        return (
            select(v.c.id)
            .where(self._vscope(v.c.doctype == doctype, v.c.docname == docname, v.c.action == "delete", func.coalesce(following, "") != "restore"))
            .order_by(v.c.id.desc())
        )

    async def _deletions(self, doctype: str, docname: str) -> list[int]:
        """Les ids des deux dernières entrées de suppression du nom qui bornent ses générations, la plus récente d'abord."""
        return list((await self._session.execute(self._deletion_ids(doctype, docname).limit(2))).scalars())

    async def _generation(self, doctype: str, docname: str, *, closed: bool) -> list[Any]:
        """Les bornes (conditions sur `id`) d'une génération du nom : la vivante (après la dernière suppression), ou `closed` la dernière
        close (après l'avant-dernière suppression, jusqu'à la dernière comprise). Les ids croissent avec le temps : ils ordonnent les générations."""
        v = self._versions
        ends = await self._deletions(doctype, docname)
        if not closed:
            return [v.c.id > ends[0]] if ends else []
        return ([v.c.id <= ends[0]] if ends else []) + ([v.c.id > ends[1]] if len(ends) > 1 else [])

    def _purged_generation(self, doctype: str, docname: str, *, ended: bool) -> Any:
        """Où commence la génération que la purge compte, lu DANS l'instruction qui purge (sous-requête scalaire), plus avant elle.

        La purge suit TOUTE écriture suivie : c'est une instruction de moins par modification, soumission, annulation, suppression
        et restauration. Même requête que `_deletions` (`_deletion_ids`), donc mêmes bornes que `_generation`. La génération
        vivante commence après la DERNIÈRE suppression du nom. `ended` : l'écriture était cette suppression — son entrée, la plus
        récente du nom, clôt la génération, qui commence donc après la suppression d'AVANT (et n'a pas besoin de borne haute).
        Aucune suppression = depuis le début (les ids commencent à 1). La purge ne retire jamais une entrée qui borne : celle qui
        clôt la génération en est la plus récente (gardée, `keep` ≥ 1) et les précédentes sont hors d'elle."""
        ends = self._deletion_ids(doctype, docname).limit(1)
        return self._versions.c.id > func.coalesce((ends.offset(1) if ended else ends).scalar_subquery(), 0)

    async def last_deletion(self, doctype: str, docname: str) -> dict[str, Any] | None:
        """L'entrée de suppression d'un document, si elle existe : de quoi juger si on pouvait le lire avant qu'il disparaisse."""
        v = self._versions
        stmt = select(v).where(self._vscope(v.c.doctype == doctype, v.c.docname == docname, v.c.action == "delete")).order_by(v.c.id.desc()).limit(1)
        row = (await self._session.execute(stmt)).mappings().first()
        return self._version(row) if row is not None else None

    async def purge_versions(self, doctype: str, docname: str, *, keep: int, ended: bool = False) -> int:
        """Rétention d'historique : ne garde que les `keep` entrées les plus récentes de CE document, purge le reste (D24).

        Les entrées de soumission et d'annulation (`versions.KEPT_ACTIONS`) survivent à la purge, même plus vieilles : un document
        garde donc au plus `keep` + 2 entrées. À appeler DANS la transaction du document, juste après `add_version` : la
        conservation est un effet immédiat de l'écriture, pas d'un entretien de nuit. Renvoie le nombre d'entrées supprimées.
        Seule la génération du document se compte et se purge (voir `versions`) : celle d'un homonyme supprimé n'est purgée que par
        l'âge (`purge_versions_before`). `ended` : l'écriture était la suppression du document, sa génération est celle qu'elle clôt.
        """
        v = self._versions
        base = self._vscope(v.c.doctype == doctype, v.c.docname == docname, self._purged_generation(doctype, docname, ended=ended))
        kept = select(v.c.id).where(base).order_by(v.c.id.desc()).limit(keep)
        return (await self._session.execute(delete(v).where(base, v.c.action.not_in(KEPT_ACTIONS), v.c.id.not_in(kept)))).rowcount

    async def purge_versions_before(self, before: datetime, *, doctype: str | None = None) -> int:
        """Les entrées d'historique du tenant PLUS VIEILLES que `before` (d'un seul DocType si on le nomme).

        Action opérateur (`ops.history.purge`) : la rétention par document (`purge_versions`) ne voit que le document qu'on écrit,
        jamais celui qu'on n'écrit plus ni celui qu'on a supprimé. Renvoie le nombre d'entrées supprimées.
        """
        v = self._versions
        # SQLite range les dates SANS fuseau (l'heure UTC de l'entrée) et lie une date en ignorant le sien : une date en +05:00 comparée
        # telle quelle purgerait des entrées plus récentes qu'elle. On compare donc l'instant ramené en UTC (une date naïve en est déjà).
        conds: list[Any] = [v.c.creation < _utc(before).astimezone(UTC)]
        if doctype is not None:
            conds.append(v.c.doctype == doctype)
        return (await self._session.execute(delete(v).where(self._vscope(*conds)))).rowcount

