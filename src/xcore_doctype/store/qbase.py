"""Les types et constantes partagés de la couche requêtes (process/architecture.md)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


from xcore_doctype.core.builder import Filter
from xcore_doctype.security.permissions import Scope
from xcore_doctype.core.schema import DECIMAL_TYPES

# Colonnes système triables. Les champs d'un DocType s'y ajoutent, jamais l'inverse
# (leurs noms réservés interdisent toute collision, voir schema.RESERVED_FIELDNAMES).
SYSTEM_SORTABLE = ("name", "creation", "modified", "owner", "docstatus", "workflow_state")

# États d'un document soumettable (colonne `docstatus`).
DRAFT, SUBMITTED, CANCELLED = 0, 1, 2
STATUS_WORDS = {DRAFT: "un brouillon", SUBMITTED: "soumis", CANCELLED: "annulé"}


class UniqueViolation(Exception):
    """Une valeur `unique` est déjà portée par un autre document : `field` dit lequel de ses champs."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def _typed(ftype: str, value: Any) -> Any:
    """Un filtre Decimal arrive en chaîne canonique (la forme stockée) mais se compare en NUMERIC : il faut un `Decimal` à lier."""
    if ftype not in DECIMAL_TYPES or value is None:
        return value
    if isinstance(value, Filter):
        operand = [Decimal(v) for v in value.value] if value.op in ("in", "between") else Decimal(value.value)
        return Filter(value.op, operand)
    return Decimal(value)


def _utc(dt: datetime) -> datetime:
    # SQLite restitue des datetimes naïfs : on les relit comme de l'UTC.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class StoredDoc:
    doctype: str
    name: str
    data: dict[str, Any]
    owner: str
    creation: datetime
    modified: datetime
    version: int
    docstatus: int = DRAFT
    amended_from: str | None = None
    workflow_state: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "doctype": self.doctype,
            "name": self.name,
            "owner": self.owner,
            "creation": self.creation.isoformat(),
            "modified": self.modified.isoformat(),
            "version": self.version,
            "docstatus": self.docstatus,
            "amended_from": self.amended_from,
            **({"workflow_state": self.workflow_state} if self.workflow_state is not None else {}),
            "data": self.data,
        }


# Ce sur quoi l'écran « Fichiers » trie : la date de dépôt, le nom, la taille (le nom suit la collation de chaque base, comme tout tri de texte).
FILE_SORTABLE = ("creation", "filename", "size")
# Termes d'une UNION ALL par instruction composée (`Query._union`) : sous la limite de SQLite (500), quel que soit le nombre de places à fichiers.
UNION_CHUNK = 200


@dataclass(frozen=True, slots=True)
class FileCiters:
    """Où l'appelant peut voir des fichiers dans UN DocType (`Query.cited_files`) : ses champs Image/Attach et ses pièces jointes, jugés sur le
    document qui les cite. `read` / `write` : les périmètres de l'appelant sur ce type (`write` ne sert qu'à dire s'il pourra les détacher).
    Un DocType VIRTUEL (ses documents ne sont pas dans `xdt_document`) donne à la place les noms des documents que sa source lui laisse lire (`names`) et
    écrire (`writable`)."""

    doctype: str
    read: Scope
    write: Scope
    fields: tuple[str, ...] = ()
    attachments: bool = True
    names: frozenset[str] | None = None
    writable: frozenset[str] = frozenset()

