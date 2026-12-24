"""La dernière étape de la publication (`.github/workflows/publish.yml`) : la release GitHub qui porte les fichiers publiés.

Elle tourne APRÈS PyPI, où une version ne se republie pas : un échec ici laisse une publication faite et un workflow rouge. Or
créer la release à la main sur GitHub pose le tag et déclenche le workflow (la v0.8.0 a été lancée ainsi), et `gh release create`
refuse une release qui existe. Ces tests lancent le script de l'étape contre un faux `gh`.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
import yaml

from tests.conftest import ROOT

WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"
FILES = ("xcore_doctype-9.9.9-py3-none-any.whl", "xcore_doctype-9.9.9.tar.gz")

# Un `gh` qui note chaque appel et ne répond « la release existe » que si on le lui a dit.
FAKE_GH = """#!/bin/bash
printf '%s\\n' "$*" >> "$GH_CALLS"
if [ "$1 $2" = "release view" ]; then [ -n "$RELEASE_EXISTS" ]; exit $?; fi
exit 0
"""


def release_script() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["release"]["steps"]
    [script] = [step["run"] for step in steps if "run" in step]
    return script


def run(tmp_path, *, exists: bool) -> list[str]:
    """Les appels à `gh` que fait l'étape, dans l'ordre, selon que la release du tag existe ou non."""
    if shutil.which("bash") is None:
        pytest.skip("bash absent : le script de l'étape ne se lance pas ici")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text(FAKE_GH, encoding="utf-8")
    (tools / "gh").chmod(0o755)
    (tmp_path / "dist").mkdir()
    for name in FILES:
        (tmp_path / "dist" / name).write_bytes(b"x")
    calls = tmp_path / "calls"
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "GH_CALLS": str(calls), "RELEASE_EXISTS": "1" if exists else "",
        "GITHUB_REF_NAME": "v9.9.9", "GITHUB_REPOSITORY": "someone/doctype",
    }
    # Comme GitHub Actions lance un `run:` : le premier échec arrête l'étape.
    done = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", release_script()], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return calls.read_text(encoding="utf-8").splitlines()


def test_a_release_made_by_hand_receives_the_files(tmp_path):
    view, *rest = run(tmp_path, exists=True)
    assert view.startswith("release view v9.9.9 ")
    [upload] = rest  # ni création (elle échouerait), ni second envoi
    assert upload.startswith("release upload v9.9.9 ") and "--clobber" in upload  # `--clobber` : un job relancé remplace, il n'échoue pas
    assert all(f"dist/{name}" in upload for name in FILES)
    assert "--repo someone/doctype" in upload


def test_without_a_release_the_workflow_creates_it_with_the_files(tmp_path):
    view, *rest = run(tmp_path, exists=False)
    assert view.startswith("release view v9.9.9 ")
    [create] = rest
    assert create.startswith("release create v9.9.9 ") and all(f"dist/{name}" in create for name in FILES)
    assert "--title xcore-doctype v9.9.9" in create and "--generate-notes" in create and "--repo someone/doctype" in create


def test_the_release_comes_after_pypi_and_carries_the_built_files():
    """Les fichiers de la release sont ceux que PyPI a reçus (le même artefact), et elle ne se fait qu'une fois PyPI servi."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    assert set(jobs["release"]["needs"]) == {"build", "pypi"}
    fetched = [step["with"] for step in jobs["release"]["steps"] if "download-artifact" in step.get("uses", "")]
    assert fetched == [{"name": "dist", "path": "dist/"}]
    assert fetched == [step["with"] for step in jobs["pypi"]["steps"] if "download-artifact" in step.get("uses", "")]
