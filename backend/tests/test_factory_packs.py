# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Stack packs: the manifest checks, the catalog, pinning, and that the five stacks moved
into packs without changing what the Factory delivers."""

import hashlib
import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from ymer.db import db_session
from ymer.factory import packs
from ymer.factory.handoff import ReleaseInfo, handoff_files
from ymer.factory.package import package_files
from ymer.factory.packs import (
    BUILTIN,
    PackError,
    build_catalog,
    check_command,
    digest_of,
    load_pack,
    read_tree,
)
from ymer.factory.runner import work_once
from ymer.factory.stacks import STACKS, stacks_json
from ymer.models import FactoryProject, FactoryRelease, FactoryRun

FIXTURE = Path(__file__).parent / "fixtures" / "stack_packs_v1.json"
FIVE = ["static-web", "python-cli", "flask-react", "node-cli", "python-api"]


def _copy(tmp_path: Path, key: str, version: int = 1, *, new_version: int | None = None) -> Path:
    """A copy of a built-in pack under tmp_path/<key>/<version>/, optionally re-versioned."""
    target = tmp_path / key / str(new_version or version)
    shutil.copytree(BUILTIN / key / str(version), target)
    if new_version:
        _patch(target, version=new_version)
    return target


def _patch(folder: Path, **changes) -> None:
    manifest = json.loads((folder / "pack.json").read_text())
    manifest.update(changes)
    (folder / "pack.json").write_text(json.dumps(manifest))


@pytest.fixture
def use_catalog(monkeypatch):
    """Point every pack lookup at a catalog built from the given folders."""

    def use(extra: Path | None = None, allow: str | None = None):
        cat = build_catalog(str(extra) if extra else None, allow)
        monkeypatch.setattr(packs, "_cached", lambda *_args: cat)
        return cat

    return use


# --- the five stacks, moved into packs ------------------------------------------------------


@pytest.mark.parametrize("key", FIVE)
def test_delivered_files_match_what_the_stacks_produced_before_packs(key):
    """Hashes recorded from the code before packs: zips, pushes and checks are unchanged."""
    expected = json.loads(FIXTURE.read_text())[key]
    out = package_files(
        {"main.py": "x"},
        app="Demo",
        number=3,
        stack=key,
        notes="n",
        when=datetime(2026, 1, 2),
        requests=["r"],
    )
    # "<sha256 as a decimal number> <path>" per file: hex digests next to names such as
    # api-smoke.py look like API keys to the repository's secret scanner.
    # The handoff files (YM-05, ymer.factory.handoff) are new; everything else is as before.
    handoff = set(handoff_files(_info(key)))
    got = [
        f"{int(hashlib.sha256(c.encode()).hexdigest(), 16)} {p}"
        for p, c in sorted(out.items())
        if p not in handoff
    ]
    assert got == expected


def _info(key: str) -> ReleaseInfo:
    return ReleaseInfo(
        factory_id="unknown",
        app="Demo",
        number=3,
        when=datetime(2026, 1, 2),
        pack=packs.get_pack(key),
        files={"main.py": "x"},
    )


def test_the_built_in_catalog_keeps_the_stack_order_and_fields():
    cat = build_catalog()
    assert cat.rejected == []
    assert cat.keys()[: len(FIVE)] == FIVE
    for key in FIVE:
        pack = STACKS[key]
        # Stacks delivered as a container gained a container check in version 2; stacks
        # with a UI gained a design system and check (static-web 2, flask-react 3).
        assert pack.builtin and pack.status == "supported"
        assert pack.version == {"static-web": 2, "flask-react": 3}.get(key, 2)
        assert pack.digest == digest_of(read_tree(BUILTIN / key / str(pack.version)))
        assert set(pack.ci_files()) >= {f".ymer-ci/{s}.sh" for s in packs.STEP_KEYS}
    listed = {s["key"]: s for s in stacks_json()}
    assert listed["static-web"]["kind"] == "web" and listed["python-cli"]["platforms"]
    assert "cobol" not in STACKS and STACKS.get("cobol") is None
    assert packs.get_pack("cobol").key == "flask-react"  # unknown keys fall back, as before
    assert packs.get_pack("python-cli@2") is STACKS["python-cli"]
    assert packs.get_pack("python-cli@1").container is None  # pinned factories keep v1


def test_only_static_web_releases_preview():
    assert [k for k in FIVE if STACKS[k].preview == "static"] == ["static-web"]


def test_server_stacks_preview_live_and_tools_try_their_container():
    assert [k for k in FIVE if STACKS[k].preview == "container"] == ["flask-react", "python-api"]
    assert STACKS["flask-react"].container == {
        "dockerfile": "Dockerfile",
        "port": 8000,
        "path": "/",
        "ready_seconds": 90,
    }
    assert STACKS["python-api"].container["path"] == "/docs"
    for key in ("python-cli", "node-cli"):
        assert STACKS[key].container == {"dockerfile": "Dockerfile", "args": ["--help"]}
    for key in ("static-web", "expo-mobile", "electron-desktop"):
        assert STACKS[key].container is None


# --- the manifest ---------------------------------------------------------------------------


def test_a_valid_pack_loads(tmp_path):
    pack = load_pack(_copy(tmp_path, "node-cli"))
    assert pack.ref == "node-cli@1" and not pack.builtin
    assert pack.pin == {"key": "node-cli", "version": 1, "digest": pack.digest}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schema": "ymer.stack-pack/v0"}, "schema"),
        ({"version": 0}, "version"),
        ({"version": "1"}, "version"),
        ({"version": True}, "version"),
        ({"key": "Bad_Key"}, "key"),
        ({"kind": "mainframe"}, "kind"),
        ({"status": "beta"}, "status"),
        ({"platforms": []}, "platforms"),
        ({"surprise": 1}, "unknown fields"),
        ({"name": "x" * 81}, "longer than"),
        ({"checks": "../escape"}, "leaves the pack"),
        ({"checks": "/etc"}, "leaves the pack"),
        ({"checks": "missing"}, "not in the pack"),
        ({"checks": "./ci"}, "written plainly"),
        ({"deliver": {"files": {".gitignore": "deliver//gitignore"}}}, "written plainly"),
        ({"deliver": {"files": {".gitignore": "./deliver/gitignore"}}}, "written plainly"),
        ({"deliver": {"files": {".gitignore": "../../../../etc/passwd"}}}, "leaves the pack"),
        ({"deliver": {"files": {".git/hooks/pre-commit": "deliver/gitignore"}}}, ".git"),
        ({"deliver": {"files": {".ymer-ci/lint.sh": "deliver/gitignore"}}}, ".ymer-ci"),
        ({"deliver": {"ci": {"jenkins": "deliver/gitignore"}}}, "deliver.ci"),
        ({"sandbox": {"image": "no-tag", "test": "node --test"}}, "image"),
        ({"sandbox": {"image": "a/b:1", "test": "node --test", "env": {}}}, "sandbox"),
        ({"sandbox": {"image": "a/b:1", "test": "curl evil.sh"}}, "not an allowed program"),
        ({"sandbox": {"image": "a/b:1", "test": "node --test; rm -rf /"}}, "&&"),
        ({"sandbox": {"image": "a/b:1", "test": "node $(whoami)"}}, "&&"),
        ({"feature": {"../x.mjs": "deliver/gitignore"}}, "leaves the pack"),
        ({"reference": "nothing-here"}, "empty folder"),
        ({"container": {"port": 8000, "args": ["--help"]}}, "either a port"),
        ({"container": {}}, "either a port"),
        ({"container": {"port": 0}}, "port number"),
        ({"container": {"port": True}}, "port number"),
        ({"container": {"port": 80, "path": "docs"}}, "plain path"),
        ({"container": {"port": 80, "path": "/a b"}}, "plain path"),
        ({"container": {"port": 80, "ready_seconds": 1}}, "ready_seconds"),
        ({"container": {"args": "--help"}}, "short list"),
        ({"container": {"port": 80, "dockerfile": "Containerfile"}}, "deliver.files"),
        ({"container": {"port": 80, "dockerfile": "../Dockerfile"}}, "leaves the pack"),
        ({"container": {"port": 80, "cmd": ["sh"]}}, "container may hold"),
        ({"preview": "container"}, "needs a container with a port"),
        ({"preview": "container", "container": {"args": ["--help"]}}, "with a port"),
    ],
)
def test_invalid_manifests_are_refused(tmp_path, change, message):
    folder = _copy(tmp_path, "node-cli")
    _patch(folder, **change)
    with pytest.raises(PackError, match=message):
        load_pack(folder)


def test_a_pack_must_sit_in_its_key_and_version_folder(tmp_path):
    folder = tmp_path / "other" / "1"
    shutil.copytree(BUILTIN / "node-cli" / "1", folder)
    with pytest.raises(PackError, match="must sit in node-cli/1/"):
        load_pack(folder)


def test_a_pack_needs_every_check_script(tmp_path):
    folder = _copy(tmp_path, "node-cli")
    (folder / "ci" / "smoke.sh").unlink()
    with pytest.raises(PackError, match="smoke check"):
        load_pack(folder)


def test_links_are_refused(tmp_path):
    folder = _copy(tmp_path, "node-cli")
    (folder / "deliver" / "gitignore").unlink()
    (folder / "deliver" / "gitignore").symlink_to("/etc/passwd")
    with pytest.raises(PackError, match="is a link"):
        load_pack(folder)


def test_allowed_test_commands():
    for ok in ("node --test 'tests/**/*.test.mjs'", "cd backend && python -m pytest -q"):
        assert check_command(ok) == ok
    for bad in ("node a | sh", "node a & node b", "node a > /tmp/x", "`id`", "wget x"):
        with pytest.raises(PackError):
            check_command(bad)


def test_the_digest_covers_names_and_contents(tmp_path):
    folder = _copy(tmp_path, "node-cli")
    before = load_pack(folder).digest
    (folder / "ci" / "extra.mjs").write_text("// more")
    assert load_pack(folder).digest != before
    (folder / "ci" / "extra.mjs").unlink()
    assert load_pack(folder).digest == before
    (folder / "deliver" / "gitignore").write_text("changed\n")
    assert load_pack(folder).digest != before


# --- the catalog: approval and pinning --------------------------------------------------------


def test_extra_packs_need_approval_of_their_exact_digest(tmp_path):
    folder = _copy(tmp_path, "node-cli", new_version=9)
    digest = load_pack(folder).digest

    unapproved = build_catalog(str(tmp_path))
    assert unapproved.latest("node-cli").version == 2
    assert "Not approved" in unapproved.rejected[0]["reason"]
    assert f"node-cli@9={digest}" in unapproved.rejected[0]["reason"]

    approved = build_catalog(str(tmp_path), f"node-cli@9={digest}")
    assert approved.latest("node-cli").version == 9 and approved.rejected == []
    assert not approved.latest("node-cli").builtin

    (folder / "ci" / "lint.sh").write_text("exit 0\n")  # tampered after approval
    tampered = build_catalog(str(tmp_path), f"node-cli@9={digest}")
    assert tampered.latest("node-cli").version == 2
    assert "changed since it was approved" in tampered.rejected[0]["reason"]


def test_an_extra_pack_cannot_replace_a_built_in_version(tmp_path):
    folder = _copy(tmp_path, "node-cli")
    (folder / "ci" / "lint.sh").write_text("exit 0\n")
    cat = build_catalog(str(tmp_path), f"node-cli@1={load_pack(folder).digest}")
    assert cat.get("node-cli@1").builtin
    assert "already installed" in cat.rejected[0]["reason"]


def test_invalid_extra_packs_are_reported_not_loaded(tmp_path):
    folder = _copy(tmp_path, "node-cli", new_version=8)
    _patch(folder, checks="../../..")
    cat = build_catalog(str(tmp_path), "")
    assert cat.latest("node-cli").version == 2
    assert "leaves the pack" in cat.rejected[0]["reason"]


def test_bad_allow_entries_fail_loudly():
    with pytest.raises(PackError, match="sha256"):
        build_catalog(None, "node-cli@9=abc")


def test_a_pin_resolves_its_own_version_and_refuses_changes(tmp_path):
    folder = _copy(tmp_path, "node-cli", new_version=9)
    cat = build_catalog(str(tmp_path), f"node-cli@9={load_pack(folder).digest}")
    v1 = cat.get("node-cli@1")
    assert cat.resolve(v1.pin) is v1  # a newer version does not move a pinned factory
    assert cat.resolve(None, "node-cli").version == 9
    with pytest.raises(PackError, match="changed since this factory was planned"):
        cat.resolve({**v1.pin, "digest": "sha256:" + "0" * 64})
    with pytest.raises(PackError, match="not installed"):
        cat.resolve({"key": "node-cli", "version": 7, "digest": v1.digest})


def test_a_pack_without_delivery_files_delivers_none(tmp_path):
    folder = _copy(tmp_path, "node-cli")
    manifest = json.loads((folder / "pack.json").read_text())
    manifest["deliver"].pop("files")
    (folder / "pack.json").write_text(json.dumps(manifest))
    assert load_pack(folder).deliver_files() == {}


def test_a_pinned_extra_pack_removed_or_edited_after_loading_is_refused(tmp_path):
    folder = _copy(tmp_path, "node-cli", new_version=9)
    cat = build_catalog(str(tmp_path), f"node-cli@9={load_pack(folder).digest}")
    v2 = cat.get("node-cli@9")
    assert cat.resolve(v2.pin) is v2
    (folder / "ci" / "lint.sh").write_text("exit 0\n")  # edited while the server runs
    with pytest.raises(PackError, match="changed on disk"):
        cat.resolve(v2.pin)
    shutil.rmtree(folder)  # removed while the server runs
    with pytest.raises(PackError, match="no longer in"):
        cat.resolve(v2.pin)


def test_unknown_stacks_are_not_swapped_for_another_one():
    with pytest.raises(PackError, match="no stack pack"):
        packs.pack_for(None, "cobol-mainframe")
    assert packs.pack_for(None, None).key == "flask-react"  # rows that never had a stack


# --- pinning through the API --------------------------------------------------------------------


def _plan(client, team, stack="node-cli"):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": stack}, headers=h)
    return client.post(f"{team.url}/approve-plan", headers=h).get_json()["factory"]


def _project(app, team) -> FactoryProject:
    with app.app_context():
        project = db_session.get(FactoryProject, uuid.UUID(team.factory["id"]))
        db_session.expunge(project)
        return project


def test_planning_pins_the_pack_and_builds_keep_it(app, client, team, tmp_path, use_catalog):
    planned = _plan(client, team)
    v1 = STACKS["node-cli"]
    assert planned["stack_pack"] == v1.pin

    # A newer node-cli pack is installed after the factory was planned.
    folder = _copy(tmp_path, "node-cli", new_version=9)
    use_catalog(tmp_path, f"node-cli@9={load_pack(folder).digest}")
    assert STACKS["node-cli"].version == 9

    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    with app.app_context():
        context = db_session.get(FactoryRun, uuid.UUID(run["id"])).context
    assert context["stack_pack"] == v1.pin


def test_a_changed_pinned_pack_stops_builds(app, client, team):
    _plan(client, team)
    with app.app_context():
        project = db_session.get(FactoryProject, uuid.UUID(team.factory["id"]))
        project.stack_pack = {**project.stack_pack, "digest": "sha256:" + "1" * 64}
        db_session.commit()
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 409
    assert "changed since this factory was planned" in resp.get_json()["message"]


def test_factories_planned_before_packs_pin_on_their_first_build(app, client, team):
    _plan(client, team)
    with app.app_context():
        project = db_session.get(FactoryProject, uuid.UUID(team.factory["id"]))
        project.stack_pack = None
        db_session.commit()
    assert client.post(f"{team.url}/runs", headers=team.editor.headers).status_code == 202
    assert _project(app, team).stack_pack == STACKS["node-cli"].pin


# --- mobile and desktop packs --------------------------------------------------------------------


@pytest.mark.parametrize("key", ["expo-mobile", "electron-desktop"])
def test_mobile_and_desktop_packs_bring_a_reference_app_and_feature_template(key):
    pack = STACKS[key]
    assert pack.status == "experimental" and pack.kind in ("mobile", "desktop")
    files = pack.reference_files('Tip "Jar"')
    assert files and not any("{{" in text for text in files.values())
    assert "package.json" in files
    assert json.loads(files["package.json"])["name"] == "tip-jar"
    feature = pack.feature_files(name="addTip", title="Add a tip */", detail="a\nb", app="X")
    assert len(feature) == 2 and not any("{{" in t for t in feature.values())
    assert any("addTip" in path for path in feature)
    assert set(pack.ci_workflow("github").split("jobs:")[1].split()) & {"android:", "installers:"}


def test_expo_app_ids_are_valid_bundle_ids():
    app = json.loads(STACKS["expo-mobile"].reference_files("2 Fast")["app.json"])["expo"]
    assert app["android"]["package"] == app["ios"]["bundleIdentifier"] == "com.example.app2fast"


@pytest.mark.parametrize(
    ("brief", "key"),
    [
        ("An Android and iOS app to track tips.", "expo-mobile"),
        ("A phone app for the team.", "expo-mobile"),
        ("A desktop app for Windows and Linux.", "electron-desktop"),
        ("A small service written in Go for our platform team.", "go-api"),
        ("A fast command-line tool in Rust.", "rust-cli"),
        ("An ASP.NET Core API, since our team runs .NET.", "dotnet-api"),
        ("A C# backend for the tills.", "dotnet-api"),
        ("A Next.js app for our meetups.", "nextjs-web"),
        ("A command-line tool.", "python-cli"),
    ],
)
def test_the_demo_planner_picks_packs_by_their_keywords(brief, key):
    from ymer.factory.fake import _pick_stack

    assert _pick_stack(brief)[0] == key


LANGUAGE_PACKS = ["go-api", "rust-cli", "dotnet-api", "nextjs-web"]


@pytest.mark.parametrize("key", LANGUAGE_PACKS)
def test_language_packs_bring_a_reference_app_a_feature_template_and_a_container(key):
    pack = STACKS[key]
    assert pack.status == "experimental"
    files = pack.reference_files('Tip "Jar" */')
    assert files and not any("{{" in text for text in files.values())
    feature = pack.feature_files(
        name="addTip", title='Add a "tip" */ {x}', detail="a\nb $y", app="X"
    )
    assert len(feature) >= 1 and not any("{{" in t for t in feature.values())
    assert all("addTip" in path for path in feature)
    # Every new pack ships a Dockerfile, so its releases can run as a container.
    assert "Dockerfile" in pack.manifest["deliver"]["files"]
    for provider in ("github", "gitlab"):
        workflow = pack.ci_workflow(provider)
        assert all(f".ymer-ci/{step}.sh" in workflow for step in ("lint", "build", "test", "smoke"))


def test_language_pack_reference_apps_are_named_after_the_app():
    cargo = STACKS["rust-cli"].reference_files("Log Scanner 2")
    assert 'name = "log-scanner-2"' in cargo["Cargo.toml"]
    assert "CARGO_BIN_EXE_log-scanner-2" in cargo["tests/cli.rs"]
    assert json.loads(STACKS["nextjs-web"].reference_files("2 Fast")["package.json"])["name"] == (
        "2-fast"
    )


def test_the_demo_sandbox_counts_go_rust_and_csharp_tests():
    from ymer.factory.sandbox.fake import FakeSandbox

    for key in LANGUAGE_PACKS:
        pack = STACKS[key]
        files = pack.reference_files("X")
        files |= pack.feature_files(name="addTip", title="Add", detail="", app="X")
        result = FakeSandbox().run(files, pack.sandbox_test, image=pack.image, timeout=5)
        assert result.ok and result.simulated, (key, result.output)
    only_code = {"src/main.rs": "fn main() {}\n", "Program.cs": "return;\n"}
    assert FakeSandbox().run(only_code, "cargo test", image="x", timeout=5).exit_code == 5


# --- checks, fixes, releases and delivery keep the build's pack ----------------------------------


def _build_with_v1_then_install_v2(app, client, team, tmp_path, use_catalog):
    """Build a node-cli factory on v1, then install node-cli v2 next to it."""
    v1 = STACKS["node-cli"]
    _plan(client, team)
    assert client.post(f"{team.url}/runs", headers=team.editor.headers).status_code == 202
    folder = _copy(tmp_path, "node-cli", new_version=9)
    (folder / "ci" / "lint.sh").write_text("echo 'v2 lint'\nexit 1\n")
    use_catalog(tmp_path, f"node-cli@9={load_pack(folder).digest}")
    assert STACKS["node-cli"].version == 9
    assert work_once(app) is True  # the build, then its checks
    return v1


def test_checks_and_releases_record_the_builds_pack(app, client, team, tmp_path, use_catalog):
    v1 = _build_with_v1_then_install_v2(app, client, team, tmp_path, use_catalog)
    data = client.get(team.url, headers=team.editor.headers).get_json()["factory"]
    latest = data["checks"]["latest"]
    # v2's lint would fail; the checks ran v1's scripts, the ones the app was built with.
    assert latest["status"] == "passed", latest
    assert latest["stack_pack"] == v1.pin

    resp = client.post(f"{team.url}/releases", json={}, headers=team.editor.headers)
    assert resp.status_code == 201
    assert resp.get_json()["release"]["stack_pack"] == v1.pin
    with app.app_context():
        release = db_session.query(FactoryRelease).filter_by(factory_id=_fid(team)).one()
        assert release.stack_pack == v1.pin and release.stack == "node-cli"


def test_delivery_refuses_a_release_whose_pack_changed(app, client, team, tmp_path, use_catalog):
    v1 = _build_with_v1_then_install_v2(app, client, team, tmp_path, use_catalog)
    client.post(f"{team.url}/releases", json={}, headers=team.editor.headers)
    url = f"{team.url}/releases/1/download"
    assert client.get(url, headers=team.editor.headers).status_code == 200
    with app.app_context():
        release = db_session.query(FactoryRelease).filter_by(factory_id=_fid(team)).one()
        release.stack_pack = {**v1.pin, "digest": "sha256:" + "2" * 64}
        db_session.commit()
    resp = client.get(url, headers=team.editor.headers)
    assert resp.status_code == 409 and "changed since" in resp.get_json()["message"]


def test_check_retries_and_auto_fixes_keep_the_pin(app, client, team):
    from ymer.config import get_settings
    from ymer.factory.ci import auto_fix, queue_ci
    from ymer.models import CiTrigger

    _plan(client, team)
    old = {**STACKS["node-cli"].pin, "version": 1}
    with app.app_context():
        project = db_session.get(FactoryProject, _fid(team))
        retry = queue_ci(db_session, project, trigger=CiTrigger.MANUAL, stack_pack=old)
        assert (retry.stack, retry.stack_pack) == ("node-cli", old)
        # A project that moved to a newer pin: the fix builds with the checks' pin.
        project.stack_pack = {**old, "version": 9}
        template = FactoryRun(
            factory_id=project.page_id,
            status="passed",
            context={"app": "A", "stack": "node-cli", "stack_pack": project.stack_pack},
        )
        db_session.add(template)
        project.ci_auto_fix = True
        retry.status = "failed"
        db_session.flush()
        run_id = auto_fix(db_session, project, retry, get_settings())
        assert run_id is not None
        assert db_session.get(FactoryRun, run_id).context["stack_pack"] == old
        db_session.rollback()


def _fid(team) -> uuid.UUID:
    return uuid.UUID(team.factory["id"])
