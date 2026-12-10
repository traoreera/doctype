"""La clause des PERMISSIONS UTILISATEUR n'est bâtie que là où l'utilisateur en a (traoreera/erp, point 1.7 « le volume »).

Le périmètre SQL d'un type stocké porte, pour chaque cible possible d'une restriction (le type lui-même et la cible de chacun de ses
champs Lien), « aucune restriction sur cette cible, ou une valeur vide, ou une valeur permise » : deux sous-requêtes par cible. Pour qui
n'a AUCUNE permission utilisateur — presque tout le monde —, la condition est toujours vraie, mais elle se bâtissait, se compilait et
s'évaluait à chaque instruction. Mesuré sous SQLite, créer une pièce de stock (une lecture par article) : 100 lignes 3,1 s → 0,4 s,
300 lignes 8,4 s → 1,3 s.

`Query` lit désormais UNE fois par transaction les cibles des permissions de l'utilisateur (`_know_restrictions`) et ne bâtit la clause
que pour elles. Le prédicat ne change pas — la matrice (`test_permissions_matrix.py`) le compare toujours à un oracle — ; ces tests
défendent ce qui est nouveau : rien n'est bâti sans permission, seule la cible visée l'est, `applies_to` et l'utilisateur comptent, et une
permission écrite DANS la transaction vaut pour la lecture suivante de cette transaction.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from sqlalchemy import event

from tests.conftest import make_ctx
from xcore_doctype.features.aggregation import Metric
from xcore_doctype.security.context import RequestContext
from xcore_doctype.core.errors import NotFound, VersionConflict
from xcore_doctype.security.permissions import USER_PERMISSION, Scope, scope_for
from xcore_doctype.store.query import Query
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition

SYSTEM_DIR = Path(__file__).resolve().parents[2] / "src" / "xcore_doctype" / "system_plugin_dir" / "doctypes"
WAREHOUSE = {"schema_version": 1, "name": "Warehouse", "module": "shop", "naming": "prompt", "fields": [{"fieldname": "label", "fieldtype": "Text"}]}
MOVE = {
    "schema_version": 1, "name": "Move", "module": "shop", "naming": "prompt", "title_field": "title",
    "fields": [
        {"fieldname": "title", "fieldtype": "Text"},
        {"fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse"},
        {"fieldname": "qty", "fieldtype": "Decimal", "decimals": 2},
    ],
}
AWA = make_ctx("acme", "awa-id", permissions=["shop:move:read", "shop:move:write", "shop:move:delete", "shop:warehouse:read"])
SEED = RequestContext.system("acme", "semis")
ALIAS = "AS user_permission"  # la sous-requête de `_user_permission_rows`, telle que SQLAlchemy la nomme


@pytest.fixture
def move(db, tables):
    reg = DocTypeRegistry()
    for raw in (WAREHOUSE, MOVE, yaml.safe_load((SYSTEM_DIR / "user_permission.yaml").read_text())):
        reg.register(parse_definition(raw))
    return reg.get("Move").definition


@pytest.fixture
async def seeded(db, tables, move):
    async with db.session() as s:
        q = Query(s, SEED, tables)
        for w in ("W1", "W2"):
            await q.insert("Warehouse", w, {"label": w})
        await q.insert("Move", "m1", {"title": "m1", "warehouse": "W1", "qty": "1.00"})
        await q.insert("Move", "m2", {"title": "m2", "warehouse": "W2", "qty": "2.00"})
        await q.insert("Move", "m3", {"title": "m3", "qty": "4.00"})  # sans entrepôt : un lien vide passe toute restriction
    return move


class Capture:
    """Le SQL réellement émis, le temps d'un bloc."""

    def __init__(self, db) -> None:
        self.db, self.statements, self.params = db, [], []

    def _on(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(statement)
        self.params.append(list(parameters.values()) if isinstance(parameters, dict) else list(parameters or ()))

    def __enter__(self):
        event.listen(self.db.engine.sync_engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *exc):
        event.remove(self.db.engine.sync_engine, "before_cursor_execute", self._on)

    def subqueries(self) -> int:
        return sum(s.count(ALIAS) for s in self.statements)

    def permission_reads(self) -> int:
        """Les lectures des cibles d'un utilisateur (`_know_restrictions`) : une instruction sur les `User Permission`, hors sous-requête."""
        return sum(USER_PERMISSION in p and ALIAS not in s for s, p in zip(self.statements, self.params))


async def permit(db, tables, row: dict, name: str = "up-1") -> None:
    async with db.session() as s:
        await Query(s, SEED, tables).insert(USER_PERMISSION, name, row)


def scope_of(move, action="read") -> Scope:
    return scope_for(move, AWA, action)


async def every_door(q: Query, move, scope: Scope) -> dict[str, object]:
    """Chaque lecture de `Query` qui juge le périmètre d'un utilisateur, et ce qu'elle voit."""
    names = lambda docs: sorted(d.name for d in docs)  # noqa: E731
    return {
        "get": [n for n in ("m1", "m2", "m3") if await q.get("Move", n, scope=scope) is not None],
        "list": names((await q.list(move, filters={}, order_by="name", descending=False, limit=10, offset=0, scope=scope))[0]),
        "find": names(await q.find(move, filters={}, order_by="name", descending=False, limit=10, scope=scope)),
        "field_values": sorted(await q.field_values(move, "qty", filters={}, scope=scope)),
        "grouped_values": sorted(await q.grouped_values(move, "qty", "title", filters={}, scope=scope)),
        "aggregate": (await q.aggregate(move, filters={}, group=None, metrics=[Metric("count")], keys=None, limit=10, scope=scope))[0],
        "search": names(await q.search(move, "m", limit=10, scope=scope)),
        "existing_names": sorted(await q.existing_names("Move", ["m1", "m2", "m3"], scope=scope)),
    }


EVERYTHING = {
    "get": ["m1", "m2", "m3"], "list": ["m1", "m2", "m3"], "find": ["m1", "m2", "m3"], "field_values": ["1.00", "2.00", "4.00"],
    "grouped_values": [("m1", "1.00"), ("m2", "2.00"), ("m3", "4.00")], "aggregate": [(3,)], "search": ["m1", "m2", "m3"],
    "existing_names": ["m1", "m2", "m3"],
}
W1_ONLY = {
    "get": ["m1", "m3"], "list": ["m1", "m3"], "find": ["m1", "m3"], "field_values": ["1.00", "4.00"],
    "grouped_values": [("m1", "1.00"), ("m3", "4.00")], "aggregate": [(2,)], "search": ["m1", "m3"], "existing_names": ["m1", "m3"],
}


async def test_without_any_user_permission_no_subquery_is_built(db, tables, seeded):
    with Capture(db) as seen:
        async with db.session() as s:
            assert await every_door(Query(s, AWA, tables), seeded, scope_of(seeded)) == EVERYTHING
    assert seen.subqueries() == 0
    assert seen.permission_reads() == 1  # les cibles de l'utilisateur : lues UNE fois pour toute la transaction, pas à chaque lecture


async def test_only_the_restricted_target_gets_its_clause(db, tables, seeded):
    await permit(db, tables, {"member": "awa", "user": "awa-id", "allow": "Warehouse", "for_value": "W1"})
    with Capture(db) as seen:
        async with db.session() as s:
            q = Query(s, AWA, tables)
            assert await every_door(q, seeded, scope_of(seeded)) == W1_ONLY
            before = seen.subqueries()
            await q.list(seeded, filters={}, order_by="name", descending=False, limit=10, offset=0, scope=scope_of(seeded))
    # La cible Entrepôt : deux sous-requêtes (« aucune restriction » et « une valeur permise ») dans la page ET dans le compte ;
    # le type lui-même (le nom du document) n'en a aucune, l'utilisateur n'a pas de permission sur Move.
    assert seen.subqueries() - before == 4


@pytest.mark.parametrize("applies_to, expected, subqueries", [("Other", EVERYTHING, 0), ("Move", W1_ONLY, 2), ("", W1_ONLY, 2)])
async def test_applies_to_bounds_the_clause_to_its_type(db, tables, seeded, applies_to, expected, subqueries):
    await permit(db, tables, {"member": "awa", "user": "awa-id", "allow": "Warehouse", "for_value": "W1", "applies_to": applies_to})
    with Capture(db) as seen:
        async with db.session() as s:
            assert await every_door(Query(s, AWA, tables), seeded, scope_of(seeded)) == expected
            before = seen.subqueries()
            await Query(s, AWA, tables).find(seeded, filters={}, order_by="name", descending=False, limit=10, scope=scope_of(seeded))
    assert seen.subqueries() - before == subqueries


async def test_another_user_s_permission_costs_nothing(db, tables, seeded):
    await permit(db, tables, {"member": "bob", "user": "bob-id", "allow": "Warehouse", "for_value": "W1"})
    with Capture(db) as seen:
        async with db.session() as s:
            assert await every_door(Query(s, AWA, tables), seeded, scope_of(seeded)) == EVERYTHING
    assert seen.subqueries() == 0


async def test_a_permission_written_in_the_transaction_applies_to_its_next_read(db, tables, seeded):
    """Le savoir est par transaction : une permission utilisateur créée, modifiée ou supprimée DANS la transaction (un hook, une
    restauration de la corbeille…) vaut pour la lecture suivante, jamais une lecture avec des cibles d'avant.

    Deux fautes possibles, de poids inégal. Des cibles en MOINS (une permission créée ou étendue, oubliée) laisseraient voir ce
    qu'elle interdit : chaque écriture est donc suivie d'une lecture qui la vérifie. Des cibles en TROP (une permission supprimée
    ou bornée à un autre type, oubliée) ne laissent rien passer — la clause bâtie reste le prédicat complet —, mais coûtent ce
    que ce correctif retire : on vérifie aussi que rien n'est plus bâti."""
    scope = scope_of(seeded)
    row = {"member": "awa", "user": "awa-id", "allow": "Warehouse", "for_value": "W1"}
    async with db.session() as s:
        q = Query(s, AWA, tables)

        async def doors(expected: dict[str, object], *, built: bool) -> None:
            with Capture(db) as seen:
                assert await every_door(q, seeded, scope) == expected
            assert (seen.subqueries() > 0) is built, seen.subqueries()

        await doors(EVERYTHING, built=False)  # les cibles sont lues : aucune
        await q.insert(USER_PERMISSION, "up-1", {**row, "applies_to": "Other"})
        await doors(EVERYTHING, built=False)  # bornée à un autre type : rien à bâtir
        up = await q.get(USER_PERMISSION, "up-1", scope=Scope.everything("read"))
        await q.update(USER_PERMISSION, "up-1", {**up.data, "applies_to": ""}, up.version, scope=Scope.everything("write"))
        await doors(W1_ONLY, built=True)  # modifiée : elle vaut désormais pour Move
        assert await q.delete(USER_PERMISSION, "up-1", scope=Scope.everything("delete"))
        await doors(EVERYTHING, built=False)  # supprimée : plus rien à bâtir
        await q.insert(USER_PERMISSION, "up-2", {**row, "applies_to": ""})
        await doors(W1_ONLY, built=True)  # créée : elle vaut aussitôt
        assert await q.delete(USER_PERMISSION, "up-2", scope=Scope.everything("delete"))
        await doors(EVERYTHING, built=False)
        assert await q.insert_if_absent(USER_PERMISSION, "up-3", {"member": "awa", "user": "awa-id", "allow": "Move", "for_value": "m2"})
        assert (await every_door(q, seeded, scope))["find"] == ["m2"]  # une restriction sur le type lui-même : le nom du document


async def test_the_writes_judge_with_the_same_clause(db, tables, seeded):
    """Modifier, supprimer : le périmètre d'écriture porte la même clause, bâtie de la même façon."""
    await permit(db, tables, {"member": "awa", "user": "awa-id", "allow": "Warehouse", "for_value": "W1"})
    write = scope_of(seeded, "write")
    async with db.session() as s:
        q = Query(s, AWA, tables)
        m2 = await q.get("Move", "m2", scope=Scope.everything("read"))
        with pytest.raises((NotFound, VersionConflict)):  # hors périmètre : l'UPDATE conditionnel ne touche rien (le service a dit 404 avant)
            await q.update("Move", "m2", {**m2.data, "title": "changé"}, m2.version, scope=write)
        assert (await q.get("Move", "m2", scope=Scope.everything("read"))).data["title"] == "m2"
        m1 = await q.get("Move", "m1", scope=Scope.everything("read"))
        assert (await q.update("Move", "m1", {**m1.data, "title": "changé"}, m1.version, scope=write)).data["title"] == "changé"
        assert not await q.delete("Move", "m2", scope=scope_of(seeded, "delete"))
        assert await q.delete("Move", "m3", scope=scope_of(seeded, "delete"))  # un lien vide passe
