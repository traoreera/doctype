"""Dump et restauration BRUTS des lignes d'une organisation (features/backups, process/sauvegarde.md §1-§3).

La sauvegarde n'est pas une lecture métier : elle prend les lignes telles qu'elles sont, colonne par colonne, et les remet
telles quelles. Ce mixin garde ce va-et-vient dans la couche requêtes — `archive.py` ne voit jamais un objet `Table`, il
nomme une table logique (`documents`, `versions`, …). Le tenant est toujours imposé par le contexte : on ne sauvegarde
que l'organisation de l'appelant, et une restauration réécrit `tenant_id` avec le sien, jamais celui de l'archive.

`documents` est rendu à part, groupé par DocType par l'appelant ; les autres tables système sont rendues entières.
`xdt_version.id` est auto-incrémenté : il n'est pas restauré (les lignes sont lues dans l'ordre des `id`, la base en
redonne d'équivalents dans le même ordre) — les identifiants des autres tables sont des clés désignées par d'autres
lignes (pièce jointe → fichier), ils sont donc conservés.

Les seules conversions JSON portent sur les COLONNES DateTime (repérées par leur type, jamais par la forme d'une valeur) :
sans cela une colonne texte qui ressemble à une date — `due_date`, `AAAA-MM-JJ` — serait relue en `datetime` et refusée
par la base. Les colonnes JSON traversent intactes.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import DateTime, case, func, insert, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import DBAPIError

from xcore_doctype.store.indexes import drop_declared


# Tables système sauvegardées, par nom logique. `documents` est traitée à part (une ligne par document, groupée par type).
BACKUP_TABLES = (
    "naming",
    "versions",
    "saved_views",
    "overrides",
    "files",
    "comments",
    "assignments",
    "attachments",
    "uniques",
    "tags",
    "shares",
    "trash",
    "jobs",
    "presence",
    "schedules",
    "api_keys",
)

# Une organisation où l'on restaure n'est jamais tout à fait nue : son administrateur a choisi sa langue, une tâche de nuit a pris sa période.
# Pour ces réglages, l'archive l'emporte ; un compteur garde le plus grand des deux ; ailleurs, la ligne déjà là reste.
_ARCHIVE_WINS = {"overrides", "saved_views"}

# La seule clé que la base se réattribue : un identifiant d'historique n'est cité nulle part.
_AUTOINCREMENT = {"versions": "id"}

# Ordre stable du dump (sinon deux sauvegardes du même état diffèrent, et une restauration ne rejoue pas dans l'ordre).
_ORDER = {
    "documents": ("doctype", "name"),
    "naming": ("doctype", "series_key"),
    "versions": ("id",),
    "saved_views": ("doctype", "name"),
    "overrides": ("kind", "target"),
    "files": ("id",),
    "comments": ("doctype", "docname", "creation"),
    "assignments": ("doctype", "docname", "creation"),
    "attachments": ("doctype", "docname", "id"),
    "uniques": ("doctype", "fieldname", "value"),
    "tags": ("doctype", "docname", "folded"),
    "shares": ("doctype", "docname", "member"),
    "trash": ("doctype", "deleted_at", "id"),
    "jobs": ("name", "creation"),
    "presence": ("doctype",),
    "schedules": ("name",),
    "api_keys": ("id",),
}


def _datetime_columns(table: Any) -> set[str]:
    """Les colonnes DATETIME de la table (le SEUL type que le JSON déforme)."""
    return {column.name for column in table.columns if isinstance(column.type, DateTime)}


class _BackupStore:
    # ── Tables logiques ───────────────────────────────────────
    def _tables_by_name(self) -> dict[str, Any]:
        return {
            "documents": self._t,
            "naming": self._naming,
            "versions": self._versions,
            "saved_views": self._views,
            "overrides": self._overrides,
            "files": self._files,
            "comments": self._comments,
            "assignments": self._assignments,
            "attachments": self._attachments,
            "uniques": self._uniques,
            "tags": self._tags,
            "shares": self._shares,
            "trash": self._trash,
            "jobs": self._tables.jobs,
            "presence": self._tables.presence,
            "schedules": self._tables.schedules,
            "api_keys": self._tables.api_keys,
        }

    # ── Dump ─────────────────────────────────────────────────
    async def dump_table(self, name: str) -> list[dict[str, Any]]:
        """Toutes les lignes du tenant de cette table logique, sérialisables en JSON (dates en ISO 8601)."""
        tables = self._tables_by_name()
        if name not in tables:
            raise KeyError(name)
        table = tables[name]
        order = [table.c[column] for column in _ORDER.get(name, ())]
        stmt = select(table).where(table.c.tenant_id == self._tenant)
        if order:
            stmt = stmt.order_by(*order)
        dates = _datetime_columns(table)
        rows: list[dict[str, Any]] = []
        for mapping in (await self._session.execute(stmt)).mappings().all():
            row = dict(mapping)
            for column in dates:
                value = row.get(column)
                if isinstance(value, datetime):
                    row[column] = value.isoformat()
            rows.append(row)
        return rows

    async def dump_documents_by_doctype(self) -> dict[str, list[dict[str, Any]]]:
        """Les documents du tenant, groupés par DocType (le nom de fichier `documents/<DocType>.jsonl`)."""
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in await self.dump_table("documents"):
            grouped.setdefault(row["doctype"], []).append(row)
        return grouped

    # ── Restauration ─────────────────────────────────────────
    async def restore_table(self, name: str, rows: list[dict[str, Any]]) -> int:
        """Insère les lignes sous le tenant de l'appelant. Rend le nombre de lignes écrites (0 pour une liste vide)."""
        tables = self._tables_by_name()
        if name not in tables:
            raise KeyError(name)
        if not rows:
            return 0
        table = tables[name]
        drop = _AUTOINCREMENT.get(name)
        dates = _datetime_columns(table)
        prepared = []
        for raw in rows:
            row = dict(raw)
            row["tenant_id"] = self._tenant
            if drop is not None:
                row.pop(drop, None)
            for column in dates:
                value = row.get(column)
                if isinstance(value, str):
                    row[column] = datetime.fromisoformat(value)
            prepared.append(row)
        undoable = name == "documents" and self._session.get_bind().dialect.name == "postgresql"
        try:
            async with self._session.begin_nested() if undoable else nullcontext():
                await self._session.execute(self._merging_insert(name, table), prepared)
        except DBAPIError as error:
            # Une archive garde des valeurs d'AVANT la définition actuelle, sans les rejuger : trop longues pour un index déclaré depuis, elles
            # feraient échouer toute la reprise. L'index s'efface (54000 : limite de PostgreSQL dépassée), le gardien le reposera s'il le peut.
            if not undoable or getattr(error.orig, "sqlstate", None) != "54000":
                raise
            await drop_declared(self._session, (row["doctype"] for row in prepared))
            await self._session.execute(insert(table), prepared)
        return len(prepared)

    def _merging_insert(self, name: str, table: Any) -> Any:
        """L'insertion d'une reprise : simple pour les documents et l'historique, conciliante pour ce que l'organisation a pu déjà poser."""
        if name in ("documents", "versions"):
            return insert(table)
        dialect = postgresql if self._session.get_bind().dialect.name == "postgresql" else sqlite
        stmt = dialect.insert(table)
        keys = [column.name for column in table.primary_key.columns]
        if name == "naming":  # jamais un numéro déjà donné
            mine, theirs = table.c.last_number, stmt.excluded.last_number
            return stmt.on_conflict_do_update(index_elements=keys, set_={"last_number": case((theirs > mine, theirs), else_=mine)})
        if name in _ARCHIVE_WINS:
            return stmt.on_conflict_do_update(index_elements=keys, set_={c.name: stmt.excluded[c.name] for c in table.columns if c.name not in keys})
        return stmt.on_conflict_do_nothing()

    async def documents_besides(self, doctypes: Iterable[str]) -> int:
        """Combien de documents l'organisation a, ceux de `doctypes` mis à part."""
        stmt = select(func.count()).select_from(self._t).where(self._scope(self._t.c.doctype.not_in(sorted(doctypes))))
        return int((await self._session.execute(stmt)).scalar_one())

    async def table_count(self, name: str) -> int:
        """Le nombre de lignes du tenant dans une table logique (ce que le manifeste annonce)."""
        tables = self._tables_by_name()
        if name not in tables:
            raise KeyError(name)
        table = tables[name]
        stmt = select(func.count()).select_from(table).where(table.c.tenant_id == self._tenant)
        return int((await self._session.execute(stmt)).scalar_one())
