"""La borne d'xcore de la pile (process/doctype.md D32) : une seule, sur chaque manifeste que le paquet livre ou que les tests chargent.

xcore compare `framework_version` à SON `__version__` (2.11.0 dans le paquet 2.11.2) et ignore un plugin dont la borne ne passe pas :
une borne fausse ne lève rien, le plugin manque simplement. D'où un test qui lit chaque manifeste, et qui juge la borne avec le
comparateur même d'xcore.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import xcore
import yaml
from xcore.kernel.api.versioning import check_compatibility

from xcore_doctype import platform_plugins_dir, plugin_dir, system_plugin_dir

ROOT = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location("xdt_sync_vendor", ROOT / "scripts" / "sync_vendor.py")
assert _spec is not None and _spec.loader is not None
sync_vendor = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sync_vendor  # un @dataclass lit son module dans sys.modules
_spec.loader.exec_module(sync_vendor)
BOUND = sync_vendor.FRAMEWORK_VERSION


def _manifests() -> list[Path]:
    platform = sorted(platform_plugins_dir().glob("*/plugin.yaml"))
    assert platform, "plateforme absente : lancez python scripts/sync_vendor.py (après git submodule update --init)"
    support = sorted((ROOT / "tests" / "support").glob("**/plugin.yaml"))
    return [plugin_dir() / "plugin.yaml", system_plugin_dir() / "plugin.yaml", *platform, *support, ROOT / "examples" / "biblio" / "plugin.yaml"]


@pytest.mark.parametrize("manifest", _manifests(), ids=lambda p: str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else p.name)
def test_every_manifest_carries_the_stack_bound(manifest):
    assert yaml.safe_load(manifest.read_text(encoding="utf-8")).get("framework_version") == BOUND


def test_the_bound_admits_the_installed_xcore_and_nothing_outside_2_11_to_3():
    assert check_compatibility(BOUND, xcore.__version__), xcore.__version__
    assert check_compatibility(BOUND, "2.11.0") and check_compatibility(BOUND, "2.99.0")
    assert not check_compatibility(BOUND, "2.9.1") and not check_compatibility(BOUND, "2.10.0")
    assert not check_compatibility(BOUND, "3.0.0")


@pytest.mark.parametrize("upstream, expected", [
    ('name: x\nversion: 1.0.0\nframework_version: ">=2.0"\nentry_point: src/main.py\n',
     'name: x\nversion: 1.0.0\nframework_version: "{b}"\nentry_point: src/main.py\n'),
    ('name: x\nversion: 1.0.0\nentry_point: src/main.py\n',  # xpulse : aucune borne à l'amont
     'name: x\nversion: 1.0.0\nframework_version: "{b}"\nentry_point: src/main.py\n'),
])
def test_sync_vendor_replaces_or_adds_the_bound(tmp_path, upstream, expected):
    manifest = tmp_path / "plugin.yaml"
    manifest.write_text(upstream, encoding="utf-8")
    sync_vendor.pin_framework_version(manifest)
    assert manifest.read_text(encoding="utf-8") == expected.format(b=BOUND)


def test_sync_vendor_refuses_a_manifest_it_cannot_read(tmp_path):
    manifest = tmp_path / "plugin.yaml"
    manifest.write_text("name: x\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        sync_vendor.pin_framework_version(manifest)
