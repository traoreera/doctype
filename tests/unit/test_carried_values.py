"""Une valeur recopiée telle quelle, que l'appelant ne peut pas corriger là où il écrit, n'est pas rejugée (`builder.Carried`).

Une définition change après coup (un motif plus strict, une option retirée d'une liste, un champ devenu obligatoire ou retiré), et la valeur
d'hier ne passe plus l'écriture stricte. Ce que ces tests défendent :

- un document SOUMIS garde ses champs `allow_on_submit` modifiables, par l'API comme par un hook (un paiement met à jour le reste dû) ;
- un document annulé s'AMENDE et un document de la corbeille se RESTAURE : le brouillon obtenu se corrige ensuite ;
- aucune valeur invalide NOUVELLE n'entre par là : un champ modifiable, une valeur changée, un brouillon, une création restent stricts.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from tests.conftest import make_ctx
from xcore_doctype.core import builder
from xcore_doctype.core.errors import DoctypeError, ValidationFailed
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.document.hooks import HookRegistry

GRANTS = [f"lab:{t}:{a}" for t in ("facture", "paiement") for a in ("read", "write", "submit", "cancel", "delete")]
CTX = make_ctx("acme", "alice", permissions=GRANTS)

LIGNE = {
    "schema_version": 1, "name": "Facture Ligne", "istable": True,
    "fields": [{"fieldname": "article", "fieldtype": "Text", "required": True}, {"fieldname": "couleur", "fieldtype": "Color"}],
}
FACTURE = {
    "schema_version": 1, "name": "Facture", "module": "lab", "submittable": True,
    "fields": [
        {"fieldname": "client", "fieldtype": "Text", "required": True},
        {"fieldname": "mail", "fieldtype": "Text", "format": "email"},
        {"fieldname": "kind", "fieldtype": "Select", "options": ["Vente", "Avoir"]},
        {"fieldname": "since", "fieldtype": "Date"},
        {"fieldname": "lignes", "fieldtype": "Table", "options": "Facture Ligne"},
        {"fieldname": "reste", "fieldtype": "Int", "allow_on_submit": True},
        {"fieldname": "site", "fieldtype": "Text", "format": "url", "allow_on_submit": True},
    ],
}
PAIEMENT = {
    "schema_version": 1, "name": "Paiement", "module": "lab", "submittable": True,
    "fields": [{"fieldname": "facture", "fieldtype": "Link", "options": "Facture", "required": True}],
    "hooks": {"on_submit": ["lab.pay"]},
}
VALID = {"client": "Awa", "mail": "a@b.fr", "kind": "Vente", "since": "2026-01-05", "lignes": [{"article": "Vis", "couleur": "#ff0000"}], "reste": 100}

# Ce qu'une version passée de la définition a laissé enregistrer, et que celle d'aujourd'hui refuse.
YESTERDAY = {
    "un retour à la ligne": {"mail": "a@b.fr\n"},
    "une option retirée": {"kind": "Devis"},
    "un champ devenu obligatoire": {"client": None},
    "une date d'avant le format strict": {"since": "2026-1-5"},
    "une cellule d'une ligne": {"lignes": [{"article": "Vis", "couleur": "#FFF\n"}]},
    "un champ retiré du type": {"ancien": "x"},
    "tout à la fois": {"mail": "a@b.fr\n", "kind": "Devis", "client": None, "ancien": "x"},
}
cases = pytest.mark.parametrize("stale", YESTERDAY.values(), ids=YESTERDAY)


class _Log:
    def info(self, *a, **k) -> None: ...

    error = warning = info


async def pay(event) -> None:
    """Ce que fait un paiement : il relit la facture soumise et met son reste dû à zéro."""
    facture = await event.tx.get("Facture", event.data["facture"], lock=True)
    await event.tx.update("Facture", facture["name"], {**facture["data"], "reste": 0}, facture["version"])


async def bad_payment(event) -> None:
    facture = await event.tx.get("Facture", event.data["facture"], lock=True)
    await event.tx.update("Facture", facture["name"], {**facture["data"], "site": "pas une adresse"}, facture["version"])


@pytest.fixture(params=[pay])
def svc(request, db, tables) -> DocumentService:
    reg = DocTypeRegistry()
    for raw in (LIGNE, FACTURE, PAIEMENT):
        reg.register(parse_definition(raw))
    reg.validate_links()
    hooks = HookRegistry()
    hooks.register("lab.pay", request.param)
    service = DocumentService(reg, db, tables, _Log(), hooks=hooks)
    service.raw = lambda name, values: _store(db, tables, name, values)  # type: ignore[attr-defined]
    return service


async def _store(db, tables, name: str, values: dict) -> dict:
    """Écrit dans la base ce que le moteur d'aujourd'hui refuserait d'y écrire : une valeur enregistrée sous une définition passée."""
    t = tables.documents
    where = (t.c.tenant_id == "acme", t.c.doctype == "Facture", t.c.name == name)
    async with db.session() as session:
        data = dict((await session.execute(select(t.c.data).where(*where))).scalar_one())
        for key, value in values.items():
            data.pop(key, None) if value is None else data.__setitem__(key, value)
        await session.execute(update(t).where(*where).values(data=data))
    return data


async def submitted(svc, stale: dict) -> tuple[dict, dict]:
    doc = await svc.create(CTX, "Facture", VALID)
    doc = await svc.submit(CTX, "Facture", doc["name"], doc["version"])
    return doc, await svc.raw(doc["name"], stale)


def fields(refusal) -> list[tuple[str, str]]:
    return sorted((d["field"], d["type"]) for d in refusal.value.details)


# ── Un document soumis ────────────────────────────────────────
@cases
async def test_a_submitted_document_keeps_its_editable_fields_editable(svc, stale):
    doc, stored = await submitted(svc, stale)
    saved = await svc.update(CTX, "Facture", doc["name"], {**stored, "reste": 40}, doc["version"])
    assert saved["data"] == {**stored, "reste": 40}  # le reste est tel qu'il était, au caractère près


@cases
async def test_a_payment_still_updates_an_invoice_whose_definition_moved_on(svc, stale):
    """Le cas qui coûte : un hook écrit la facture soumise. Refusée, c'est tout le paiement qui ne se soumet plus."""
    doc, stored = await submitted(svc, stale)
    pay = await svc.create(CTX, "Paiement", {"facture": doc["name"]})
    await svc.submit(CTX, "Paiement", pay["name"], pay["version"])
    assert (await svc.get(CTX, "Facture", doc["name"]))["data"] == {**stored, "reste": 0}


async def test_nothing_new_and_invalid_enters_a_submitted_document(svc):
    doc, stored = await submitted(svc, YESTERDAY["tout à la fois"])
    send = lambda **over: svc.update(CTX, "Facture", doc["name"], {**stored, **over}, doc["version"])  # noqa: E731
    with pytest.raises(ValidationFailed) as refused:  # un champ MODIFIABLE se juge comme toujours
        await send(site="pas une adresse")
    assert fields(refused) == [("site", "value_error")]
    for changed in ({"mail": "autre@b.fr\n"}, {"mail": "bon@b.fr"}, {"kind": "Facturette"}, {"ancien": "y"}, {"inconnu": None}, {"lignes": [{"article": "Vis", "couleur": "rouge"}]}):
        with pytest.raises(ValidationFailed) as refused:  # une valeur CHANGÉE n'est plus une valeur recopiée
            await send(**changed)
        assert [f.split(".")[0] for f, _ in fields(refused)] == list(changed), changed
    assert (await svc.get(CTX, "Facture", doc["name"]))["data"] == stored
    # Un champ modifiable qui porte lui-même une valeur d'hier : l'appelant PEUT la corriger, on la lui demande (comme sur un brouillon).
    stored = await svc.raw(doc["name"], {"site": "https://exemple.fr\n"})
    with pytest.raises(ValidationFailed) as refused:
        await svc.update(CTX, "Facture", doc["name"], {**stored, "reste": 3}, doc["version"])
    assert fields(refused) == [("site", "value_error")]
    assert (await svc.update(CTX, "Facture", doc["name"], {**stored, "site": "https://exemple.fr", "reste": 3}, doc["version"]))["data"]["reste"] == 3


@pytest.mark.parametrize("svc", [bad_payment], indirect=True)
async def test_a_hook_that_writes_something_invalid_is_still_a_hook_defect(svc):
    doc, _ = await submitted(svc, YESTERDAY["un retour à la ligne"])
    pay = await svc.create(CTX, "Paiement", {"facture": doc["name"]})
    with pytest.raises(DoctypeError) as refused:
        await svc.submit(CTX, "Paiement", pay["name"], pay["version"])
    assert refused.value.code == "hook_invalid_write" and [d["field"] for d in refused.value.details] == ["site"]



# ── Amender, restaurer ────────────────────────────────────────
@cases
async def test_a_cancelled_document_is_amended_and_the_draft_is_then_corrected(svc, stale):
    doc, stored = await submitted(svc, stale)
    doc = await svc.cancel(CTX, "Facture", doc["name"], doc["version"])
    draft = await svc.amend(CTX, "Facture", doc["name"])
    assert draft["docstatus"] == 0 and draft["data"] == stored
    # Le brouillon, lui, se corrige : l'enregistrer ou le soumettre tel quel est refusé, champ par champ. (La clé d'un champ retiré du
    # type n'est pas une saisie à corriger : elle reste où elle était, voir plus bas.)
    to_fix = set(stale) - {"ancien"}
    if to_fix:
        with pytest.raises(ValidationFailed) as refused:
            await svc.update(CTX, "Facture", draft["name"], draft["data"], draft["version"])
        assert {f.split(".")[0] for f, _ in fields(refused)} == to_fix
        with pytest.raises(ValidationFailed):
            await svc.submit(CTX, "Facture", draft["name"], draft["version"])
    fixed = {**draft["data"], **{k: VALID[k] for k in stale if k in VALID}}
    fixed = await svc.update(CTX, "Facture", draft["name"], fixed, draft["version"])
    assert (await svc.submit(CTX, "Facture", fixed["name"], fixed["version"]))["docstatus"] == 1


@cases
async def test_a_trashed_document_is_restored_and_then_corrected(svc, stale):
    draft = await svc.create(CTX, "Facture", VALID)
    stored = await svc.raw(draft["name"], stale)
    await svc.delete(CTX, "Facture", draft["name"])
    [row] = (await svc.trash(CTX, "Facture"))["items"]
    back = await svc.restore(CTX, "Facture", row["id"])
    assert back["name"] == draft["name"] and back["data"] == stored
    if set(stale) - {"ancien"}:
        with pytest.raises(ValidationFailed):
            await svc.update(CTX, "Facture", back["name"], back["data"], back["version"])


# ── Partout ailleurs, l'écriture reste stricte ────────────────
async def test_a_draft_is_asked_for_the_correction_and_a_creation_never_takes_it(svc):
    draft = await svc.create(CTX, "Facture", VALID)
    stored = await svc.raw(draft["name"], YESTERDAY["un retour à la ligne"])
    with pytest.raises(ValidationFailed) as refused:  # un brouillon se corrige : on le demande
        await svc.update(CTX, "Facture", draft["name"], {**stored, "reste": 1}, draft["version"])
    assert fields(refused) == [("mail", "value_error")]
    for stale in YESTERDAY.values():
        data = {k: v for k, v in {**VALID, **stale}.items() if v is not None}
        with pytest.raises(ValidationFailed):
            await svc.create(CTX, "Facture", data)


# ── Un champ retiré du type ───────────────────────────────────
@pytest.mark.parametrize("svc", [pay], indirect=True)
async def test_the_key_of_a_field_removed_since_stays_where_it_was(svc):
    """Le plugin qui ajoutait le champ est parti. Qui lit puis réécrit le document (un client de l'API, un hook) renvoie la clé sans le savoir."""
    draft = await svc.create(CTX, "Facture", VALID)
    stored = await svc.raw(draft["name"], {"mcf_export": True, "mcf_note": "à garder"})
    read = await svc.get(CTX, "Facture", draft["name"])
    saved = await svc.update(CTX, "Facture", draft["name"], {**read["data"], "reste": 7}, read["version"])
    assert saved["data"] == {**stored, "reste": 7}  # rien de perdu : la valeur attend le retour du plugin
    payment = await svc.create(CTX, "Paiement", {"facture": draft["name"]})
    await svc.submit(CTX, "Paiement", payment["name"], payment["version"])  # le hook relit la facture et la réécrit, clés comprises
    saved = await svc.get(CTX, "Facture", draft["name"])
    assert saved["data"] == {**stored, "reste": 0}
    # Une clé que personne n'avait enregistrée, ou la même avec une autre valeur, reste une faute : `extra="forbid"` protège des coquilles.
    # … même vide : `{"custmer": null}` est une coquille, et l'accepter en silence la cacherait.
    for wrong in ({"mcf_inconnu": 1}, {"mcf_inconnu": None}, {"mcf_note": "changée"}, {"Mcf": 1}):
        with pytest.raises(ValidationFailed) as refused:
            await svc.update(CTX, "Facture", draft["name"], {**saved["data"], **wrong}, saved["version"])
        assert fields(refused) == [(next(iter(wrong)), "extra_forbidden")]
    # Ne pas la renvoyer la retire, comme le fait le Desk.
    without = {k: v for k, v in saved["data"].items() if k != "mcf_export"}
    lighter = await svc.update(CTX, "Facture", draft["name"], without, saved["version"])
    assert lighter["data"] == without
    # Et un brouillon qui la porte encore se soumet : ce n'est pas une saisie à corriger, le Desk ne la montre même pas.
    assert (await svc.submit(CTX, "Facture", lighter["name"], lighter["version"]))["data"]["mcf_note"] == "à garder"


def test_the_models_built_for_carried_keys_stay_few(svc):
    """Un modèle assoupli par ENSEMBLE de clés recopiées, et l'ensemble vient de ce qu'un client renvoie : sans borne, chaque sous-ensemble
    des vieilles clés d'un document laisserait un modèle en mémoire pour toujours."""
    compiled = svc._registry.get("Facture")
    stored = {**VALID, **{f"vieux_{i}": i for i in range(8)}}
    carried = builder.Carried.beside(compiled.definition, stored)
    subsets = [{k: v for k, v in stored.items() if not k.startswith("vieux_") or (n >> int(k[6:])) & 1} for n in range(1, 60)]
    for _ in range(2):  # deux tours : un ensemble oublié se reconstruit, et répond pareil
        for payload in subsets:
            assert compiled.validate_data(dict(payload), carried=carried) == payload
            assert len(builder._RELAXED[compiled.model]) <= builder.MAX_RELAXED
    assert len(builder._RELAXED[compiled.model]) == builder.MAX_RELAXED
