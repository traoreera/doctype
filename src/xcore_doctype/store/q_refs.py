"""Les références : citations, connexions, renommage et repointage."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Callable, Mapping, Sequence

from sqlalchemy import String, and_, case, cast, delete, exists, func, insert, literal, or_, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError

from xcore_doctype.core.errors import AlreadyExists, DocumentLocked, NotFound
from xcore_doctype.security.permissions import Scope

from xcore_doctype.store.indexes import citing_type, literal_path
from xcore_doctype.store.qbase import CANCELLED, DRAFT, STATUS_WORDS, StoredDoc
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401

_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,17}")
_VERBATIM = re.compile(r"[ !#-.0-\[\]-~]+")  # de l'ASCII imprimable, sans « " », « \\ » ni « / »


class _Refs:

    async def references_to(
        self, target: str, name: str, referrers: Sequence[tuple[Any, ...]], *, docstatus: int | None = None
    ) -> list[tuple[Any, ...]]:
        """Les références parmi `referrers` dont au moins un document pointe vers `target`/`name`.

        Une référence est `(doctype, champ, table)` ou, pour un champ DynamicLink, `(doctype, champ, table, champ_type)` : le champ_type dit
        DANS quel DocType chercher, il doit valoir `target`. `table` est le champ Table dont les LIGNES portent le Link (`None` : le Link est dans le
        document lui-même). La réponse reprend les références telles qu'elles ont été données. `docstatus` : seuls les documents citants
        dans cet état comptent (une annulation n'est bloquée que par une pièce SOUMISE).
        VOLONTAIREMENT sans périmètre de permission : une référence que l'utilisateur ne peut pas lire empêche quand
        même la suppression, sinon il laisserait un lien orphelin. Le tenant, lui, reste imposé par `_scope`.
        """
        state = () if docstatus is None else (self._t.c.docstatus == docstatus,)
        used = {ref for ref, _ in [found async for found in self._citations_by_type(target, name, referrers, lambda _: self._scope(*state))]}
        return [ref for ref in referrers if ref in used]

    async def cited_rows(self, doctype: str, table: str, field: str, name: str, *, limit: int) -> list[list[Any]]:
        """Les LIGNES de `table` des documents de `doctype` dont au moins une ligne a `field == name`, les annulées exclues.

        C'est la matière du « reste à faire » du mapper (process/mapper.md §5) : ce qui a déjà été émis pour une source. La somme
        se fait en Python, avec `Decimal`, parce qu'elle doit rester EXACTE : PostgreSQL ne sait tester la contenance d'un
        tableau JSONB que par `@>` (une existence, pas une somme), et côté SQLite une somme de `Decimal` passerait par des
        doubles. Les documents qui citent UNE source étant peu nombreux, on les lit et on somme soi-même.

        VOLONTAIREMENT sans périmètre de permission, comme `references_to` : un document cible que l'appelant ne peut pas
        lire a tout de même consommé la quantité, et l'ignorer ferait préremplir — donc livrer — deux fois. Rien de ce qui
        est lu ici ne ressort : l'appelant n'obtient qu'une quantité, jamais la liste des documents. Le tenant, lui, reste
        imposé par `_scope`.

        `limit` borne la lecture : au-delà, l'appelant doit refuser de prétendre connaître le reste plutôt que d'en annoncer
        un faux (voir `MAX_MAPPING_SOURCES`). On en lit un de plus pour que le dépassement soit détectable.
        """
        stmt = (
            select(self._t.c.data[table].as_json())
            .where(self._scope(self._citing(doctype), *self._mentions(name), self._points_to(field, name, table), self._t.c.docstatus != CANCELLED))
            .order_by(self._t.c.name)  # déterministe : le plafond doit couper toujours au même endroit
            .limit(limit + 1)
        )
        return [rows if isinstance(rows, list) else [] for (rows,) in (await self._session.execute(stmt)).all()]

    async def connections(
        self, target: str, name: str, referrers: Sequence[tuple[Any, ...]], scopes: Mapping[str, Scope]
    ) -> list[tuple[Any, ...]]:
        """Pour chaque référence de `referrers` (même forme que `references_to`) : combien de documents LISIBLES par l'appelant citent `target`/`name`.

        Contrairement à `references_to` (qui protège l'intégrité et ne regarde donc aucun périmètre), c'est une réponse faite à un utilisateur :
        chaque DocType est compté dans SON périmètre de lecture (`scopes[doctype]`), un document hors de portée n'existe pas. Rend
        `(doctype, champ, table, compte)` pour les seules références dont le compte n'est pas nul.
        """
        await self._know_restrictions(*scopes.values())
        found = self._citations_by_type(target, name, referrers, lambda doctype: self._scope(scope=scopes[doctype]))
        return [(*ref[:3], count) async for ref, count in found]

    async def _citations_by_type(
        self, target: str, name: str, referrers: Sequence[tuple[Any, ...]], within: Callable[[str], Any]
    ) -> AsyncIterator[tuple[tuple[Any, ...], int]]:
        """Chaque référence qui cite `target`/`name`, et combien de documents le font par elle, parmi ceux que `within(doctype)` admet.

        UNE lecture par type citant, tous ses champs réunis, et seulement pour les types qui ont des documents : un compte d'un ERP est cité
        par des centaines de champs, dont presque tous sont ceux de types vides. Une requête par champ relisait autant de fois les mêmes pages."""
        by_type: dict[str, list[tuple[Any, ...]]] = {}
        for ref in referrers:
            by_type.setdefault(ref[0], []).append(ref)
        if not by_type:
            return
        for doctype in by_type.keys() & await self._types_in_use():
            refs = by_type[doctype]
            points = [self._points_to(field, name, table, rest[0] if rest else None, target) for _, field, table, *rest in refs]
            conds = [self._citing(doctype), *self._mentions(name), or_(*points)]
            if doctype == target:
                conds.append(self._t.c.name != name)  # un document qui se cite lui-même ne compte pas
            counts = select(*(func.sum(case((point, 1), else_=0)) for point in points)).select_from(self._t).where(within(doctype), *conds)
            for ref, count in zip(refs, (await self._session.execute(counts)).one(), strict=True):
                if count:
                    yield ref, int(count)

    async def _types_in_use(self) -> set[str]:
        """Les types dont l'organisation a au moins un document : un saut d'index par type, jamais un parcours des documents."""
        first = select(func.min(self._t.c.doctype).label("doctype")).where(self._scope()).cte("used", recursive=True)
        after = select(func.min(self._t.c.doctype)).where(self._scope(self._t.c.doctype > first.c.doctype)).correlate(first).scalar_subquery()
        used = first.union_all(select(after).where(first.c.doctype.is_not(None)))
        return set((await self._session.execute(select(used.c.doctype).where(used.c.doctype.is_not(None)))).scalars())

    def _citing(self, doctype: str) -> Any:
        return citing_type(self._t, doctype, self._session.get_bind().dialect.name)

    def _mentions(self, name: str) -> tuple[Any, ...]:
        """Sous SQLite, qui n'a pas d'index pour les lignes d'une table : le nom est-il quelque part dans le TEXTE du document ? Le chercher
        évite de décoder le JSON de tous les autres. Seulement pour un nom que le JSON écrit tel quel (ni guillemet, ni accent, ni barre)."""
        if self._session.get_bind().dialect.name != "sqlite" or not _VERBATIM.fullmatch(name):
            return ()
        return (func.instr(type_coerce(self._t.c.data, String), name) > 0,)

    def _points_to(self, fieldname: str, name: str, table: str | None, type_field: str | None = None, target: str | None = None) -> Any:
        """Le document (ou une ligne de sa table `table`) a `fieldname == name` ; pour un DynamicLink (`type_field`), son champ de type vaut aussi `target`. Opérateurs JSON propres à chaque base."""
        if self._session.get_bind().dialect.name == "postgresql":
            # Contenance JSONB du DOCUMENT : `data @> '{"items": [{"item": "X"}]}'`. Elle porte sur la colonne entière, et non sur
            # `data -> 'items'`, pour se lire dans l'index des liens (indexes.py). Les noms de champs viennent d'une définition validée.
            wanted: dict[str, Any] = {fieldname: name, **({type_field: target} if type_field else {})}
            data = cast(self._t.c.data, JSONB)
            if table is not None:
                return data.contains({table: [wanted]})
            # Un champ autrefois numérique, devenu un lien, garde le NOMBRE 5 pour la cible « 5 » : la liste le montre, il cite donc aussi.
            as_number = {**wanted, fieldname: int(name)} if _INTEGER.fullmatch(name) else None
            return data.contains(wanted) if as_number is None else or_(data.contains(wanted), data.contains(as_number))
        if table is None:
            # Le champ en littéral : un index déclaré qui commence par ce lien sert la recherche (SQLite n'a pas d'index de contenance).
            cond = self._t.c.data[literal_path(fieldname)].as_string() == name
            return cond if type_field is None else and_(cond, self._t.c.data[literal_path(type_field)].as_string() == target)
        rows = func.json_each(self._t.c.data, f"$.{table}").table_valued("value", joins_implicitly=True)
        match = [func.json_extract(rows.c.value, f"$.{fieldname}") == name]
        if type_field:
            match.append(func.json_extract(rows.c.value, f"$.{type_field}") == target)
        return exists(select(literal(1)).select_from(rows).where(and_(*match)))


    # ── Renommer ──────────────────────────────────────────────
    async def rename(self, doctype: str, old: str, new: str, *, scope: Scope) -> StoredDoc:
        """Change le NOM d'un brouillon : le document, son historique, ses commentaires, assignations, pièces jointes et valeurs uniques le suivent.

        Un nom déjà pris est un conflit (`AlreadyExists`). Les documents qui le CITENT se réécrivent à part (`referrers_of`, `relink`).
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(self._scope(self._t.c.doctype == doctype, self._t.c.name == old, self._t.c.docstatus == DRAFT, scope=scope))
            .values(name=new, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        try:
            result = await self._session.execute(stmt)
        except IntegrityError:
            raise AlreadyExists(f"{doctype} {new!r} existe déjà") from None
        if result.rowcount == 0:
            found = await self.get(doctype, old, scope=Scope.everything("read"))
            if found is None:
                raise NotFound("document_not_found", f"{doctype} {old!r} introuvable")
            raise DocumentLocked(f"{doctype} {old!r} est {STATUS_WORDS[found.docstatus]} : il ne se renomme plus") if found.docstatus != DRAFT else NotFound("document_not_found", f"{doctype} {old!r} introuvable")
        for table in (self._comments, self._assignments, self._attachments, self._uniques, self._tags, self._shares):
            await self._session.execute(update(table).where(self._cscope(table, table.c.doctype == doctype, table.c.docname == old)).values(docname=new))
        await self._move_history(doctype, old, new)
        return await self._reload(doctype, new)

    async def _move_history(self, doctype: str, old: str, new: str) -> None:
        """L'historique suit le document renommé : sa génération VIVANTE seulement (celles des homonymes supprimés restent à l'ancien nom,
        qui les montre comme avant). Si le nouveau nom a déjà servi, ses générations closes peuvent être plus récentes que les entrées du
        document : celles-ci sont recopiées APRÈS elles (ids croissants, dans leur ordre), pour rester « après la dernière suppression »
        du nom qu'elles rejoignent (`versions`)."""
        v = self._versions
        mine = self._vscope(v.c.doctype == doctype, v.c.docname == old, *await self._generation(doctype, old, closed=False))
        if not await self._deletions(doctype, new):  # le nouveau nom n'a jamais servi : un simple changement de nom
            await self._session.execute(update(v).where(mine).values(docname=new))
            return
        rows = (await self._session.execute(select(v).where(mine).order_by(v.c.id))).mappings().all()
        for row in rows:  # une à une, dans l'ordre : les ids suivent (la rétention borne leur nombre)
            await self._session.execute(insert(v).values({c.name: row[c.name] for c in v.columns if c.name != "id"} | {"docname": new}))
        await self._session.execute(delete(v).where(mine))

    async def referrers_of(self, target: str, name: str, referrers: Sequence[tuple[Any, ...]]) -> list[StoredDoc]:
        """Les documents du tenant qui citent `target`/`name` par l'une des références `referrers` (même forme que `references_to`), SANS périmètre de permission."""
        found: dict[tuple[str, str], StoredDoc] = {}
        in_use = await self._types_in_use() if referrers else set()
        for doctype, fieldname, table, *rest in referrers:
            if doctype not in in_use:
                continue
            conds = [self._citing(doctype), *self._mentions(name), self._points_to(fieldname, name, table, rest[0] if rest else None, target)]
            if doctype == target:
                conds.append(self._t.c.name != name)
            for row in (await self._session.execute(select(self._t).where(self._scope(*conds)))).mappings().all():
                doc = self._doc(row)
                found[(doc.doctype, doc.name)] = doc
        return list(found.values())

    async def relink(self, doctype: str, name: str, data: dict[str, Any]) -> StoredDoc:
        """Réécrit le contenu d'un document dont un Link vient d'être renommé, QUEL QUE SOIT son état (un document soumis cite lui aussi l'ancien nom). Réservé à `rename`."""
        stmt = update(self._t).where(self._scope(self._t.c.doctype == doctype, self._t.c.name == name)).values(data=data, modified=datetime.now(UTC), version=self._t.c.version + 1)
        if (await self._session.execute(stmt)).rowcount == 0:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return await self._reload(doctype, name)
