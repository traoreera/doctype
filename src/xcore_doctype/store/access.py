"""Accès base : vérification asynchrone (D11) et création des tables système."""

from __future__ import annotations

from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateColumn

from xcore_doctype.core.errors import ConfigurationError
from xcore_doctype.store.tables import DOCUMENT_TABLE, SystemTables

_HINT = (
    "xcore-doctype exige une base asynchrone : dans integration.yaml, utilisez "
    "`type: sqlite+aio` avec une URL `sqlite+aiosqlite://...` (ou `postgresql+aio` avec "
    "`postgresql+asyncpg://...`). Le type `sqlite`/`postgresql` seul est l'adaptateur synchrone."
)
_ISOLATE_DB = (
    "tenancy.isolate_db est actif : mettez-le à false dans integration.yaml. L'isolation d'xcore-doctype est la colonne "
    "tenant_id (D3) ; la session isolée d'xcore n'expose pas la connexion dont le moteur a besoin pour créer ses tables. "
    "Si ce déploiement a déjà tourné avec isolate_db: true, ses tables xdt_* sont dans le schéma PostgreSQL « default » : sauvegardez, puis "
    "déplacez-les vers « public » AVANT de redémarrer (docs/guide.md), sinon les documents paraîtront absents."
)


async def ensure_async_database(db: Any) -> str:
    """Vérifie que `db` est un adaptateur asynchrone et retourne le nom du dialecte.

    Un `isinstance(db, AsyncSQLAdapter)` ne suffit pas : avec la tenancy, `get_service("db")`
    est un `TenantAwareDB` qui enveloppe l'adaptateur. On ouvre donc une session pour de vrai.
    """
    if db is None:
        raise ConfigurationError("aucune base `db` configurée. " + _HINT)
    try:
        async with db.session() as session:
            if type(session).__name__ == "_TenantAwareSession":  # xcore ≥ 2.11 : ni connexion ni DDL, le moteur ne peut pas y travailler
                raise ConfigurationError(_ISOLATE_DB)
            if not isinstance(session, AsyncSession):
                raise ConfigurationError(f"session de type {type(session).__name__}. " + _HINT)
            await session.execute(text("SELECT 1"))
    except ConfigurationError:
        raise
    except RuntimeError as e:
        # Depuis xcore 2.11, TenantAwareDB refuse en RuntimeError avant même qu'on ouvre la
        # session : soit l'adaptateur encapsulé n'est pas async (« sessions SQL asynchrones »),
        # soit l'isolation tenant exige PostgreSQL (« seul le dialecte PostgreSQL »). Les deux
        # sont des erreurs de configuration à nommer, pas des adaptateurs synchrones à deviner.
        if str(e).startswith("isolation tenant impossible"):
            # D32 : le moteur n'a pas besoin de `tenancy.isolate_db` (son isolation est la colonne tenant_id, D3).
            raise ConfigurationError(f"{e} Mettez `tenancy.isolate_db: false` dans integration.yaml : l'isolation "
                                     "d'xcore-doctype est la colonne tenant_id (D3). " + _HINT) from e
        if "asynchrones" in str(e):
            raise ConfigurationError(f"adaptateur synchrone détecté ({e}). " + _HINT) from e
        if "isolation tenant" in str(e):  # SQLite sous isolate_db : refusé par xcore avant même de rendre une session
            raise ConfigurationError(f"{_ISOLATE_DB} ({e})") from e
        raise ConfigurationError(f"base indisponible en l'état ({e}).") from e
    except (TypeError, AttributeError) as e:
        # L'adaptateur synchrone fournit un context manager sans `__aenter__`.
        raise ConfigurationError(f"adaptateur synchrone détecté ({e}). " + _HINT) from e
    # Lecture seule : le dialecte, jamais d'écriture via `.engine` (D3).
    return db.engine.dialect.name


async def create_system_tables(db: Any, tables: SystemTables) -> None:
    async with db.session() as session:
        conn = await session.connection()
        await conn.run_sync(tables.metadata.create_all)
        await conn.run_sync(_add_missing_columns, tables)
        await conn.run_sync(_ensure_indexes, tables)


def _add_missing_columns(conn: Any, tables: SystemTables) -> None:
    """Complète une table système créée par une version antérieure : seules les colonnes AJOUTÉES, jamais autre chose.

    `create_all` ne touche pas à une table qui existe déjà. Une colonne nouvelle doit donc pouvoir s'ajouter à chaud : nullable,
    ou avec une valeur par défaut qui donne à chaque ligne existante son état naturel (`docstatus` : brouillon). Une colonne
    obligatoire sans défaut serait un vrai changement de schéma, qui demande une migration et pas ce rattrapage.
    """
    existing = inspect(conn)
    for table in tables.metadata.sorted_tables:
        have = {c["name"] for c in existing.get_columns(table.name)}
        for column in table.columns:
            if column.name in have:
                continue
            if not column.nullable and column.server_default is None:
                raise ConfigurationError(
                    f"{table.name}.{column.name}: colonne obligatoire sans valeur par défaut, impossible à ajouter à chaud (migration requise)"
                )
            ddl = str(CreateColumn(column).compile(dialect=conn.dialect))
            conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {ddl}"))


def _ensure_indexes(conn: Any, tables: SystemTables) -> None:
    """Les index que `create_all` ne pose pas : ils n'existent pas dans les métadonnées (SQLite n'a pas d'équivalent GIN,
    et un index B-tree sur le JSON n servirait à rien — `data` y est du texte). Créés à chaud, `IF NOT EXISTS`, PostgreSQL
    seul : `data @> …` (liens dans les tables filles, `_points_to`) devient indexé au lieu d'un scan de la table.

    Les filtres `data->>'champ' = valeur` de la liste n'en profitent PAS : GIN n'indexe que la contenance. Leur index
    demande des colonnes promues (phase B), pas un index de plus ici.
    """
    if conn.dialect.name != "postgresql" or DOCUMENT_TABLE not in tables.metadata.tables:
        return
    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{DOCUMENT_TABLE}_data_gin ON {DOCUMENT_TABLE} USING gin (data)"))
