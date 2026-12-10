"""Budget de taille des modules (process/architecture.md §3) : un `.py` du moteur ne dépasse pas 800 lignes.

Comme les autres garde-fous du projet, la limite s'applique par un TEST, pas par convention : un nouveau module trop
gros est refusé comme un test rouge. La liste blanche (`WHITELIST`) est FERMÉE : on n'y ajoute qu'en déplaçant un fichier
déjà au-dessus de la limite (migration), jamais pour du code nouveau — chaque entrée porte la raison et le découpage
prévu (§4 du document), et sort dans le commit qui découpe le fichier.
"""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "xcore_doctype"

LIMIT = 800

# Chemins RÉELS (relatifs à src/xcore_doctype/) des fichiers déjà au-dessus de la limite avant la migration
# (architecture.md §4) : la ligne sort quand le fichier est découpé. Un shim à l'ancien emplacement ne compte pas.
WHITELIST: dict[str, str] = {
    "document/service.py": "découpe document/ (service, lifecycle, hooks_exec, links, children, trash, single_tree)",
    "store/query.py": "découpe store/query/ (builder, filters, aggregates, scope)",
    "core/schema.py": "découpe core/schema/ (fields, permissions_def, doctype_def, workflow_def, validators)",
    "core/registry.py": "découpe core/registry/ (catalog, channels)",
    "plugin.py": "sortie des @action vers api/actions/ ; plugin.py réduit au wiring",
    "features/overrides.py": "découpe features/overrides/ (form, list, workflow, store)",
    "features/printing/printing.py": "découpe features/printing/ (blocks, render, templates)",
}


def _lines(path: Path) -> int:
    return sum(1 for _ in path.open(encoding="utf-8"))


# `platform/` et `ext/` sont des plugins de la plateforme synchronisés depuis vendor/ (scripts/sync_vendor.py) :
# leur taille appartient à leur dépôt, pas à ce budget.
EXEMPT_DIRS = {"platform", "ext"}


def test_no_module_exceeds_the_line_limit():
    offenders = sorted(
        f"{p.relative_to(SRC)} ({n} lignes)"
        for p in SRC.rglob("*.py")
        if p.relative_to(SRC).parts[0] not in EXEMPT_DIRS
        and (n := _lines(p)) > LIMIT
        and str(p.relative_to(SRC)) not in WHITELIST
    )
    assert not offenders, "module(s) au-dessus de 800 lignes hors liste blanche : " + ", ".join(offenders)


def test_the_whitelist_only_shrinks():
    """Une entrée dont le fichier réel est découpé ou disparu doit sortir de la liste."""
    stale = sorted(
        name for name in WHITELIST if not (SRC / name).exists() or _lines(SRC / name) <= LIMIT
    )
    assert not stale, "liste blanche à nettoyer (fichier découpé ou disparu) : " + ", ".join(stale)
