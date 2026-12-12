"""The release version lives in VERSION and must match every package manifest."""

import importlib.util
import tomllib
from pathlib import Path

import pytest

import ymer

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("ymer_version", ROOT / "scripts" / "version.py")
version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(version)


def test_manifests_match_version_file():
    assert version.check(tag=None) == 0


def test_package_reports_pep440_form():
    assert ymer.__version__ == version.pep440(version.read_version())


def test_tag_must_match():
    assert version.check(tag=f"v{version.read_version()}") == 0
    assert version.check(tag="v0.0.0") == 1


@pytest.mark.parametrize(
    ("semver", "py", "pre"),
    [
        ("1.2.3", "1.2.3", False),
        ("0.1.0-alpha.2", "0.1.0a2", True),
        ("0.1.0-beta.1", "0.1.0b1", True),
        ("1.0.0-rc.3", "1.0.0rc3", True),
    ],
)
def test_pep440_conversion(semver, py, pre):
    assert version.pep440(semver) == py
    assert version.is_prerelease(semver) is pre


@pytest.mark.parametrize(
    ("semver", "msi"),
    [
        ("0.1.0-alpha.1", "0.1.101"),
        ("0.1.0-beta.1", "0.1.201"),
        ("0.1.0-rc.2", "0.1.302"),
        ("0.1.0", "0.1.900"),
        ("0.1.1-beta.1", "0.1.1201"),
        ("2.3.4", "2.3.4900"),
    ],
)
def test_msi_versions_sort_in_release_order(semver, msi):
    assert version.msi(semver) == msi


def test_msi_rejects_versions_that_do_not_fit():
    with pytest.raises(SystemExit):
        version.msi("256.0.0")
    with pytest.raises(SystemExit):
        version.msi("1.0.66-beta.1")


def test_android_version_codes_grow_with_each_release():
    order = [
        "0.1.0-alpha.1",
        "0.1.0-beta.3",
        "0.1.0-rc.1",
        "0.1.0",
        "0.1.1-beta.1",
        "0.2.0",
        "1.0.0",
        "2.3.4",
    ]
    codes = [version.android_code(v) for v in order]
    assert codes == sorted(codes) and len(set(codes)) == len(codes)
    assert version.android_code("0.1.0-beta.3") == 100203
    assert version.android_code("2.3.4") == 20304900
    with pytest.raises(SystemExit):
        version.android_code("1.100.0")


@pytest.mark.parametrize("bad", ["1.2", "v1.2.3", "1.2.3-beta", "1.2.3-dev.1"])
def test_rejects_unsupported_versions(bad):
    with pytest.raises(SystemExit):
        version.parse(bad)


def _copy_tree(tmp_path, monkeypatch):
    """Point version.py at a copy of every file it reads or writes."""
    paths = {
        "VERSION_FILE": "VERSION",
        "PYPROJECT": "backend/pyproject.toml",
        "PY_LOCK": "backend/uv.lock",
        "PY_INIT": "backend/ymer/__init__.py",
        "CARGO_TOML": "desktop/src-tauri/Cargo.toml",
        "CARGO_LOCK": "desktop/src-tauri/Cargo.lock",
        "TAURI_CONF": "desktop/src-tauri/tauri.conf.json",
        "ANDROID_CONF": "desktop/src-tauri/tauri.android.conf.json",
        "IOS_CONF": "desktop/src-tauri/tauri.ios.conf.json",
    }
    rel = list(paths.values())
    for package in version.NPM_PACKAGES:
        rel += [f"{package}/package.json", f"{package}/package-lock.json"]
    for r in rel:
        dest = tmp_path / r
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / r).read_bytes())
    monkeypatch.setattr(version, "ROOT", tmp_path)
    for name, r in paths.items():
        monkeypatch.setattr(version, name, tmp_path / r)


def test_set_writes_every_manifest(tmp_path, monkeypatch):
    import json

    _copy_tree(tmp_path, monkeypatch)
    assert version.set_version("0.2.0-rc.1") == 0
    assert version.check(None) == 0
    android = json.loads(version.ANDROID_CONF.read_text())
    assert android["bundle"]["android"]["versionCode"] == version.android_code("0.2.0-rc.1")
    ios = json.loads(version.IOS_CONF.read_text())
    assert ios["bundle"]["iOS"]["bundleVersion"] == version.msi("0.2.0-rc.1")


def test_set_with_an_unsupported_version_changes_nothing(tmp_path, monkeypatch):
    _copy_tree(tmp_path, monkeypatch)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(SystemExit):
        version.set_version("1.100.0")
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_setting_the_current_version_rewrites_nothing(tmp_path, monkeypatch):
    """A bump may only change version lines. A manifest laid out differently from how
    `set` writes JSON would be reformatted by the next bump, in lines that have
    nothing to do with the version."""
    _copy_tree(tmp_path, monkeypatch)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert version.set_version(version.read_version()) == 0
    after = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert [str(p.relative_to(tmp_path)) for p in before if after[p] != before[p]] == []


def test_python_version_bump_preserves_dependency_graph(tmp_path, monkeypatch):
    _copy_tree(tmp_path, monkeypatch)
    before = tomllib.loads(version.PY_LOCK.read_text())
    assert version.set_version("0.2.0-rc.1") == 0
    after = tomllib.loads(version.PY_LOCK.read_text())
    version._locked_project(before)["version"] = "0.2.0rc1"
    assert after == before


def test_stale_python_lock_rejects_bump_before_writes(tmp_path, monkeypatch):
    _copy_tree(tmp_path, monkeypatch)
    original = version.PY_LOCK.read_text()
    entry = version.PY_LOCK_RE.search(original)
    assert entry is not None
    version.PY_LOCK.write_text(original[: entry.start(1)] + "0.0.0" + original[entry.end(1) :])
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(SystemExit, match="manifest/lock version mismatch"):
        version.set_version("0.2.0-rc.1")
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
