"""Les messages d'erreur dans la langue de la requête (`error_texts.py`) : des phrases à trous, appliquées quand l'erreur sort."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from xcore_doctype.core.errors import InvalidDefinition
from xcore_doctype.features import i18n_check
from xcore_doctype.features.error_texts import localize_detail, localized_errors, parse_errors
from xcore_doctype.features.translations import Translations

ERRORS = """
Accès refusé: Access denied
"{1} introuvable": "{1:t} not found"
"{1} « {2} » introuvable": "{1:t} “{2}” not found"
"{1} de {2} dépasse {3}": "{3} is exceeded by {1} of {2}"
"Valeurs refusées : {1}": "Refused values: {1:t}"
aucune ligne: no row
"{1} {2} est verrouillé": "{1:t} {2} is locked"
"{1}: champ inconnu {2}": "{1}: unknown field {2}"
"Compte {1}": "Compte {1}"
" ou ": " or "
"ligne {1}": "row {1}"
"""


@pytest.fixture
def tr(tmp_path):
    (tmp_path / "errors").mkdir()
    (tmp_path / "errors" / "en.yaml").write_text(ERRORS, encoding="utf-8")
    (tmp_path / "en.yaml").write_text("messages: {Emprunt: Loan}", encoding="utf-8")
    (tmp_path / "fr.yaml").write_text("messages: {Sales Invoice: Facture de vente, Bill: Note, Note: Note}", encoding="utf-8")
    out = Translations()
    assert out.load_dir("biblio", tmp_path) == ["en", "fr"]
    return out


@pytest.mark.parametrize(("said", "read"), [
    ("Accès refusé", "Access denied"),
    ("Client « Durand » introuvable", "Client “Durand” not found"),  # la plus précise des deux phrases gagne
    ("Emprunt « Emprunt » introuvable", "Loan “Emprunt” not found"),  # le type se traduit, le NOM du document est une donnée
    ("Facture de vente « F-1 » introuvable", "Sales Invoice “F-1” not found"),  # un libellé déjà traduit retrouve sa source
    ("facture de vente « F-1 » introuvable", "sales Invoice “F-1” not found"),
    ("Note « 1 » introuvable", "Note “1” not found"),  # deux textes donnent « Note » : on ne devine pas
    ("Pièce « a » b » introuvable", "Pièce “a » b” not found"),
    ("Remise de 12 dépasse 10", "10 is exceeded by Remise of 12"),  # l'ordre des mots est celui de la traduction
    ("Valeurs refusées : aucune ligne ; ligne 3 ; autre", "Refused values: no row; row 3; autre"),
    ("Accès refusé ; Client « A » introuvable\nAccès refusé", "Access denied; Client “A” not found\nAccess denied"),  # des refus joints par le code
    ("Client « A » introuvable ; Client « B » introuvable", "Client “A” not found; Client “B” not found"),
    ("Valeurs refusées : Client « A » introuvable ; Client « B » introuvable", "Refused values: Client “A” not found; Client “B” not found"),
    ("Facture de vente FA-1 est verrouillé", "Sales Invoice FA-1 is locked"),  # une espace entre deux trous : le plus long libellé connu
    ("- Client « A » introuvable\n- fields.2: aucune ligne", "- Client “A” not found\n- fields.2: no row"),
    ("Schéma : a ; blocs.1: champ inconnu x", "Schéma : a; blocs.1: unknown field x"),  # un trou de tête n'avale pas ce qui précède
    ("Valeurs refusées : « Emprunt » ou Facture de vente (Emprunt)", "Refused values: “Loan” or Sales Invoice (Loan)"),
    ("Aucune ligne", "No row"),
    ("Accès refusé.", "Access denied."),
    ("Compte de créances", "Compte de créances"),  # trop générale : écrite en face d'elle-même, pas appliquée
    ("Bénin : Accès refusé", "Bénin: Access denied"),
    ("Bénin : autre ; suite", "Bénin : autre ; suite"),  # rien de traduit : rien ne bouge, pas même la ponctuation
    ("Accès refusé, demain", "Accès refusé, demain"),  # une virgule ne coupe pas une phrase entière
    ("Un texte que nul catalogue ne connaît", "Un texte que nul catalogue ne connaît"),
])
def test_a_finished_sentence_is_translated(tr, said, read):
    assert tr.error("en", said) == read
    assert tr.error("fr", said) == tr.error(None, said) == tr.error("de", said) == said


def test_what_a_user_typed_costs_nothing(tr):
    """La recherche est linéaire : une valeur faite pour égarer une expression régulière ne retient pas le serveur."""
    began = time.perf_counter()
    for text in ("Valeurs refusées : " + " ; ".join("ligne « " * 5 for _ in range(90)), "« " * 1900 + "introuvable", " ; " * 1300, "x" * 10**6, "a : " * 900, "a\n" * 1900, "a ; b, " * 550, "Valeurs refusées : " + "a ou " * 700):
        tr.error("en", text)
    assert time.perf_counter() - began < 1


@pytest.mark.parametrize(("key", "value"), [
    ("{2} et {1}", "{1}"), ("{1}{2} manque", "{1}"), ("{1} : {2}", "{1}: {2}"), ("{1:t} manque", "{1}"), ("{1} manque", "{2} is missing"), ("vide", " "),
])
def test_a_faulty_entry_stops_the_load(key, value):
    with pytest.raises(InvalidDefinition, match="en.yaml"):
        parse_errors({key: value}, source="en.yaml")


def test_a_plugin_that_leaves_takes_its_sentences(tr):
    tr.unload("biblio")
    assert tr.error("en", "Accès refusé") == "Accès refusé"


def test_every_message_of_an_error_is_translated_and_nothing_else(tr):
    detail = {"code": "x", "msg": "Accès refusé", "field": "Accès refusé", "details": [{"field": "a", "msg": "aucune ligne", "type": "t"}, "Accès refusé"]}
    assert localize_detail(tr, "en", detail) == {
        "code": "x", "msg": "Access denied", "field": "Accès refusé", "details": [{"field": "a", "msg": "no row", "type": "t"}, "Accès refusé"],
    }
    assert detail["msg"] == "Accès refusé"  # l'erreur d'origine n'est pas touchée
    assert localize_detail(tr, "en", [{"ok": False, "message": "Accès refusé"}]) == [{"ok": False, "message": "Access denied"}]
    assert localize_detail(tr, "en", "Accès refusé") == "Access denied" and localize_detail(tr, "en", None) is None


def test_a_router_speaks_the_language_of_the_request(tr):
    router = APIRouter(dependencies=[Depends(localized_errors(tr))])

    def closed():
        raise HTTPException(401, "Accès refusé", headers={"WWW-Authenticate": "Bearer"})

    @router.get("/refus")
    async def refuse():
        raise HTTPException(422, {"code": "c", "msg": "aucune ligne"})

    @router.get("/ferme", dependencies=[Depends(closed)])  # le refus d'une autre dépendance (l'identité) aussi
    async def never(): ...

    app = FastAPI()
    app.include_router(router)
    http = TestClient(app)
    assert http.get("/refus", headers={"Accept-Language": "en-GB,en"}).json()["detail"] == {"code": "c", "msg": "no row"}
    assert http.get("/refus", headers={"Accept-Language": "fr"}).json()["detail"]["msg"] == "aucune ligne"
    r = http.get("/ferme", headers={"Accept-Language": "en"})
    assert (r.status_code, r.json()["detail"], r.headers["www-authenticate"]) == (401, "Access denied", "Bearer")


CODE = '''
"""Une docstring que personne ne lit à l'écran."""
CHOIX = {"état": "Brouillon"}

def f(self, a, b):
    """Une autre, avec le nom de la chose."""
    self.log.info("le journal est pour l'opérateur", nom=a)
    if a == "une valeur comparée":
        raise ConfigurationError("le démarrage est refusé")
    problems.append({"field": "x", "msg": "Obligatoire", "type": "missing"})
    raise refuse(f"La {a}{b} du compte " + f"« {a} » {'est fermée' if b else 'manque'}", ("x", "Introuvable", "not_found"))

def g(a):
    return "le compte %s est fermé" % a
'''


def test_the_sentences_are_read_in_the_code():
    assert list(i18n_check.messages_of(CODE)) == [
        "Obligatoire", "La {1} du compte « {2} » {3}", "est fermée", "Introuvable", "le compte %s est fermé",
    ]


def test_the_command_lists_the_sentences_a_module_has_not_translated(tmp_path, capsys):
    from xcore_doctype import cli

    src, home = tmp_path / "src", tmp_path / "biblio"
    src.mkdir()
    (home / "translations" / "errors").mkdir(parents=True)
    (src / "a.py").write_text('raise ValueError("Titre obligatoire")\nraise ValueError("Auteur inconnu")\n', encoding="utf-8")
    (home / "translations" / "errors" / "en.yaml").write_text("Titre obligatoire: Title required\n", encoding="utf-8")
    args = ["i18n", str(home), "--lang", "en", "--errors", str(src)]
    assert cli.main(args) == 1
    assert "2: Auteur inconnu" in capsys.readouterr().out
    assert cli.main([*args, "--stub"]) == 1
    assert capsys.readouterr().out == "Auteur inconnu: Auteur inconnu\n"


# ── Le catalogue du moteur ────────────────────────────────────────

# L'opérateur au terminal ou un défaut de programmation : ces fichiers ne parlent à personne dans le Desk.
OPERATOR = {"cli.py", "features/i18n_check.py", "features/instance/findings.py", "features/instance/manifests.py", "features/instance/snapshot.py", "features/instance/yamledit.py"}


def test_every_sentence_of_the_engine_has_its_english():
    root = Path(i18n_check.__file__).resolve().parents[1]
    sources = [p for p in sorted(root.rglob("*.py")) if not {"platform", "ext", "desk_template"} & set(p.relative_to(root).parts) and str(p.relative_to(root)) not in OPERATOR]
    found = i18n_check.missing_errors(sources, "en", [root / "translations"])
    lost = [f"{path.relative_to(root)}:{line} {text}" for path, lines in found.items() for text, line in lines.items()]
    assert lost == [], f"{len(lost)} phrase(s) sans anglais (src/xcore_doctype/translations/errors/en.yaml), dont {lost[:10]}"
