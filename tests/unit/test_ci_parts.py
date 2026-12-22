"""La suite se lance en parts (`--part 2/4`, tests/conftest.py) : la CI en lance quatre en parallèle.

Ce que ces tests défendent : aucun fichier de test n'échappe aux parts ni ne tourne deux fois ; une part mal écrite s'arrête au lieu de passer au vert
sans rien lancer ; et le workflow lance bien TOUTES les parts de la répartition qu'il annonce.
"""

from __future__ import annotations

import re
import subprocess
import sys

import pytest
import yaml

from tests.conftest import ROOT, part_spec, split_files

# Chaque fichier de test, avec un poids qui ressemble à son nombre de tests (le vrai n'est connu qu'à la collecte).
FILES = {path: path.read_text(encoding="utf-8").count("def test_") or 1 for path in sorted((ROOT / "tests").rglob("test_*.py"))}


@pytest.mark.parametrize("total", [1, 2, 4, 7])
def test_every_file_is_in_exactly_one_part(total):
    parts = split_files(FILES, total)
    assert len(parts) == total and sorted(f for part in parts for f in part) == list(FILES)
    assert split_files(dict(reversed(FILES.items())), total) == parts  # la même répartition sur chaque machine, quel que soit l'ordre de collecte


def test_a_slow_folder_is_spread_over_all_parts():
    """L'intégration démarre un hôte par test : groupée, elle ferait une part deux fois plus longue que les autres."""
    slow = {f: n for f, n in FILES.items() if f.parent.name == "integration"}
    loads = [sum(slow.get(f, 0) for f in part) for part in split_files(FILES, 4)]
    assert max(loads) - min(loads) <= max(slow.values()) and min(loads) > sum(slow.values()) / 6


@pytest.mark.parametrize("spec", ["0/4", "5/4", "2", "a/b", "1/0", "2/4/1", ""])
def test_a_part_that_does_not_exist_is_refused(spec):
    with pytest.raises(pytest.UsageError):
        part_spec(spec)
    assert part_spec("2/4") == (2, 4)


def test_pytest_runs_only_its_part_and_refuses_a_wrong_one():
    def collected(*args):
        out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "tests/unit/xflow", *args],
                             cwd=ROOT, capture_output=True, text=True)
        return out.returncode, {line.split("::")[0] for line in out.stdout.splitlines() if "::" in line}

    _, everything = collected()
    seen = [collected("--part", f"{i}/3")[1] for i in (1, 2, 3)]
    assert all(seen) and set().union(*seen) == everything and sum(map(len, seen)) == len(everything)
    assert collected("--part", "4/3")[0] != 0


def test_the_workflow_runs_every_part_it_announces():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["test"]
    parts = job["strategy"]["matrix"]["part"]
    (total,) = set(re.findall(r"PART=\$\{\{ matrix\.part \}\}/(\d+)", "\n".join(step.get("run", "") for step in job["steps"])))
    assert parts == list(range(1, int(total) + 1))
    assert job["strategy"]["fail-fast"] is False  # une part rouge ne doit pas cacher les autres
    # Ce que les parts sautent a son propre job : sinon plus personne ne le lance.
    assert job["env"]["XCORE_DOCTYPE_SKIP_E2E"] == "1" and "tests/e2e" in str(ci["jobs"]["browser"]["steps"])
    assert job["env"]["XCORE_DOCTYPE_SKIP_DELIVERY"] == "1" and "tests/delivery" in str(ci["jobs"]["wheel"]["steps"])


def test_the_real_auth_module_is_the_pinned_one_when_no_working_copy_exists():
    """La CI n'a pas `app/auth` : elle doit démarrer le sous-module, sinon les tests du vrai xauth sautent tous et l'épingle n'est éprouvée par personne."""
    from tests.support import XAUTH_DIR

    work, pinned = ROOT / "app" / "auth", ROOT / "vendor" / "auth"
    if (work / "plugin.yaml").is_file():
        assert XAUTH_DIR == work  # le poste de développement : ce qu'on y fait tourner
    elif (pinned / "plugin.yaml").is_file():
        assert XAUTH_DIR == pinned
    else:
        pytest.skip("ni app/auth ni le sous-module vendor/auth")
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    for job in ("test", "browser"):  # le sous-module doit être récupéré là où ces tests tournent
        assert any(step.get("with", {}).get("submodules") == "recursive" for step in steps[job]["steps"]), job
