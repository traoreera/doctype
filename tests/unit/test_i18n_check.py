"""`xcore-doctype i18n` : les textes affichés qu'aucun catalogue ne traduit. Et ce que NOUS livrons est complet dans les deux langues."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import xcore_doctype
from xcore_doctype import cli
from xcore_doctype.features import i18n_check
from xcore_doctype.features.translations import parse_catalog

PACKAGE = Path(xcore_doctype.__file__).parent
SYSTEM, XLICENSE = PACKAGE / "system_plugin_dir", PACKAGE / "platform" / "xlicense"

LIVRE = {
    "schema_version": 1, "name": "Livre", "module": "biblio", "label": "Livre", "description": "Un ouvrage",
    "fields": [
        {"fieldname": "etat", "fieldtype": "Select", "label": "État", "options": ["Neuf", "Usé"]},
        {"fieldname": "editeur", "fieldtype": "Link", "label": "Éditeur", "options": "Maison"},
    ],
    "layout": [{"section": "Détails", "tab": "Fiche", "columns": [["etat", "editeur"]]}],
    "workflow": {"states": [{"name": "En rayon"}], "transitions": [{"action": "Prêter", "from": "En rayon", "to": "En rayon"}]},
}


@pytest.fixture
def biblio(tmp_path):
    home = tmp_path / "biblio"
    for sub in ("doctypes/prets", "extends", "workspaces", "translations"):
        (home / sub).mkdir(parents=True)
    write = lambda rel, raw: (home / rel).write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")  # noqa: E731
    write("doctypes/prets/livre.yaml", LIVRE)
    write("extends/membre.yaml", {"schema_version": 1, "doctype": "Membre", "fields": [{"fieldname": "biblio_carte", "fieldtype": "Text", "label": "Carte"}]})
    write("workspaces/biblio.yaml", {"schema_version": 1, "name": "biblio", "label": "Bibliothèque", "blocks": [{"type": "shortcut", "doctype": "Livre", "label": "Les livres"}]})
    return home, write


def test_it_lists_every_text_the_engine_translates_and_nothing_else(biblio):
    home, _ = biblio
    assert i18n_check.missing([home], "en")[home] == [
        "Livre", "Un ouvrage", "État", "Neuf", "Usé", "Éditeur", "Fiche", "Détails", "En rayon", "Prêter",  # « Maison » est un nom de type
        "Carte", "Bibliothèque", "Les livres",
    ]


def test_a_context_counts_only_for_its_type_and_an_identical_text_can_be_said(biblio):
    home, write = biblio
    write("translations/en.yaml", {"messages": {"Livre": "Book", "Carte": "Carte"}, "context": {"Livre|Neuf": "New", "Autre|Usé": "Worn"}})
    left = i18n_check.missing([home], "en")[home]
    assert not {"Livre", "Carte", "Neuf"} & set(left) and "Usé" in left


def test_the_catalogues_of_the_other_folders_count_like_on_a_host(biblio, tmp_path):
    home, _ = biblio
    other = tmp_path / "socle"
    (other / "translations").mkdir(parents=True)
    (other / "translations" / "en.yaml").write_text("messages: {État: Status}", encoding="utf-8")
    assert "État" not in i18n_check.missing([home, other], "en")[home]
    assert "État" not in i18n_check.missing([home], "en", [other / "translations"])[home]


def test_the_command_says_what_is_missing_and_its_stub_completes_it(biblio, capsys):
    home, _ = biblio
    assert cli.main(["i18n", str(home), "--lang", "en"]) == 1
    assert "13 texte(s) sans traduction en « en »" in capsys.readouterr().out
    assert cli.main(["i18n", str(home), "--lang", "en", "--stub"]) == 1
    catalogue = capsys.readouterr().out
    assert len(parse_catalog(yaml.safe_load(catalogue), source="stub")[0]) == 13
    (home / "translations" / "en.yaml").write_text(catalogue, encoding="utf-8")
    assert cli.main(["i18n", str(home), "--lang", "en"]) == 0
    assert "complet en « en »" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["/nulle/part", "--lang", "en"], [".", "--lang", "english"]])
def test_a_wrong_request_is_refused_with_its_reason(args, capsys):
    assert cli.main(["i18n", *args]) == 2
    assert capsys.readouterr().err.startswith("✖ ")


def test_a_broken_catalogue_is_named(biblio, capsys):
    home, write = biblio
    write("translations/en.yaml", {"messages": {"Livre": ""}})
    assert cli.main(["i18n", str(home), "--lang", "en"]) == 2
    assert "en.yaml" in capsys.readouterr().err


@pytest.mark.parametrize("home", [SYSTEM, XLICENSE], ids=["system", "xlicense"])
def test_what_we_ship_is_whole_in_english(home):
    assert i18n_check.missing([home], "en") == {home: []}


@pytest.mark.parametrize(("home", "codes"), [
    (XLICENSE, {"trial", "active", "suspended", "expired", "revoked", "month", "year", "once", "free", "paid", "granted"}),
    (SYSTEM, {"fr", "en", "daily", "weekly", "monthly", "sending", "sent", "failed"}),
], ids=["xlicense", "system"])
def test_the_codes_they_store_are_read_in_french(home, codes):
    """Leurs écrans sont en français, leurs options des codes anglais : « trial » s'affichait tel quel dans « Ma licence »."""
    assert not codes & set(i18n_check.missing([home], "fr")[home])
