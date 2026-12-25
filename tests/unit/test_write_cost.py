"""Ce que coûte une écriture, en instructions SQL (24 déc. 2026).

Chaque instruction est un aller-retour — sous SQLite plusieurs passages de fil, sous PostgreSQL le réseau — et le temps d'une
écriture suit leur nombre : l'installation d'un plan comptable de 600 comptes par l'ERP en émettait 8 672. Trois ne servaient à
rien : la purge d'historique d'une création (qui ne trouve rien), la lecture des bornes de la génération avant chaque purge, et la
relecture du document après chaque UPDATE (que `RETURNING` rend).

Ces tests fixent le COMPTE d'une écriture ordinaire — un type suivi, sans lien, sans champ unique, sans hook, un utilisateur sans
restriction — pour qu'une instruction de plus par écriture soit une décision, pas un accident. Si l'un d'eux tombe parce que vous
en ajoutez une : vérifiez qu'elle est nécessaire, changez le nombre, et dites pourquoi dans le commit.
"""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from tests.unit.test_versions import Statements, service

GRANTS = [f"sales:{t}:{a}" for t in ("deal", "ask") for a in ("read", "write", "delete", "submit", "cancel", "workflow_voir")]
CTX = make_ctx(permissions=GRANTS)
DEAL = {
    "schema_version": 1, "name": "Deal", "module": "sales", "submittable": True,
    "fields": [{"fieldname": "title", "fieldtype": "Text"}],
}
ASK = {
    "schema_version": 1, "name": "Ask", "module": "sales", "fields": [{"fieldname": "title", "fieldtype": "Text"}],
    "workflow": {"states": [{"name": "Brouillon"}, {"name": "Vu"}], "transitions": [{"action": "voir", "from": "Brouillon", "to": "Vu"}]},
}

# Ce que chaque geste émet aujourd'hui. Une création : l'habillage de l'organisation, les restrictions de l'utilisateur, le document,
# son entrée d'historique. Les autres lisent d'abord le document (périmètre de lecture, puis celui du geste), l'écrivent, puis
# l'historique : l'entrée et UNE purge.
BUDGET = {"create": 4, "update": 10, "submit": 8, "cancel": 8, "transition": 7, "delete": 15}


async def gestures(s):
    """Chaque geste, dans l'ordre où un document les vit ; un premier document de chaque type a déjà payé ce qui ne se paie qu'une fois
    (la présence de l'organisation sur le type)."""
    await s.create(CTX, "Deal", {"title": "amorce"})
    await s.create(CTX, "Ask", {"title": "amorce"})
    deal: dict = {}
    ask = await s.create(CTX, "Ask", {"title": "A"})

    async def create():
        deal.update(await s.create(CTX, "Deal", {"title": "D"}))
        return deal

    return {
        "create": ("Deal", create),
        "update": ("Deal", lambda: s.update(CTX, "Deal", deal["name"], {"title": "D2"}, 1)),
        "submit": ("Deal", lambda: s.submit(CTX, "Deal", deal["name"], 2)),
        "cancel": ("Deal", lambda: s.cancel(CTX, "Deal", deal["name"], 3)),
        "transition": ("Ask", lambda: s.workflow_transition(CTX, "Ask", ask["name"], "voir", 1)),
    }


async def test_the_statements_of_an_ordinary_write_are_counted(db, tables):
    s = service(db, tables, DEAL, ASK)
    counted = {}
    for gesture, (_, run) in (await gestures(s)).items():
        with Statements(db) as made:
            await run()
        counted[gesture] = len(made.all)
    draft = await s.create(CTX, "Deal", {"title": "à jeter"})
    with Statements(db) as made:
        await s.delete(CTX, "Deal", draft["name"])
    counted["delete"] = len(made.all)
    assert counted == BUDGET


@pytest.mark.parametrize("gesture", ["update", "submit", "cancel", "transition"])
async def test_the_written_document_comes_back_from_its_write_never_from_a_second_read(db, tables, gesture):
    """L'UPDATE conditionnel rend la ligne qu'il écrit (`RETURNING`) : rien ne relit le document derrière lui, et ce qu'il rend est
    exactement ce qu'une lecture trouve ensuite — version incrémentée, date de modification, état, contenu."""
    s = service(db, tables, DEAL, ASK)
    runs = await gestures(s)
    for earlier in list(runs)[: list(runs).index(gesture)]:
        await runs[earlier][1]()
    doctype, run = runs[gesture]
    with Statements(db) as made:
        written = await run()
    writes = [i for i, st in enumerate(made.all) if st.startswith("update xdt_document")]
    assert len(writes) == 1 and " returning " in made.all[writes[0]], made.all
    after = made.all[writes[0] + 1 :]
    assert not [st for st in after if st.startswith("select") and "from xdt_document" in st], after
    assert written == await s.get(CTX, doctype, written["name"])
