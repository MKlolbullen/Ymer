# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Roadmap YM-05, product portability: the product manifest, a reproducible environment,
importing a customer's repository, release artifacts in object storage, upgrades that
keep human changes, and the handoff bundle.

Credentials in these tests are built from pieces at run time, so the repository's own
secret scanner does not mistake the fixtures for leaked keys.
"""

import io
import json
import subprocess
import sys
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.fakes import FakeS3
from tests.test_factory import team  # noqa: F401 (fixture)
from tests.test_factory_deliver import _built
from ymer.db import db_session
from ymer.factory import artifacts
from ymer.factory.handoff import (
    MANIFEST_PATH,
    ReleaseInfo,
    dependencies,
    dump_manifest,
    environment,
    find_credentials,
    handoff_files,
    lockfiles,
    parse_manifest,
    product_manifest,
    read_delivered,
    validate_manifest,
)
from ymer.factory.package import package_files
from ymer.factory.packs import get_pack
from ymer.factory.upgrade import plan_import, plan_push
from ymer.models import FactoryFile, FactoryImport, FactoryRelease

GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4" * 5
AWS_KEY = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----\nabc\n"


def _info(files, key="python-cli", number=1, arch="Two parts: a CLI and a store."):
    return ReleaseInfo(
        factory_id=uuid.UUID(int=7),
        app="Expense app",
        number=number,
        when=datetime(2026, 12, 1, tzinfo=UTC),
        pack=get_pack(key),
        files=files,
        architecture=arch,
    )


APP = {
    "pyproject.toml": (
        '[project]\nname = "app"\nversion = "1.0"\n'
        'dependencies = ["click>=8.1", "requests==2.32.3"]\n'
        '[project.optional-dependencies]\ndev = ["pytest>=8"]\n'
    ),
    "src/app/cli.py": (
        "import os\nTOKEN = os.environ.get('EXPENSES_API_TOKEN')\n"
        "DB = os.getenv(\"DATABASE_URL\", 'sqlite://')\n"
    ),
    "web/package.json": json.dumps(
        {"dependencies": {"react": "^18.3.1", "@tanstack/query": "5.0.0"}}
    ),
    "web/src/main.ts": "const base = import.meta.env.VITE_API_BASE; process.env.NODE_ENV;\n",
}


# --- YM-05-01: the product manifest ----------------------------------------------------------


def test_the_manifest_validates_and_carries_no_values():
    data = product_manifest(_info(APP))
    assert validate_manifest(data) == []
    assert data["project"]["id"] == str(uuid.UUID(int=7))
    assert data["release"]["baseline_digest"].startswith("sha256:")
    assert data["stack"]["key"] == "python-cli" and data["stack"]["digest"].startswith("sha256:")
    assert data["commands"]["test"] == "sh .ymer-ci/test.sh"
    assert any("pip install -e ." in c for c in data["commands"]["setup"])
    names = {e["name"]: e for e in data["environment"]}
    assert set(names) == {"EXPENSES_API_TOKEN", "DATABASE_URL", "VITE_API_BASE"}
    assert names["EXPENSES_API_TOKEN"]["secret"] and not names["VITE_API_BASE"]["secret"]
    assert all(set(e) == {"name", "secret", "used_in"} for e in data["environment"])
    # It reads back exactly, and its text is valid YAML in flow style (JSON).
    text = dump_manifest(data)
    assert parse_manifest(text) == data
    assert json.loads(text.split("\n", 2)[2]) == data


def test_invalid_manifests_are_refused():
    good = product_manifest(_info(APP))
    with_value = json.loads(json.dumps(good))
    with_value["environment"][0]["value"] = "hunter2"
    assert "must not carry a value" in " ".join(validate_manifest(with_value))
    leaked = json.loads(json.dumps(good))
    leaked["project"]["name"] = f"app {GITHUB_TOKEN}"
    assert "credential" in " ".join(validate_manifest(leaked))
    wrong = json.loads(json.dumps(good))
    wrong["release"]["baseline_digest"] = "md5:abc"
    wrong["schema"] = "ymer.product/v0"
    errors = validate_manifest(wrong)
    assert len(errors) == 2


def test_repositories_delivered_before_the_manifest_are_read_by_an_explicit_adapter():
    old = package_files(
        {"main.py": "x"},
        app="Tool",
        number=4,
        stack="python-cli",
        notes=None,
        when=datetime(2026, 1, 1),
        handoff=False,
    )
    assert MANIFEST_PATH not in old
    adapted = read_delivered(old)
    assert adapted == {
        "schema": "ymer.product/v1",
        "adapted_from": "release-md",
        "project": {"id": None},
        "release": {"number": 4},
    }
    assert read_delivered({"main.py": "x"}) is None  # not something Ymer delivered


# --- YM-05-02 and YM-05-06: environment and handoff files ----------------------------------


def test_handoff_files_are_complete_and_deterministic():
    files = handoff_files(_info(APP))
    assert set(files) >= {
        "README.md",
        ".devcontainer/devcontainer.json",
        ".env.example",
        "AGENTS.md",
        "docs/ARCHITECTURE.md",
        "docs/adr/0001-stack.md",
        "docs/RUNBOOK.md",
        "THIRD_PARTY_NOTICES.md",
        "docs/sbom.cdx.json",
    }
    assert files == handoff_files(_info(APP))  # same release, same bytes
    dev = json.loads(files[".devcontainer/devcontainer.json"])
    assert "python" in dev["image"] and "ghcr.io/devcontainers/features/node:1" in dev["features"]
    assert "npm install" in dev["postCreateCommand"]
    assert files[".env.example"].count("=\n") == 3 and "hunter" not in files[".env.example"]
    assert "Two parts: a CLI and a store." in files["docs/ARCHITECTURE.md"]
    assert "python-cli@" in files["docs/adr/0001-stack.md"]
    sbom = json.loads(files["docs/sbom.cdx.json"])
    purls = {c["purl"] for c in sbom["components"]}
    assert {
        "pkg:pypi/requests@2.32.3",
        "pkg:npm/react@18.3.1",
        "pkg:npm/%40tanstack/query@5.0.0",
    } <= purls
    assert sbom["bomFormat"] == "CycloneDX" and sbom["specVersion"] == "1.5"
    assert "click" in files["THIRD_PARTY_NOTICES.md"]
    # A server stack also gets a compose file for its container.
    web = handoff_files(_info({"backend/requirements.txt": "flask==3.0.0\n"}, key="flask-react"))
    assert "8000:8000" in web["compose.yaml"]
    assert json.loads(web[".devcontainer/devcontainer.json"])["forwardPorts"] == [8000]


def test_dependency_lock_files_are_reported():
    assert lockfiles(APP) == {"present": [], "missing": ["pyproject.toml", "web/package.json"]}
    locked = {**APP, "uv.lock": "x", "web/package-lock.json": "{}"}
    assert lockfiles(locked)["missing"] == []
    assert lockfiles({"requirements.txt": "flask==3.0.0\n"})["present"] == ["requirements.txt"]
    assert lockfiles({"go.mod": "module x\n\ngo 1.23\n"}) == {"present": [], "missing": []}
    go = "module x\n\nrequire (\n\tgithub.com/a/b v1.2.3\n)\n"
    assert [d["name"] for d in dependencies({"go.mod": go})] == ["github.com/a/b"]


def test_environment_scan_reads_names_only():
    env = environment(
        {
            "a.go": 'os.Getenv("PORT")',
            "b.rs": 'env::var("RUST_LOG")',
            "c.cs": 'Environment.GetEnvironmentVariable("CONN_STRING")',
            "tests/test_x.py": "os.environ['ONLY_IN_TESTS']",
        }
    )
    assert [e["name"] for e in env] == ["CONN_STRING", "PORT", "RUST_LOG"]


def test_credentials_are_found_by_name_and_shape():
    files = {
        ".env": "A=1",
        ".env.example": "A=",
        "deploy/key.pem": "x",
        "src/config.py": f"TOKEN = '{GITHUB_TOKEN}'",
        "src/aws.py": f"KEY = '{AWS_KEY}'",
        "id_ed25519": PRIVATE_KEY,
        "src/ok.py": "TOKEN = os.environ['TOKEN']",
    }
    found = {f["path"] for f in find_credentials(files)}
    assert found == {".env", "deploy/key.pem", "src/config.py", "src/aws.py", "id_ed25519"}


# --- YM-05-05: upgrade plans ------------------------------------------------------------------


def test_upgrade_keeps_human_changes_and_blocks_on_conflicts():
    base = {"a.py": "one\ntwo\nthree\n", "b.py": "b\n", "gone.py": "g\n", ".ymer-ci/test.sh": "1"}
    head = {**base, "a.py": "one\ntwo\nthree\nhuman\n", "mine.py": "m\n", ".ymer-ci/test.sh": "x"}
    head.pop("gone.py")  # a person deleted it
    target = {
        **base,
        "a.py": "ymer\ntwo\nthree\n",
        "c.py": "c\n",
        ".ymer-ci/test.sh": "2",
        "migrations/0002.sql": "ALTER",
    }
    plan = plan_push(base=base, base_release=1, head=head, head_sha="h", target=target)
    assert not plan.blocked
    assert plan.files["a.py"] == "ymer\ntwo\nthree\nhuman\n"  # both edits, merged
    assert plan.files["mine.py"] == "m\n" and "gone.py" not in plan.files
    assert plan.files[".ymer-ci/test.sh"] == "2"  # Ymer's own files always come from it
    assert set(plan.kept) >= {"mine.py", "gone.py"}
    assert plan.merged == ["a.py"] and plan.migrations == ["migrations/0002.sql"]

    clash = {**target, "b.py": "ymer b\n"}
    human = {**head, "b.py": "human b\n"}
    blocked = plan_push(base=base, base_release=1, head=human, head_sha="h", target=clash)
    assert blocked.blocked and [c["path"] for c in blocked.conflicts] == ["b.py"]
    assert (
        blocked.conflicts[0]["repo"] == "human b\n" and blocked.conflicts[0]["ymer"] == "ymer b\n"
    )
    keep = plan_push(
        base=base,
        base_release=1,
        head=human,
        head_sha="h",
        target=clash,
        resolutions={"b.py": "repo"},
    )
    assert (
        not keep.blocked and keep.files["b.py"] == "human b\n" and keep.resolved == {"b.py": "repo"}
    )


def test_import_plan_merges_the_repository_into_the_working_files():
    base = {"a.py": "1\n2\n3\n", "b.py": "b\n"}
    working = {**base, "a.py": "1\n2\n3\nymer\n"}  # built since the release
    incoming = {**base, "a.py": "human\n2\n3\n", "new.py": "n\n"}
    plan = plan_import(base=base, base_release=1, working=working, incoming=incoming, head_sha="s")
    assert not plan.blocked and plan.files["a.py"] == "human\n2\n3\nymer\n"
    assert plan.added == ["new.py"] and plan.changed == ["a.py"]
    clash = plan_import(
        base=base,
        base_release=1,
        working={**base, "b.py": "ymer\n"},
        incoming={**base, "b.py": "human\n"},
        head_sha="s",
    )
    assert clash.blocked and set(clash.conflicts[0]) >= {"factory", "repo", "base"}
    took = plan_import(
        base=base,
        base_release=1,
        working={**base, "b.py": "ymer\n"},
        incoming={**base, "b.py": "human\n"},
        head_sha="s",
        resolutions={"b.py": "repo"},
    )
    assert took.files["b.py"] == "human\n"


# --- end to end: release, push, edit by hand, import, upgrade ------------------------------


def _git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


def _clone(bare: Path, dest: Path, branch: str = "main") -> Path:
    _git("clone", "-q", "-b", branch, str(bare), str(dest))
    _git("config", "user.email", "dev@example.com", cwd=dest)
    _git("config", "user.name", "Dev", cwd=dest)
    return dest


def _release_again(app, client, team, path: str, content: str) -> int:
    with app.app_context():
        row = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), path))
        if row is None:
            db_session.add(
                FactoryFile(factory_id=uuid.UUID(team.factory["id"]), path=path, content=content)
            )
        else:
            row.content = content
        db_session.commit()
    h = team.editor.headers
    assert client.post(f"{team.url}/checks", headers=h).status_code == 202
    from ymer.factory.runner import work_once

    assert work_once(app) is True
    resp = client.post(f"{team.url}/releases", json={}, headers=h)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["release"]["number"]


@pytest.fixture
def repo(app, tmp_path):
    app.extensions["ymer_settings"].factory_git_allow_local = True
    bare = tmp_path / "app.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return bare


def test_a_clean_clone_builds_and_tests_without_ymer(app, client, team, repo, tmp_path):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    client.post(f"{team.url}/releases", json={}, headers=h)
    pushed = client.post(
        f"{team.url}/releases/1/push", json={"remote": f"file://{repo}"}, headers=h
    )
    assert pushed.status_code == 200, pushed.get_json()
    work = _clone(repo, tmp_path / "clean")
    manifest = parse_manifest((work / MANIFEST_PATH).read_text())
    assert manifest["release"]["number"] == 1
    for doc in ("README.md", "AGENTS.md", "docs/RUNBOOK.md", ".devcontainer/devcontainer.json"):
        assert (work / doc).is_file()
    # Only the documented commands, with nothing from Ymer in the environment.
    env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(tmp_path)}
    for step in ("lint", "build", "test"):
        done = subprocess.run(
            manifest["commands"][step].split(),
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, (step, done.stdout, done.stderr)
    assert not any(k.startswith("YMER") for k in env)


def test_human_changes_survive_an_upgrade_and_conflicts_block(app, client, team, repo, tmp_path):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    client.post(f"{team.url}/releases", json={}, headers=h)
    remote = {"remote": f"file://{repo}", "branch": "main"}
    assert client.post(f"{team.url}/releases/1/push", json=remote, headers=h).status_code == 200

    # The customer edits the app by hand, adds files (one of them binary) and rewrites
    # the README.
    work = _clone(repo, tmp_path / "w")
    cli = (work / "src/app/cli.py").read_text()
    (work / "src/app/cli.py").write_text("# Customer note\n" + cli)
    (work / "NOTES.md").write_text("Ours.\n")
    (work / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
    (work / "README.md").write_text("# Our README\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "by hand", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)

    # Release 2 changes another part of the same file and adds a migration.
    with app.app_context():
        current = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), "src/app/cli.py"))
        new_cli = current.content + "\n# Ymer release 2\n"
    number = _release_again(app, client, team, "src/app/cli.py", new_cli)
    with app.app_context():
        db_session.add(
            FactoryFile(
                factory_id=uuid.UUID(team.factory["id"]),
                path="migrations/0001_init.sql",
                content="CREATE TABLE t();",
            )
        )
        db_session.commit()
    number = _release_again(app, client, team, "migrations/0001_init.sql", "CREATE TABLE t();\n")

    plan = client.post(f"{team.url}/releases/{number}/push/plan", json=remote, headers=h)
    assert plan.status_code == 200, plan.get_json()
    p = plan.get_json()["plan"]
    assert p["base_release"] == 1 and not p["blocked"]
    assert {"NOTES.md", "README.md"} <= set(p["kept"])
    assert p["migrations"] == ["migrations/0001_init.sql"]
    assert p["merged"] == ["src/app/cli.py"]

    done = client.post(
        f"{team.url}/releases/{number}/push",
        json={**remote, "expected_head": p["head_sha"]},
        headers=h,
    )
    assert done.status_code == 200, done.get_json()
    assert done.get_json()["push"]["upgrade"]["base_release"] == 1
    _git("pull", "-q", cwd=work)
    text = (work / "src/app/cli.py").read_text()
    assert text.startswith("# Customer note\n") and "# Ymer release 2" in text
    assert (work / "README.md").read_text() == "# Our README\n"
    assert (work / "logo.png").read_bytes().endswith(b"binary")
    assert (work / "migrations/0001_init.sql").exists()
    assert parse_manifest((work / MANIFEST_PATH).read_text())["release"]["number"] == number

    # Both sides change the same line: the push is blocked until someone picks a side.
    first_line = text.splitlines()[0]
    (work / "src/app/cli.py").write_text(text.replace(first_line, "# Customer wins?"))
    _git("commit", "-qam", "again", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    with app.app_context():
        row = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), "src/app/cli.py"))
        theirs = "# Ymer wins?\n" + row.content
    last = _release_again(app, client, team, "src/app/cli.py", theirs)
    blocked = client.post(f"{team.url}/releases/{last}/push", json=remote, headers=h)
    assert blocked.status_code == 409
    conflict = blocked.get_json()["plan"]["conflicts"][0]
    assert conflict["path"] == "src/app/cli.py" and "Customer wins?" in conflict["repo"]
    # A stale head is refused too.
    stale = client.post(
        f"{team.url}/releases/{last}/push",
        json={**remote, "expected_head": "0" * 40, "resolutions": {"src/app/cli.py": "repo"}},
        headers=h,
    )
    assert stale.status_code == 409 and "changed since" in stale.get_json()["message"]
    resolved = client.post(
        f"{team.url}/releases/{last}/push",
        json={**remote, "resolutions": {"src/app/cli.py": "repo"}},
        headers=h,
    )
    assert resolved.status_code == 200, resolved.get_json()
    _git("pull", "-q", cwd=work)
    assert (work / "src/app/cli.py").read_text().startswith("# Customer wins?")


def test_import_a_repository_at_a_pinned_commit(app, client, team, repo, tmp_path):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    client.post(f"{team.url}/releases", json={}, headers=h)
    remote = f"file://{repo}"
    client.post(f"{team.url}/releases/1/push", json={"remote": remote}, headers=h)
    work = _clone(repo, tmp_path / "w")
    (work / "src/app/extra.py").write_text("VALUE = 1\n")
    (work / "data.bin").write_bytes(b"\x00\x01\x02")
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "extra", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    sha = _git("rev-parse", "HEAD", cwd=work).strip()
    # A later commit that the pinned import must not see.
    (work / "src/app/later.py").write_text("LATER = 1\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "later", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)

    body = {"remote": remote, "ref": sha}
    assert (
        client.post(f"{team.url}/imports", json=body, headers=team.viewer.headers).status_code
        == 403
    )
    plan = client.post(f"{team.url}/imports/plan", json=body, headers=h).get_json()["plan"]
    assert plan["commit_sha"] == sha and plan["added"] == ["src/app/extra.py"]
    assert plan["skipped"] == ["data.bin"] and plan["base_release"] == 1

    done = client.post(f"{team.url}/imports", json={**body, "expected_sha": sha}, headers=h)
    assert done.status_code == 200, done.get_json()
    row = done.get_json()["imported"]
    assert row["status"] == "imported" and row["commit_sha"] == sha
    assert row["tree_digest"].startswith("sha256:") and row["base_release"] == 1
    with app.app_context():
        paths = {
            f.path
            for f in db_session.query(FactoryFile).filter_by(
                factory_id=uuid.UUID(team.factory["id"])
            )
        }
        assert "src/app/extra.py" in paths and "src/app/later.py" not in paths
        # Packaging and Ymer's own files are not taken into the working files.
        assert not {"README.md", "RELEASE.md", MANIFEST_PATH} & paths
        assert not any(p.startswith(".ymer-ci/") for p in paths)
        assert db_session.query(FactoryImport).count() == 1
    again = client.post(f"{team.url}/imports", json=body, headers=h).get_json()["imported"]
    assert again["status"] == "unchanged"
    listed = client.get(f"{team.url}/imports", headers=team.viewer.headers).get_json()["imports"]
    assert [i["status"] for i in listed] == ["unchanged", "imported"]
    assert (
        client.post(
            f"{team.url}/imports", json={"remote": remote, "ref": "../x"}, headers=h
        ).status_code
        == 422
    )


def test_a_release_with_credentials_is_not_delivered(app, client, team):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    with app.app_context():
        db_session.add(
            FactoryFile(
                factory_id=uuid.UUID(team.factory["id"]),
                path="src/app/key.py",
                content=f"KEY = '{AWS_KEY}'\n",
            )
        )
        db_session.commit()
    from ymer.factory.runner import work_once

    client.post(f"{team.url}/checks", headers=h)
    work_once(app)
    assert client.post(f"{team.url}/releases", json={}, headers=h).status_code == 201
    resp = client.get(f"{team.url}/releases/1/download", headers=h)
    assert resp.status_code == 409 and "src/app/key.py" in resp.get_json()["message"]
    check = client.get(f"{team.url}/releases/1/handoff", headers=h).get_json()
    creds = next(i for i in check["checklist"] if i["key"] == "credentials")
    assert not creds["ok"] and not check["ready"]


def test_handoff_checklist_for_a_clean_release(app, client, team):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    client.post(f"{team.url}/releases", json={}, headers=h)
    check = client.get(f"{team.url}/releases/1/handoff", headers=team.viewer.headers).get_json()
    assert check["ready"], check["checklist"]
    assert check["manifest"]["project"]["id"] == team.factory["id"]
    zipped = client.get(f"{team.url}/releases/1/download", headers=h)
    names = zipfile.ZipFile(io.BytesIO(zipped.data)).namelist()
    assert any(n.endswith("/.ymer/product.yaml") for n in names)
    assert any(n.endswith("/docs/sbom.cdx.json") for n in names)


# --- YM-05-04: release artifacts in object storage ----------------------------------------


class StorageS3(FakeS3):
    """FakeS3 with the calls release artifacts use, and a switch to fail uploads."""

    fail_put = False
    corrupt = False

    def put_object(self, Bucket, Key, Body, **extra):  # noqa: N803
        if self.fail_put:
            raise ConnectionError("connection reset mid upload")
        self.objects[(Bucket, Key)] = (Body, {**extra, "_at": datetime.now(UTC)})

    def get_object(self, Bucket, Key):  # noqa: N803
        data = self.objects[(Bucket, Key)][0]
        if self.corrupt:
            data = data[:-2] + b"}}"
        return {"Body": io.BytesIO(data)}

    def list_objects_v2(self, Bucket, Prefix, **_):  # noqa: N803
        return {
            "Contents": [
                {"Key": k, "LastModified": extra.get("_at", datetime.now(UTC))}
                for (b, k), (_d, extra) in self.objects.items()
                if b == Bucket and k.startswith(Prefix)
            ],
            "IsTruncated": False,
        }


@pytest.fixture
def storage(app):
    fake = StorageS3()
    app.extensions["s3"] = app.extensions["s3_public"] = fake
    return fake


def test_releases_round_trip_through_object_storage(app, client, team, storage):
    _built(app, client, team, "python-cli")
    h = team.editor.headers
    # Release 1 was made before the move: database only.
    assert client.post(f"{team.url}/releases", json={}, headers=h).status_code == 201
    settings = app.extensions["ymer_settings"]
    settings.factory_release_store = "object"
    second = _release_again(app, client, team, "src/app/cli.py", "print('v2')\n")
    with app.app_context():
        rows = {r.number: r for r in db_session.query(FactoryRelease)}
        assert rows[1].artifact_key is None and rows[1].files
        new = rows[second]
        assert new.files == {} and new.artifact_key.endswith(".json")
        assert new.artifact_digest.startswith("sha256:") and new.file_manifest
        assert new.artifact_key.startswith(f"factory-releases/{team.ws.id}/")
        assert artifacts.release_files(new)["src/app/cli.py"] == "print('v2')\n"
    for n in (1, second):  # old and new both download
        zipped = client.get(f"{team.url}/releases/{n}/download", headers=h)
        assert zipped.status_code == 200
    assert (
        "Nothing changed"
        in client.post(f"{team.url}/releases", json={}, headers=h).get_json()["message"]
    )

    # Backfill uploads the old release; the sweep keeps every object a release points at.
    with app.app_context():
        assert artifacts.backfill(db_session) == (1, 0)
        db_session.commit()
        assert artifacts.sweep(db_session, older_than=timedelta(0)) == 0
        assert len(storage.objects) == 2


def test_a_tampered_or_foreign_artifact_is_refused(app, client, team, storage):
    _built(app, client, team, "python-cli")
    app.extensions["ymer_settings"].factory_release_store = "object"
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.editor.headers).status_code == 201
    )
    with app.app_context():
        rel = db_session.query(FactoryRelease).one()
        good = rel.artifact_key
        # A row pointing at another tenant's object is refused before any read.
        rel.artifact_key = good.replace(str(team.ws.id), str(uuid.uuid4()))
        with pytest.raises(artifacts.ArtifactError, match="another release"):
            artifacts.release_files(rel)
        rel.artifact_key = good
        storage.corrupt = True
        with pytest.raises(artifacts.ArtifactError, match="digest"):
            artifacts.fetch(db_session, rel)
        db_session.rollback()
    storage.corrupt = True
    resp = client.get(f"{team.url}/releases/1/download", headers=team.editor.headers)
    assert resp.status_code == 503
    # Another workspace cannot reach the release at all.
    other = client.get(
        f"/api/workspaces/{uuid.uuid4()}/factories/{team.factory['id']}/releases/1/download",
        headers=team.editor.headers,
    )
    assert other.status_code in (403, 404)


def test_an_interrupted_upload_publishes_nothing(app, client, team, storage):
    _built(app, client, team, "python-cli")
    app.extensions["ymer_settings"].factory_release_store = "object"
    storage.fail_put = True
    resp = client.post(f"{team.url}/releases", json={}, headers=team.editor.headers)
    assert resp.status_code == 503 and "Nothing was released" in resp.get_json()["message"]
    with app.app_context():
        assert db_session.query(FactoryRelease).count() == 0
    storage.fail_put = False
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.editor.headers).status_code == 201
    )
    # In dual mode a failed upload keeps the database copy, and backfill catches up.
    app.extensions["ymer_settings"].factory_release_store = "dual"
    storage.fail_put = True
    number = _release_again(app, client, team, "src/app/cli.py", "print('dual')\n")
    with app.app_context():
        rel = db_session.query(FactoryRelease).filter_by(number=number).one()
        assert rel.artifact_key is None and rel.files
    storage.fail_put = False
    with app.app_context():
        assert artifacts.backfill(db_session) == (1, 0)


def test_the_sweep_deletes_objects_no_release_points_at(app, db, storage):
    storage.put_object(Bucket="ymer", Key="factory-releases/w/f/r/abc.json", Body=b"{}")
    storage.put_object(Bucket="ymer", Key="files/other.bin", Body=b"x")
    with app.app_context():
        assert artifacts.sweep(db_session, older_than=timedelta(hours=1)) == 0
        assert artifacts.sweep(db_session, older_than=timedelta(0)) == 1
    assert list(storage.objects) == [("ymer", "files/other.bin")]
