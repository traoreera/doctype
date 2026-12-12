"""Les écritures : insert, update, transitions d'état, delete."""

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


class _Writes:

    # ── Écriture ──────────────────────────────────────────────
    async def insert(
        self, doctype: str, name: str, data: dict[str, Any], *, amended_from: str | None = None, workflow_state: str | None = None,
        owner: str | None = None,
    ) -> StoredDoc:
        """`owner` : un propriétaire IMPOSÉ — seulement la restauration d'un document de la corbeille, qui le rend à qui il était."""
        values = self._new_row(doctype, name, data, amended_from, workflow_state)
        if owner is not None:
            values["owner"] = owner
        try:
            await self._session.execute(insert(self._t).values(**values))
        except IntegrityError as e:
            raise AlreadyExists(f"{doctype} {name!r} existe déjà") from e
        self.touched.add(doctype)
        self._restrictions_changed(doctype)
        return self._doc(values)

    async def insert_if_absent(self, doctype: str, name: str, data: dict[str, Any]) -> bool:
        """Crée le document s'il n'existe pas (`ON CONFLICT DO NOTHING`), et dit si c'est ce appel qui l'a créé.

        Une seule instruction, donc sûre sous concurrence : deux transactions qui créent le même document ensemble (le solde d'un
        article jamais reçu) ne se heurtent pas à une erreur d'unicité, la seconde attend le commit de la première (verrou de
        l'index unique) puis ne fait rien. Une ligne existante n'est jamais modifiée.
        """
        insert_for = postgresql.insert if self._session.get_bind().dialect.name == "postgresql" else sqlite.insert
        stmt = insert_for(self._t).values(**self._new_row(doctype, name, data, None)).on_conflict_do_nothing(
            index_elements=[self._t.c.tenant_id, self._t.c.doctype, self._t.c.name]
        )
        created = (await self._session.execute(stmt)).rowcount > 0
        if created:
            self.touched.add(doctype)
            self._restrictions_changed(doctype)
        return created

    def _new_row(self, doctype: str, name: str, data: dict[str, Any], amended_from: str | None, workflow_state: str | None = None) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "tenant_id": self._tenant,
            "doctype": doctype,
            "name": name,
            "data": data,
            "owner": self._owner,
            "creation": now,
            "modified": now,
            "version": 1,
            "docstatus": DRAFT,
            "amended_from": amended_from,
            "workflow_state": workflow_state,
        }

    async def update(
        self, doctype: str, name: str, data: dict[str, Any], expected_version: int, *, scope: Scope, docstatus: int = DRAFT
    ) -> StoredDoc:
        """Remplace `data` si `version` et `scope` correspondent (D15). `UPDATE` conditionnel, pas de contrôle en Python.

        `scope` est le périmètre d'ÉCRITURE sur la ligne actuelle ; la valeur écrite est vérifiée par l'appelant.
        `docstatus` : l'état dans lequel le document doit être (un brouillon par défaut ; `SUBMITTED` pour les champs `allow_on_submit` d'un document soumis).
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.docstatus == docstatus,  # un document soumis ou annulé est figé : aucune course ne l'écrit
                    scope=scope,
                )
            )
            .values(data=data, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._explain_miss(doctype, name, expected_version, locked=True, expected_status=docstatus)
        self.touched.add(doctype)
        self._restrictions_changed(doctype)
        return await self._reload(doctype, name)

    async def workflow_transition(
        self,
        doctype: str,
        name: str,
        *,
        source_state: str | None,
        target_state: str,
        target_status: int,
        expected_version: int,
        scope: Scope,
    ) -> StoredDoc:
        """Fait passer le document d'un état de workflow à l'autre, `data` inchangé (process/programme.md §3.2).

        Même principe que `transition` pour la soumission : UN `UPDATE` conditionnel sur l'ÉTAT et la version. C'est lui qui rend
        la transition unique — deux personnes qui approuvent en même temps, une seule passe, l'autre voit le document déjà
        approuvé — et sur SQLite c'est cette écriture qui prend le verrou de la base avant que les hooks ne lisent quoi que ce
        soit. `target_status` suit l'état : un seul automate, les deux bougent ensemble.
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.workflow_state.is_(None) if source_state is None else self._t.c.workflow_state == source_state,
                    scope=scope,
                )
            )
            .values(workflow_state=target_state, docstatus=target_status, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        if (await self._session.execute(stmt)).rowcount == 0:
            found = await self.get(doctype, name, scope=scope)
            if found is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            if found.version != expected_version:
                raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {expected_version})")
            raise InvalidDocStatus(f"{doctype} {name!r} est dans l'état {found.workflow_state!r}")
        doc = await self.get(doctype, name, scope=scope)
        assert doc is not None
        return doc

    async def transition(
        self, doctype: str, name: str, *, source: int, target: int, expected_version: int, scope: Scope
    ) -> StoredDoc:
        """Fait passer le document de l'état `source` à `target` (soumission, annulation), `data` inchangé.

        Un seul `UPDATE` conditionnel sur l'état ET la version : deux soumissions simultanées du même brouillon n'en
        passent qu'une, l'autre trouve le document déjà soumis. C'est aussi ce qui rend la soumission idempotente. Appelé EN
        PREMIER dans la transaction : sur SQLite cette écriture prend le verrou de la base pour tout le reste.
        """
        await self._know_restrictions(scope)
        stmt = (
            update(self._t)
            .where(
                self._scope(
                    self._t.c.doctype == doctype,
                    self._t.c.name == name,
                    self._t.c.version == expected_version,
                    self._t.c.docstatus == source,
                    scope=scope,
                )
            )
            .values(docstatus=target, modified=datetime.now(UTC), version=self._t.c.version + 1)
        )
        if (await self._session.execute(stmt)).rowcount == 0:
            await self._explain_miss(doctype, name, expected_version, expected_status=source)
        return await self._reload(doctype, name)

    async def _reload(self, doctype: str, name: str) -> StoredDoc:
        doc = await self.get(doctype, name, scope=Scope.everything("read"))
        assert doc is not None  # la ligne vient d'être écrite dans cette transaction
        return doc

    async def _explain_miss(
        self, doctype: str, name: str, expected_version: int, *, locked: bool = False, expected_status: int = DRAFT
    ) -> None:
        """Un UPDATE conditionnel n'a rien touché : absent, figé / dans un autre état, ou version périmée (même tenant)."""
        found = await self.get(doctype, name, scope=Scope.everything("read"))
        if found is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        if found.docstatus != expected_status:
            if locked:
                raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[found.docstatus]} : il n'est plus modifiable")
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[found.docstatus]}")
        raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {expected_version})")

    async def delete(self, doctype: str, name: str, *, scope: Scope) -> bool:
        await self._know_restrictions(scope)
        stmt = delete(self._t).where(
            # Seul un brouillon se supprime : soumis ou annulé, un document reste (et sa trace avec lui).
            self._scope(self._t.c.doctype == doctype, self._t.c.name == name, self._t.c.docstatus == DRAFT, scope=scope)
        )
        deleted = (await self._session.execute(stmt)).rowcount > 0
        if deleted:
            self._restrictions_changed(doctype)
        return deleted


    async def lock_for_delete(self, doctype: str, name: str) -> None:
        """Prend le verrou exclusif de la ligne avant de chercher ses références (`FOR UPDATE`, sans effet sur SQLite)."""
        stmt = select(self._t.c.name).where(
            self._scope(self._t.c.doctype == doctype, self._t.c.name == name, scope=Scope.everything("delete"))
        )
        await self._session.execute(stmt.with_for_update())
