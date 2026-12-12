# ruff: noqa: F811  (fixtures are imported from other test modules)
"""One-step deploy: targets, the deploy proxy, SSH deploys and deploying on acceptance."""

import hashlib
import io
import json
import tarfile
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

import ymer.factory.deploy.ssh as ssh_module
from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from tests.test_factory_previews import EchoHost, _host_of, echo  # noqa: F401 (fixture)
from tests.test_portal import _request, shop  # noqa: F401 (fixture)
from ymer.db import db_session
from ymer.factory import deploy
from ymer.factory.apps import Started
from ymer.factory.deploy import secrets
from ymer.factory.deploy.hosted import HostedTarget
from ymer.factory.deploy.ssh import SshTarget, names
from ymer.factory.packs import get_pack
from ymer.factory.runner import work_deploys_once, work_once
from ymer.models import AuditEvent, FactoryDeployment, FactoryDeployTarget

DEPLOY_URL = "http://*.app.test"


class DeployHost(EchoHost):
    """The echo app host, which also takes deploys."""

    def __init__(self, upstream: str, **kwargs) -> None:
        super().__init__(upstream, **kwargs)
        self.deploys: dict[str, object] = {}

    def start(self, image, *, name, port, limits, deploy=None):
        self.apps[name] = image
        if deploy is not None:
            self.deploys[name] = deploy
        upstream = self.upstream if self.answers else "http://127.0.0.1:9"
        return Started(handle=name, upstream=upstream)


def _use(app, host=None, targets=None, **settings) -> None:
    if host is not None:
        app.extensions["ymer_factory_apphost"] = host
    app.extensions.pop("ymer_factory_deploy_targets", None)
    if targets is not None:
        app.extensions["ymer_factory_deploy_targets"] = targets
    app.extensions["ymer_settings"] = app.extensions["ymer_settings"].model_copy(
        update={"factory_deploy_url": DEPLOY_URL, **settings}
    )


def _released(app, client, team, stack="python-api", count=1):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": stack}, headers=h)
    client.post(f"{team.url}/approve-plan", headers=h)
    client.post(f"{team.url}/runs", headers=h)
    work_once(app)
    for number in range(count):
        if number:  # another release needs other files
            from ymer.models import FactoryFile

            row = (
                db_session.query(FactoryFile)
                .filter_by(factory_id=uuid.UUID(team.factory["id"]))
                .order_by(FactoryFile.path)
                .first()
            )
            row.content += f"\n# v{number + 1}\n"
            db_session.commit()
            client.post(f"{team.url}/checks", headers=h)
            work_once(app)
        resp = client.post(f"{team.url}/releases", json={}, headers=h)
        assert resp.status_code == 201, resp.get_json()


# --- pure helpers ----------------------------------------------------------------------------


def test_hosted_addresses_and_names(app):
    settings = app.extensions["ymer_settings"].model_copy(
        update={"factory_deploy_url": None, "deploy_domain": None, "cookie_domain": None}
    )
    assert deploy.hosted_pattern(settings) is None
    on = settings.model_copy(update={"deploy_domain": "example.app"})
    assert deploy.hosted_url(on, "shop") == "https://shop.example.app"
    assert deploy.name_from_host(on, "shop.example.app") == "shop"
    assert deploy.name_from_host(on, "SHOP.example.app:443") == "shop"
    assert deploy.name_from_host(on, "a.b.example.app") is None
    assert deploy.name_from_host(on, "example.app") is None
    # Deployed apps are public and previews private: they never share a domain.
    same = on.model_copy(update={"preview_domain": "example.app"})
    assert deploy.hosted_pattern(same) is None
    # Nor a domain Ymer's session cookies cover: they would reach every deployed app.
    for cookie in ("example.app", ".example.app"):
        assert deploy.hosted_pattern(on.model_copy(update={"cookie_domain": cookie})) is None
    assert deploy.hosted_pattern(on.model_copy(update={"cookie_domain": "ymer.test"}))
    # Ymer's own address is never taken for a deployed app.
    own = on.model_copy(update={"cors_origins": ["https://shop.example.app"]})
    assert deploy.name_from_host(own, "shop.example.app") is None
    # A public URL is kept as given (its path and query may matter).
    assert deploy.check_public_url("https://a.test/open?next=/docs/") == (
        "https://a.test/open?next=/docs/"
    )
    assert deploy.check_name(" My-Shop ".lower()) == "my-shop"
    for bad in ("ab", "-shop", "shop-", "my--shop", "www", "api", "a" * 43, "shöp"):
        with pytest.raises(ValueError):
            deploy.check_name(bad)
    fid = uuid.uuid4()
    name = deploy.suggest_name("Bike Repair Shop!", fid)
    assert name == f"bike-repair-shop-{fid.hex[:6]}" and deploy.check_name(name) == name
    assert deploy.suggest_name("", fid) == f"app-{fid.hex[:8]}"


def test_ssh_hosts_users_and_addresses(app):
    settings = app.extensions["ymer_settings"]
    assert deploy.check_ssh_host("8.8.8.8", settings) == "8.8.8.8"
    for private in ("127.0.0.1", "10.0.0.5", "192.168.1.2", "169.254.169.254", "::1", "0.0.0.0"):
        with pytest.raises(ValueError, match="private or local"):
            deploy.check_ssh_host(private, settings)
    with pytest.raises(ValueError):
        deploy.check_ssh_host("bad host;rm -rf", settings)
    allowed = settings.model_copy(update={"factory_deploy_ssh_allow_private": True})
    assert deploy.check_ssh_host("127.0.0.1", allowed) == "127.0.0.1"
    assert deploy.check_ssh_user("deploy") == "deploy"
    for bad in ("", "root;id", "a b", "-x"):
        with pytest.raises(ValueError):
            deploy.check_ssh_user(bad)
    assert deploy.check_public_url("https://shop.example.com/") == "https://shop.example.com"
    for bad in ("ftp://x", "https://user:pw@x.com", "x.com"):
        with pytest.raises(ValueError):
            deploy.check_public_url(bad)


def test_which_apps_deploy():
    assert deploy.mode_for(get_pack("static-web"), {"index.html": ""}) == "static"
    assert deploy.mode_for(get_pack("static-web"), {"app.js": ""}) is None
    assert deploy.mode_for(get_pack("python-api"), {}) == "container"
    assert deploy.mode_for(get_pack("flask-react"), {}) == "container"
    assert deploy.mode_for(get_pack("python-cli"), {}) is None  # a tool: --help only
    assert deploy.mode_for(get_pack("expo-mobile"), {}) is None


def test_deploy_keys_are_made_kept_encrypted_and_never_shown(app):
    settings = app.extensions["ymer_settings"]
    private = secrets.generate()
    assert private.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    line = secrets.public_line(private, "c")
    assert line.startswith("ssh-ed25519 ") and line.endswith(" c")
    fid = uuid.uuid4()
    blob = secrets.encrypt(settings, fid, private)
    assert private.encode() not in blob
    target = FactoryDeployTarget(factory_id=fid, kind="ssh", ssh_key_encrypted=blob)
    assert secrets.decrypt(settings, target) == private
    other = FactoryDeployTarget(factory_id=uuid.uuid4(), kind="ssh", ssh_key_encrypted=blob)
    with pytest.raises(deploy.DeployError):
        secrets.decrypt(settings, other)  # bound to its factory
    with pytest.raises(ValueError):
        secrets.load("not a key")


# --- hosted ----------------------------------------------------------------------------------


def test_a_static_app_is_hosted_from_its_files(app, client, team):
    _use(app)
    _released(app, client, team, stack="static-web")
    h = team.editor.headers
    state = client.get(f"{team.url}/deploy", headers=team.viewer.headers).get_json()
    assert state["target"] is None and state["hosted"]["available"]
    assert state["hosted"]["suffix"] == ".app.test"
    name = state["hosted"]["suggested_name"]

    # Viewers cannot choose the target or deploy.
    body = {"kind": "hosted", "name": name}
    assert (
        client.put(f"{team.url}/deploy/target", json=body, headers=team.viewer.headers).status_code
        == 403
    )
    assert client.post(f"{team.url}/releases/1/deploy", headers=h).status_code == 409  # no target
    bad = client.put(f"{team.url}/deploy/target", json={"kind": "hosted", "name": "www"}, headers=h)
    assert bad.status_code == 422
    state = client.put(f"{team.url}/deploy/target", json=body, headers=h).get_json()
    assert (
        state["target"]["url"] == f"http://{name}.app.test" and state["target"]["problem"] is None
    )
    assert (
        client.post(f"{team.url}/releases/1/deploy", headers=team.viewer.headers).status_code == 403
    )

    resp = client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert resp.status_code == 202 and resp.get_json()["deploying"]["status"] == "queued"
    again = client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert (
        again.status_code == 200
        and again.get_json()["deploying"]["id"] == resp.get_json()["deploying"]["id"]
    )
    base = f"http://{name}.app.test"
    visitor = app.test_client()
    assert visitor.get("/", base_url=base).status_code == 404  # not live yet
    assert work_deploys_once(app) is True
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["status"] == "live" and state["live"]["static"]
    assert state["live"]["url"] == base and state["deploying"] is None

    page = visitor.get("/", base_url=base)
    assert page.status_code == 200 and page.mimetype == "text/html"
    assert "X-Robots-Tag" not in page.headers  # public, unlike previews
    assert visitor.get("/some/route", base_url=base).data == page.data  # client-side routes
    assert visitor.get("/missing.js", base_url=base).status_code == 404
    assert visitor.post("/", base_url=base).status_code == 405
    assert visitor.get("/../../etc/passwd", base_url=base).data == page.data
    # A folder with its own index.html is redirected to its slash form, so its relative
    # links resolve inside it.
    from ymer.models import FactoryRelease

    release = db_session.get(FactoryRelease, db_session.query(FactoryDeployment).one().release_id)
    release.files = {**release.files, "docs/index.html": "<p>docs</p>"}
    db_session.commit()
    moved = visitor.get("/docs?a=1", base_url=base)
    assert moved.status_code == 301 and moved.headers["Location"].endswith("/docs/?a=1")
    assert visitor.get("/docs/", base_url=base).data == b"<p>docs</p>"

    # Caddy's on-demand TLS gets certificates for live names only.
    ask = "/api/factory-preview-host?domain="
    assert client.get(f"{ask}{name}.app.test").status_code == 200
    assert client.get(f"{ask}other-name.app.test").status_code == 404

    # The address cannot move while the app is live; another factory cannot take it.
    moved = client.put(
        f"{team.url}/deploy/target", json={"kind": "hosted", "name": "elsewhere"}, headers=h
    )
    assert moved.status_code == 409
    # Taking it down.
    down = client.delete(f"{team.url}/deploy", headers=h).get_json()
    assert down["live"] is None and down["history"][0]["status"] == "stopped"
    assert visitor.get("/", base_url=base).status_code == 404
    assert client.get(f"{ask}{name}.app.test").status_code == 404


def test_a_server_app_is_hosted_in_its_container(app, client, team, echo, monkeypatch):
    host = DeployHost(echo)
    _use(app, host)
    _released(app, client, team, count=2)
    h = team.editor.headers
    client.put(
        f"{team.url}/deploy/target", json={"kind": "hosted", "name": "orders-api"}, headers=h
    )
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    built = list(host.builds)
    work_deploys_once(app)
    assert host.builds == built  # reused the image the container check built
    first = db_session.query(FactoryDeployment).one()
    assert first.status == "live" and first.upstream == echo and first.handle in host.deploys
    sent = host.deploys[first.handle]
    assert sent.volume.startswith("ymer-deploy-") and sent.env["DATA_DIR"] == "/data"

    base = "http://orders-api.app.test"
    visitor = app.test_client()  # no token, no cookie: deployed apps are public
    data = visitor.get("/docs?x=1", base_url=base).get_json()
    assert data["path"] == "/docs?x=1" and data["forwarded_host"] == "orders-api.app.test"
    assert visitor.post("/api/items", json={"a": 1}, base_url=base).get_json()["body"] == '{"a": 1}'
    # The app's own path encoding, query and cookies reach it as they came.
    data = visitor.get("/files/a%20b%2Fc?ymer_preview_token=order-1", base_url=base).get_json()
    assert data["path"] == "/files/a%20b%2Fc?ymer_preview_token=order-1"
    visitor.set_cookie("ymer_preview", "app-owned", domain="orders-api.app.test")
    assert "ymer_preview=app-owned" in visitor.get("/", base_url=base).get_json()["cookie"]

    # Release 2 replaces it once it answers; the old container is removed.
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["release_number"] == 2
    assert [r["status"] for r in state["history"]] == ["live", "replaced"]
    assert first.handle in host.stopped

    # A release that does not answer leaves the live one alone.
    host.answers = False
    monkeypatch.setattr(
        "ymer.factory.deploy.hosted.wait_http", lambda *a, **k: (False, "no answer")
    )
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["release_number"] == 2
    assert state["history"][0]["status"] == "failed"
    assert "stays live" in state["history"][0]["error"]


def test_hosting_needs_an_address_and_containers(app, client, team, echo):
    _use(app, DeployHost(echo), factory_deploy_url=None, deploy_domain=None)
    _released(app, client, team)
    h = team.editor.headers
    client.put(f"{team.url}/deploy/target", json={"kind": "hosted", "name": "shop-one"}, headers=h)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert not state["hosted"]["available"] and "YMER_DEPLOY_DOMAIN" in state["target"]["problem"]
    assert client.post(f"{team.url}/releases/1/deploy", headers=h).status_code == 409

    # Without app containers, a server app cannot be hosted (a static one could).
    _use(app, None, factory_apps="off")
    app.extensions["ymer_factory_apphost"] = None
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    failed = client.get(f"{team.url}/deploy", headers=h).get_json()["history"][0]
    assert failed["status"] == "failed" and "SSH" in failed["error"]


def test_a_tool_is_not_deployed(app, client, team):
    _use(app)
    _released(app, client, team, stack="python-cli")
    h = team.editor.headers
    client.put(f"{team.url}/deploy/target", json={"kind": "hosted", "name": "my-tool"}, headers=h)
    resp = client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert resp.status_code == 409 and "not deployed" in resp.get_json()["message"]


# --- SSH -------------------------------------------------------------------------------------


class FakeRemote:
    host_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeHostKey"

    def __init__(self, server: "FakeServer") -> None:
        self.server = server

    def run(self, command, *, stdin=None, timeout=120):
        self.server.commands.append(command)
        if stdin is not None:
            self.server.uploads.append(stdin)
        return self.server.answer(command)

    def http_status(self, port, path, *, timeout=10):
        self.server.asked.append((port, path))
        return self.server.status

    def close(self):
        self.server.closed += 1


class FakeClock:
    """Time that moves only when someone sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeServer:
    """A Docker host that keeps track of its containers by name and whether they run."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.uploads: list[bytes] = []
        self.asked: list[tuple[int, str]] = []
        self.closed = 0
        self.status: int | None = 200
        self.containers: dict[str, bool] = {}  # name -> running
        self.identities: dict[str, tuple[str, str | None]] = {}
        self.build_fails = False

    @property
    def running(self) -> bool:
        return any(self.containers.values())

    @staticmethod
    def container_id(name: str) -> str:
        return hashlib.sha256(name.encode()).hexdigest()

    def answer(self, command: str) -> tuple[int, str]:
        words = command.split()
        if command.startswith("docker version"):
            return 0, "27.3.1\n"
        if command.startswith("docker build"):
            return (1, "npm ERR!") if self.build_fails else (0, "Successfully built")
        if command.startswith("docker container inspect"):
            name = words[-1]
            if name not in self.containers:
                return 1, "No such container"
            if "--format" in words:
                image, generation = self.identities.get(name, ("unmanaged:latest", None))
                return 0, json.dumps([image, generation, self.containers[name]])
            return 0, "[]"
        if command.startswith("docker run"):
            name = words[words.index("--name") + 1]
            if name in self.containers:
                return 125, "Conflict. The container name is already in use"
            self.containers[name] = True
            generation = next(
                (word.split("=", 1)[1] for word in words if word.startswith("ymer.generation=")),
                None,
            )
            self.identities[name] = (words[-1], generation)
            return 0, "abc123"
        if command.startswith("docker inspect"):
            return 0, "true\n" if self.containers.get(words[-1]) else "false\n"
        if command.startswith("docker ps") and "--filter" in words:
            wanted = words[words.index("--filter") + 1].removeprefix("label=ymer.generation=")
            found = [n for n, (_image, made) in self.identities.items() if made == wanted]
            return 0, "".join(f"{self.container_id(name)}\n" for name in found)
        if command.startswith("docker rm -f"):
            ids = {self.container_id(name): name for name in self.containers}
            for word in words[3:]:  # names, or ids as docker ps gave them
                name = ids.get(word, word)
                self.containers.pop(name, None)
                self.identities.pop(name, None)
            return 0, ""
        if command.startswith("docker stop"):
            if words[-1] not in self.containers:
                return 1, "No such container"
            self.containers[words[-1]] = False
            return 0, ""
        if command.startswith("docker rename"):
            old, new = words[-2], words[-1]
            if old not in self.containers or new in self.containers:
                return 1, "Error response from daemon: rename failed"
            self.containers[new] = self.containers.pop(old)
            if old in self.identities:
                self.identities[new] = self.identities.pop(old)
            return 0, ""
        if command.startswith("docker start"):
            if words[-1] not in self.containers:
                return 1, "No such container"
            self.containers[words[-1]] = True
            return 0, ""
        if command.startswith("docker image ls"):
            return 0, ""
        return 0, ""

    def connect(self, target, settings):
        return FakeRemote(self)


def _ssh(app, server: FakeServer):
    def targets(kind):
        settings = app.extensions["ymer_settings"]
        if kind == "ssh":
            return SshTarget(settings, connect=server.connect)
        return HostedTarget(app.extensions.get("ymer_factory_apphost"), settings)

    _use(app, targets=targets)


def test_deploying_to_a_server_over_ssh(app, client, team, monkeypatch):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team, count=2)
    h = team.editor.headers
    body = {"kind": "ssh", "host": "10.1.2.3", "user": "deploy", "public_port": 8081}
    refused = client.put(f"{team.url}/deploy/target", json=body, headers=h)
    assert refused.status_code == 422 and "private" in refused.get_json()["message"]
    body["host"] = "8.8.8.8"
    state = client.put(f"{team.url}/deploy/target", json=body, headers=h).get_json()
    target = state["target"]
    # Ymer made a key: only its public half comes back.
    assert target["has_key"] and target["public_key"].startswith("ssh-ed25519 ")
    assert "PRIVATE" not in str(state) and target["url"] == "http://8.8.8.8:8081"
    assert target["host_key"] is None

    check = client.post(f"{team.url}/deploy/check", headers=h).get_json()
    assert check["ok"] and "27.3.1" in check["message"] and check["host_key_matches"]

    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["status"] == "live", state["history"][0]
    assert state["live"]["url"] == "http://8.8.8.8:8081"
    assert state["target"]["host_key"] == FakeRemote.host_key  # pinned on first use
    container, repo, volume = names(
        db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))
    )
    build = next(c for c in server.commands if c.startswith("docker build"))
    assert f"-t {repo}:r1-" in build and build.endswith(" -")
    with tarfile.open(fileobj=io.BytesIO(server.uploads[0])) as tar:
        sent = set(tar.getnames())
    assert "Dockerfile" in sent and "app/main.py" in sent  # the app plus what it ships
    run = next(c for c in server.commands if c.startswith("docker run"))
    assert f"--name {container}" in run and "--restart unless-stopped" in run
    assert "--publish 8081:8000" in run and f"--volume {volume}:/data" in run
    assert server.asked[-1] == (8081, "/docs") and server.closed >= 2

    # The stopped predecessor remains until the next fenced cutover or take-down.
    server.commands.clear()
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    assert f"docker rename {container} {container}-previous" in server.commands
    assert server.containers == {container: True, f"{container}-previous": False}
    assert client.get(f"{team.url}/deploy", headers=h).get_json()["live"]["release_number"] == 2

    # One that does not answer is removed, and the one before it starts again.
    server.commands.clear()
    server.status = 503
    monkeypatch.setattr(ssh_module, "time", FakeClock())
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["release_number"] == 2
    assert state["history"][0]["status"] == "failed"
    assert f"docker rename {container}-previous {container}" in server.commands
    assert f"docker start {container}" in server.commands

    # Taking it down removes the container on the server (its data volume stays).
    server.commands.clear()
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 409
    assert client.delete(f"{team.url}/deploy?confirm_reconcile=true", headers=h).status_code == 200
    assert server.commands == [f"docker rm -f {container}", f"docker rm -f {container}-previous"]


def test_ssh_failures_say_what_to_do(app, client, team):
    server = FakeServer()
    server.build_fails = True
    _ssh(app, server)
    _released(app, client, team)
    h = team.editor.headers
    body = {"kind": "ssh", "host": "8.8.8.8", "user": "deploy"}
    client.put(f"{team.url}/deploy/target", json=body, headers=h)
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    failed = client.get(f"{team.url}/deploy", headers=h).get_json()["history"][0]
    assert failed["status"] == "failed" and "did not build" in failed["error"]
    assert "npm ERR!" in failed["log"]
    assert not any(c.startswith("docker run") for c in server.commands)

    # A pasted key is checked, and a passphrase-protected or broken one refused.
    bad = client.put(
        f"{team.url}/deploy/target", json=body | {"private_key": "-----BEGIN junk"}, headers=h
    )
    assert bad.status_code == 422
    good = secrets.generate()
    state = client.put(
        f"{team.url}/deploy/target", json=body | {"private_key": good}, headers=h
    ).get_json()
    assert state["target"]["public_key"].split()[:2] == secrets.public_line(good).split()[:2]
    # Forgetting the pinned host key.
    target = db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))
    target.ssh_host_key = "ssh-ed25519 AAAA"
    db_session.commit()
    state = client.put(
        f"{team.url}/deploy/target", json=body | {"forget_host_key": True}, headers=h
    ).get_json()
    assert state["target"]["host_key"] is None


def _ssh_target(client, team, **more):
    body = {"kind": "ssh", "host": "8.8.8.8", "user": "deploy", **more}
    resp = client.put(f"{team.url}/deploy/target", json=body, headers=team.editor.headers)
    assert resp.status_code == 200, resp.get_json()
    return db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))


def test_the_host_key_is_pinned_even_when_the_deploy_fails(app, client, team):
    server = FakeServer()
    server.build_fails = True
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team)
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    target = db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))
    assert target.ssh_host_key == FakeRemote.host_key


class BrokenServer(FakeServer):
    """A server where, once armed, one command times out (raises) or fails."""

    def __init__(self, raises: str = "", fails: str = "") -> None:
        super().__init__()
        self.raises, self.fails, self.armed = raises, fails, False

    def answer(self, command):
        if self.armed and self.raises and command.startswith(self.raises):
            raise deploy.DeployError("A command on the server took longer than 120s.")
        if self.armed and self.fails and command.startswith(self.fails):
            return 1, "port is already allocated"
        return super().answer(command)


def _live_then_armed(app, client, team, server):
    """Release 1 live on the server, then the server armed for the second deploy."""
    _ssh(app, server)
    _released(app, client, team)
    container, _repo, _volume = names(_ssh_target(client, team))
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    server.armed = True
    server.commands.clear()
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    rows = db_session.query(FactoryDeployment).order_by(FactoryDeployment.created_at).all()
    return container, rows


def test_ssh_brings_the_previous_release_back_when_cutover_raises(app, client, team):
    server = BrokenServer(raises="docker run")
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and "running again" in second.error
    assert first.status == "live"
    assert server.containers == {container: True}


def test_ssh_brings_it_back_when_the_stop_itself_fails(app, client, team):
    server = BrokenServer(raises="docker rename")
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and "running again" in second.error
    assert server.containers == {container: True}


class CrashAfterReady(BrokenServer):
    """A server where, once armed, the new release answers and then exits: it is no
    longer running when its identity is checked after the cutover."""

    def answer(self, command):
        words = command.split()
        if self.armed and command.startswith("docker run"):
            self.started = words[words.index("--name") + 1]
        identity = command.startswith("docker container inspect --format")
        if self.armed and identity and words[-1] == getattr(self, "started", None):
            self.containers[words[-1]] = False
        return super().answer(command)


def test_ssh_brings_it_back_when_the_new_release_fails_its_last_check(app, client, team):
    server = CrashAfterReady()
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and "could not be verified" in second.error
    assert "running again" in second.error
    assert first.status == "live"
    assert server.containers == {container: True}
    assert server.identities[container][1] == str(first.id)  # the release before it


class ReplacedAfterReady(BrokenServer):
    """A server where, once armed, someone else puts a container of their own under the
    app's name right after the new release has answered."""

    def answer(self, command):
        words = command.split()
        result = super().answer(command)
        if self.armed and command.startswith("docker run"):
            self.identities[words[words.index("--name") + 1]] = ("other:latest", "not-ours")
        return result


def test_ssh_leaves_a_container_it_did_not_start_when_the_last_check_fails(app, client, team):
    server = ReplacedAfterReady()
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and "could not be verified" in second.error
    assert second.stop_reason == deploy.RECONCILE_REQUIRED
    # Not this deploy's to remove: the server is left as it is, and the error says so.
    assert f"docker rm -f {container}" not in server.commands
    assert server.identities[container] == ("other:latest", "not-ours")
    assert server.containers == {container: True, f"{container}-previous": False}
    assert server.identities[f"{container}-previous"][1] == str(first.id)
    assert "did not start" in second.error and f"{container}-previous" in second.error
    assert "running again" not in second.error
    # Reconciling is still the way on, and it clears both names as before.
    server.armed = False
    response = client.delete(
        f"{team.url}/deploy?confirm_reconcile=true", headers=team.editor.headers
    )
    assert response.status_code == 200
    assert server.containers == {}


class IdentityUnreadable(ReplacedAfterReady):
    """A server where, once the new release has been started, Docker answers the question
    of which container holds a name with an error (``blind``), and where someone else may
    have taken the app's name meanwhile (``replaced``)."""

    def __init__(self, replaced: bool = False, fails: str = "", says: str = "") -> None:
        BrokenServer.__init__(self, fails=fails)
        self.replaced, self.says, self.blind = replaced, says, False

    def answer(self, command):
        if self.blind and command.startswith("docker container inspect --format"):
            return 1, "Cannot connect to the Docker daemon"
        if self.blind and self.says and command.startswith("docker ps"):
            return 0, self.says
        result = (ReplacedAfterReady if self.replaced else BrokenServer).answer(self, command)
        if self.armed and command.startswith("docker run"):
            self.blind = True
        return result


def test_ssh_brings_it_back_when_docker_no_longer_says_what_holds_the_name(
    app, client, team, caplog
):
    server = IdentityUnreadable()
    with caplog.at_level("WARNING", logger="ymer.factory.deploy.ssh"):
        container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and "Could not verify" in second.error
    # The new release went by the label this deploy gave it, never by the app's name.
    new = FakeServer.container_id(container)
    listed = f"docker ps --all --quiet --no-trunc --filter label=ymer.generation={second.id}"
    assert listed in server.commands and f"docker rm -f {new}" in server.commands
    assert f"docker rm -f {container}" not in server.commands
    assert "running again" in second.error
    assert server.containers == {container: True}
    assert server.identities[container][1] == str(first.id)  # the release before it
    assert "removing what this deploy started by its label instead (1 found)" in caplog.text
    assert str(second.id) in caplog.text


def test_ssh_leaves_a_container_it_cannot_identify_and_did_not_label(app, client, team):
    server = IdentityUnreadable(replaced=True)
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and second.stop_reason == deploy.RECONCILE_REQUIRED
    # Nothing carries this deploy's label, so nothing was removed, renamed or started.
    after = server.commands[server.commands.index(_started(server)) + 1 :]
    assert not [c for c in after if c.startswith(("docker rm", "docker rename", "docker start"))]
    assert server.identities[container] == ("other:latest", "not-ours")
    assert server.containers == {container: True, f"{container}-previous": False}
    assert server.identities[f"{container}-previous"][1] == str(first.id)
    assert "did not start" in second.error and f"{container}-previous" in second.error
    assert "running again" not in second.error


def _started(server: FakeServer) -> str:
    return next(c for c in server.commands if c.startswith("docker run"))


@pytest.mark.parametrize(
    "broken",
    [{"fails": "docker ps"}, {"says": "WARNING: Error loading config file\n"}],
    ids=["refused", "unreadable"],
)
def test_ssh_says_so_when_it_could_not_tell_what_to_undo(app, client, team, caplog, broken):
    server = IdentityUnreadable(**broken)
    with caplog.at_level("WARNING", logger="ymer.factory.deploy.ssh"):
        container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and second.stop_reason == deploy.RECONCILE_REQUIRED
    # Tried on the connection it had and on a new one, and changed nothing on the server.
    after = server.commands[server.commands.index(_started(server)) + 1 :]
    assert len([c for c in after if c.startswith("docker ps")]) == 2
    assert not [c for c in after if c.startswith(("docker rm", "docker rename", "docker start"))]
    assert server.containers == {container: True, f"{container}-previous": False}
    assert server.identities[container][1] == str(second.id)
    # The person is told exactly that, not that starting the old release "failed".
    assert f"did not say which container is there as {container}" in second.error
    assert "removed nothing and did not start the release before it again" in second.error
    assert f"kept, stopped, as {container}-previous" in second.error
    assert "reconcile the deployment" in second.error
    assert "Starting the release before it again failed" not in second.error
    assert "the failed cutover was not undone" in caplog.text and str(second.id) in caplog.text
    # Reconciling is the way on.
    server.blind = False
    response = client.delete(
        f"{team.url}/deploy?confirm_reconcile=true", headers=team.editor.headers
    )
    assert response.status_code == 200
    assert server.containers == {}


class DaemonGone(IdentityUnreadable):
    """Like IdentityUnreadable, and whether a name is held at all is not said either."""

    def answer(self, command):
        if self.blind and command.startswith("docker container inspect"):
            return 1, "Error response from daemon: Cannot connect to the Docker daemon"
        return super().answer(command)


def test_ssh_does_not_say_nothing_runs_when_docker_did_not_say(app, client, team):
    # A first deploy: someone else's container took the name, nothing carries this
    # deploy's label, and Docker does not answer whether the name is still held.
    server = DaemonGone(replaced=True)
    _ssh(app, server)
    _released(app, client, team)
    container, _repo, _volume = names(_ssh_target(client, team))
    server.armed = True
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    (only,) = db_session.query(FactoryDeployment).all()
    assert only.status == "failed" and only.stop_reason == deploy.RECONCILE_REQUIRED
    assert server.containers == {container: True}  # the other container still runs
    assert "nothing runs now" not in only.error
    assert f"did not say whether a container is there as {container}" in only.error
    assert "reconcile the deployment" in only.error


class LostAfterRemoval(IdentityUnreadable):
    """Like IdentityUnreadable, where the first undo removes the new release and then
    loses the connection, and on the new connection Docker refuses to list it."""

    def __init__(self) -> None:
        super().__init__()
        self.removed = False

    def answer(self, command):
        if self.removed and command.startswith("docker ps"):
            return 1, "Cannot connect to the Docker daemon"
        result = super().answer(command)
        if self.blind and command.startswith("docker rm -f") and not self.removed:
            self.removed = True
            raise deploy.DeployError("The SSH connection failed: connection reset")
        return result


def test_ssh_does_not_say_it_removed_nothing_after_an_undo_that_lost_its_connection(
    app, client, team
):
    server = LostAfterRemoval()
    container, (first, second) = _live_then_armed(app, client, team, server)
    assert second.status == "failed" and second.stop_reason == deploy.RECONCILE_REQUIRED
    # The first try removed the new release before the connection was lost.
    assert server.containers == {f"{container}-previous": False}
    assert "removed nothing" not in second.error
    assert "may already have removed the new release" in second.error
    assert f"kept, stopped, as {container}-previous" in second.error
    assert "reconcile the deployment" in second.error


def test_ssh_says_when_the_previous_release_could_not_start_again(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    container, (_first, second) = _live_then_armed(app, client, team, server)
    assert "failed" in second.error and f"kept on the server as {container}" in second.error
    assert server.containers == {container: False}


def test_ssh_puts_a_release_left_aside_back_before_the_next_deploy(app, client, team):
    server = BrokenServer()
    container, _rows = _live_then_armed(app, client, team, server)
    # As if a deploy died between setting the old release aside and starting the new.
    server.containers = {f"{container}-previous": False}
    server.identities = {f"{container}-previous": server.identities[container]}
    server.commands.clear()
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    assert f"docker rename {container}-previous {container}" in server.commands
    assert server.containers == {container: True, f"{container}-previous": False}


def test_ssh_without_tunnels_asks_with_curl_on_the_server(app, client, team, monkeypatch):
    class NoTunnels(FakeServer):
        probe = "200"

        def answer(self, command):
            if command.startswith("if command -v curl"):
                return 0, self.probe
            return super().answer(command)

    server = NoTunnels()

    def refuse(self, port, path, *, timeout=10):
        raise deploy.DeployError("no tunnels")

    monkeypatch.setattr(FakeRemote, "http_status", refuse)
    monkeypatch.setattr(ssh_module, "time", FakeClock())
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    assert client.get(f"{team.url}/deploy", headers=h).get_json()["live"]["release_number"] == 1

    # A server with neither curl nor wget cannot vouch for the app: it is not promoted.
    server.probe = "no-client"
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["live"]["release_number"] == 1
    assert "AllowTcpForwarding" in state["history"][0]["log"] + state["history"][0]["error"]


def test_deploys_wait_their_turn_and_take_down_waits_for_a_running_one(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    first = client.post(f"{team.url}/releases/1/deploy", headers=h).get_json()["deploying"]
    # Another release while one is queued takes its place.
    second = client.post(f"{team.url}/releases/2/deploy", headers=h)
    assert second.status_code == 202 and second.get_json()["deploying"]["id"] == first["id"]
    assert second.get_json()["deploying"]["release_number"] == 2
    # Once one runs, another waits behind it and is not claimed meanwhile.
    held = deploy.claim_next(db_session)
    behind = client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert behind.status_code == 202
    assert behind.get_json()["deploying"]["id"] != str(held.deployment_id)
    assert deploy.claim_next(db_session) is None
    # Only the worker holding the claim runs it.
    from ymer.factory.runner import deploy_targets_for

    targets = deploy_targets_for(app)
    settings = app.extensions["ymer_settings"]
    deploy.execute(db_session, held.deployment_id, targets, settings)  # not claimable
    assert not server.commands

    # Taking the app down waits for the running deploy (both would act on one container).
    refused = client.delete(f"{team.url}/deploy", headers=h)
    assert refused.status_code == 409 and "running" in refused.get_json()["message"]
    deploy.execute(db_session, held, targets, settings)
    statuses = {r.status for r in db_session.query(FactoryDeployment).all()}
    assert statuses == {"live", "queued"}
    # Then it takes the app down and cancels the one waiting.
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 200
    assert {r.status for r in db_session.query(FactoryDeployment).all()} == {"stopped"}
    assert not server.running


def test_a_deploy_given_up_on_does_not_go_live_later(app, client, team):
    from ymer.factory.runner import deploy_targets_for

    class GivenUpMeanwhile(FakeServer):
        def answer(self, command):
            if command.startswith("docker build"):
                row = db_session.get(FactoryDeployment, held.deployment_id)
                row.status, row.stop_reason = "failed", "worker lost"
                db_session.commit()
            return super().answer(command)

    server = GivenUpMeanwhile()
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team)
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    held = deploy.claim_next(db_session)
    deploy.execute(db_session, held, deploy_targets_for(app), app.extensions["ymer_settings"])
    row = db_session.get(FactoryDeployment, held.deployment_id)
    assert row.status == "failed" and "given up on" in row.log
    assert not server.running
    assert not any(c.startswith("docker run") for c in server.commands)
    assert not any(c.startswith("docker stop") for c in server.commands)


def test_a_factory_with_a_running_app_cannot_be_deleted(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    page_url = f"{team.base}/pages/{team.factory['id']}"
    refused = client.delete(page_url, headers=team.owner.headers)
    assert refused.status_code == 409 and "Take it down" in refused.get_json()["message"]
    assert client.delete(team.base, headers=team.owner.headers).status_code == 409
    client.delete(f"{team.url}/deploy", headers=h)
    assert client.delete(page_url, headers=team.owner.headers).status_code == 204


def test_the_public_port_cannot_change_under_a_live_app(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team, public_port=8080)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    body = {"kind": "ssh", "host": "8.8.8.8", "user": "deploy", "public_port": 8081}
    assert client.put(f"{team.url}/deploy/target", json=body, headers=h).status_code == 409


def test_deploy_keys_survive_a_secret_rotation(app, client, team):
    settings = app.extensions["ymer_settings"].model_copy(
        update={"ai_credential_secret": None, "secret_key": "a" * 40}
    )
    target = FactoryDeployTarget(factory_id=uuid.UUID(team.factory["id"]), kind="ssh")
    key = secrets.generate()
    target.ssh_key_encrypted = secrets.encrypt(settings, target.factory_id, key)
    db_session.add(target)
    db_session.commit()
    rotated = settings.model_copy(update={"secret_key": "b" * 40})
    with pytest.raises(deploy.DeployError, match="YMER_DEPLOY_SECRET_PREVIOUS"):
        secrets.decrypt(rotated, target)
    carried = rotated.model_copy(update={"deploy_secret_previous": "a" * 40})
    before = target.ssh_key_encrypted
    assert secrets.decrypt(carried, target) == key
    assert target.ssh_key_encrypted == before  # reading never rewrites it
    assert secrets.rekey(db_session, carried) == (1, 0)
    db_session.expire_all()
    target = db_session.get(FactoryDeployTarget, target.factory_id)
    assert secrets.decrypt(rotated, target) == key  # saved with the new secret
    assert secrets.rekey(db_session, carried) == (0, 0)


# --- the customer accepts ----------------------------------------------------------------------


def test_accepting_a_release_deploys_it(app, client, shop):
    _use(app)
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    client.post(f"{factory}/customer/accept", headers=h)
    client.patch(f"{factory}/customer", json={"require_signoff": False}, headers=h)
    data = client.post(f"{factory}/brief", headers=h).get_json()["factory"]
    for q in data["questions"]:
        client.patch(f"{factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    client.post(f"{factory}/approve", headers=h)
    client.post(f"{factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{factory}/approve-plan", headers=h)
    client.post(f"{factory}/runs", headers=h)
    work_once(app)
    client.post(f"{factory}/releases", json={}, headers=h)
    assert client.get(portal).get_json()["project"]["live"] is None

    target = {"kind": "hosted", "name": "acme-shop", "auto_on_accept": True}
    assert client.put(f"{factory}/deploy/target", json=target, headers=h).status_code == 200
    project = client.post(f"{portal}/releases/1/accept", json={}).get_json()["project"]
    assert project["live"]["deploying_release"] == 1 and project["live"]["url"] is None
    work_deploys_once(app)
    live = client.get(portal).get_json()["project"]["live"]
    assert live["url"] == "http://acme-shop.app.test" and live["release_number"] == 1
    row = db_session.query(FactoryDeployment).one()
    assert row.customer_id is not None and row.started_by_id is None
    state = client.get(f"{factory}/deploy", headers=h).get_json()
    assert state["live"]["by_customer"]
    # Accepting it again does not deploy it again.
    client.post(f"{portal}/releases/1/accept", json={})
    assert db_session.query(FactoryDeployment).count() == 1


# --- for real: Docker on this machine, and a server over SSH ---------------------------------


def _docker_or_skip():
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        pytest.skip("Docker is not installed")
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        pytest.skip("The Docker daemon is not running")


@pytest.mark.live
def test_live_a_server_app_is_hosted_in_docker(app, client, team):
    """Builds the FastAPI release's own image, runs it as a deployed app and opens it through
    the deploy proxy; then replaces it with release 2 and takes it down."""
    import os
    import subprocess

    from ymer.factory.apps.docker import DockerAppHost

    _docker_or_skip()
    network = os.environ.get("YMER_TEST_IMAGE_NETWORK", "default")
    host = DockerAppHost(build_network=network)
    _use(app, host, factory_image_network=network)
    _released(app, client, team, count=2)
    try:
        h = team.editor.headers
        client.put(
            f"{team.url}/deploy/target", json={"kind": "hosted", "name": "live-api"}, headers=h
        )
        client.post(f"{team.url}/releases/1/deploy", headers=h)
        assert work_deploys_once(app) is True
        state = client.get(f"{team.url}/deploy", headers=h).get_json()
        assert state["live"] and state["live"]["status"] == "live", state["history"][0]
        first = db_session.query(FactoryDeployment).filter_by(status="live").one()
        base = "http://live-api.app.test"
        docs = app.test_client().get("/docs", base_url=base)
        assert docs.status_code == 200 and b"swagger" in docs.data.lower()

        def inspect(name: str, fmt: str) -> str:
            return subprocess.run(
                ["docker", "inspect", "--format", fmt, name], capture_output=True, text=True
            ).stdout.strip()

        assert inspect(first.handle, "{{.HostConfig.RestartPolicy.Name}}") == "unless-stopped"
        assert "/data" in inspect(first.handle, "{{range .Mounts}}{{.Destination}}{{end}}")

        client.post(f"{team.url}/releases/2/deploy", headers=h)
        assert work_deploys_once(app) is True
        state = client.get(f"{team.url}/deploy", headers=h).get_json()
        assert state["live"]["release_number"] == 2, state["history"][0]
        assert inspect(first.handle, "{{.State.Running}}") == ""  # removed
        assert app.test_client().get("/docs", base_url=base).status_code == 200

        second = db_session.query(FactoryDeployment).filter_by(status="live").one()
        client.delete(f"{team.url}/deploy", headers=h)
        assert inspect(second.handle, "{{.State.Running}}") == ""
        assert app.test_client().get("/docs", base_url=base).status_code == 404
    finally:
        # Also when an assertion failed: no restartable container or volume is left.
        names_left = subprocess.run(
            ["docker", "ps", "-aq", "--filter", "name=ymer-deploy-live-api-"],
            capture_output=True,
            text=True,
        ).stdout.split()
        if names_left:
            subprocess.run(["docker", "rm", "-f", *names_left], capture_output=True)
        factory_hex = uuid.UUID(team.factory["id"]).hex[:12]
        subprocess.run(
            ["docker", "volume", "rm", "-f", f"ymer-deploy-{factory_hex}-data"],
            capture_output=True,
        )


@pytest.mark.live
def test_live_deploy_to_a_server_over_ssh(app, client, team):
    """YMER_TEST_SSH_DEPLOY=user@host:port and YMER_TEST_SSH_KEY_FILE: a server with Docker
    that accepts that key. Deploys a static app twice (the second replaces the first),
    checks it answers on the server, then takes it down."""
    import os
    import subprocess
    import urllib.request

    where = os.environ.get("YMER_TEST_SSH_DEPLOY")
    key_file = os.environ.get("YMER_TEST_SSH_KEY_FILE")
    if not where or not key_file:
        pytest.skip("Set YMER_TEST_SSH_DEPLOY and YMER_TEST_SSH_KEY_FILE")
    user, _, rest = where.partition("@")
    host, _, port = rest.partition(":")
    _use(app, factory_deploy_ssh_allow_private=True)
    _released(app, client, team, stack="static-web", count=2)
    h = team.editor.headers
    public_port = int(os.environ.get("YMER_TEST_SSH_PUBLIC_PORT", "18080"))
    body = {
        "kind": "ssh",
        "host": host,
        "port": int(port or 22),
        "user": user,
        "public_port": public_port,
        "private_key": Path(key_file).read_text(),
    }
    resp = client.put(f"{team.url}/deploy/target", json=body, headers=h)
    assert resp.status_code == 200, resp.get_json()
    check = client.post(f"{team.url}/deploy/check", headers=h).get_json()
    assert check["ok"], check

    target = db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))
    container, _repo, volume = names(target)
    try:
        for number in (1, 2):
            client.post(f"{team.url}/releases/{number}/deploy", headers=h)
            assert work_deploys_once(app) is True
            state = client.get(f"{team.url}/deploy", headers=h).get_json()
            assert state["live"] and state["live"]["release_number"] == number, state["history"][0]
        assert state["target"]["host_key"]  # pinned on the first deploy
        assert "answered 200" in state["history"][0]["log"]
        if host in ("127.0.0.1", "localhost"):
            with urllib.request.urlopen(f"http://127.0.0.1:{public_port}/") as page:
                assert page.status == 200 and b"<" in page.read()
        assert client.delete(f"{team.url}/deploy", headers=h).status_code == 200
        if host in ("127.0.0.1", "localhost"):
            gone = subprocess.run(["docker", "inspect", container], capture_output=True)
            assert gone.returncode != 0
    finally:
        if host in ("127.0.0.1", "localhost"):
            # Also when an assertion failed: free the public port for the next run.
            subprocess.run(
                ["docker", "rm", "-f", container, f"{container}-previous"], capture_output=True
            )
            subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)


def test_uncertain_ssh_cutover_blocks_queue_and_deletion(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    _, (_, failed) = _live_then_armed(app, client, team, server)
    h = team.editor.headers
    assert failed.stop_reason == deploy.RECONCILE_REQUIRED
    state = client.get(f"{team.url}/deploy", headers=h).get_json()
    assert state["reconciliation_required"]
    assert client.post(f"{team.url}/releases/1/deploy", headers=h).status_code == 409
    changed = client.put(
        f"{team.url}/deploy/target",
        headers=h,
        json={"kind": "ssh", "host": "8.8.8.8", "user": "deploy"},
    )
    assert changed.status_code == 409
    page_url = f"{team.base}/pages/{team.factory['id']}"
    assert client.delete(page_url, headers=team.owner.headers).status_code == 409
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 409
    server.armed = False
    response = client.delete(f"{team.url}/deploy?confirm_reconcile=true", headers=h)
    assert response.status_code == 200
    assert not response.get_json()["reconciliation_required"]
    assert not server.running
    assert client.post(f"{team.url}/releases/1/deploy", headers=h).status_code == 202


def _gone(app, server: FakeServer) -> None:
    """The server no longer exists: every connection to it fails."""

    def refuse(target, settings):
        raise deploy.DeployError("Could not connect to the server: No route to host")

    server.connect = refuse
    _ssh(app, server)


def test_an_owner_can_give_up_an_uncertain_cutover_on_a_server_that_is_gone(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    container, (first, failed) = _live_then_armed(app, client, team, server)
    assert failed.stop_reason == deploy.RECONCILE_REQUIRED
    first_id, failed_id = first.id, failed.id
    _gone(app, server)
    editor, owner = team.editor.headers, team.owner.headers
    url = f"{team.url}/deploy"
    page_url = f"{team.base}/pages/{team.factory['id']}"
    # Reconciling still means removing the containers, which nothing can do now.
    assert client.delete(f"{url}?confirm_reconcile=true", headers=editor).status_code == 409
    assert client.delete(page_url, headers=owner).status_code == 409
    # Giving the server up is the workspace owner's call, and asked for in so many words.
    give_up = f"{url}?confirm_reconcile=true&abandon_remote=true"
    assert client.delete(give_up, headers=editor).status_code == 403
    assert client.delete(f"{url}?abandon_remote=true", headers=owner).status_code == 409
    asked = len(server.commands)
    response = client.delete(give_up, headers=owner)
    assert response.status_code == 200, response.get_json()
    state = response.get_json()
    assert not state["reconciliation_required"] and state["live"] is None
    assert len(server.commands) == asked  # the server was not asked anything
    failed = db_session.get(FactoryDeployment, failed_id)
    first = db_session.get(FactoryDeployment, first_id)
    assert failed.status == "failed" and failed.stop_reason == deploy.ABANDONED
    assert first.status == "stopped" and first.stop_reason == deploy.ABANDONED
    # The record says what may be left behind, and where.
    assert container in failed.log and f"{container}-data" in failed.log
    assert "8.8.8.8" in failed.log
    event = db_session.query(AuditEvent).filter_by(action="factory.deploy_abandon").one()
    assert event.actor_id == team.owner.id and event.details["host"] == "8.8.8.8"
    # Nothing is locked any more: the app can move to another server, or be deleted.
    moved = client.put(
        f"{url}/target", headers=editor, json={"kind": "ssh", "host": "8.8.4.4", "user": "deploy"}
    )
    assert moved.status_code == 200
    assert client.delete(page_url, headers=owner).status_code in (200, 204)


def test_an_operator_can_give_a_server_up_from_the_command_line(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    _live_then_armed(app, client, team, server)
    _gone(app, server)
    factory_id = team.factory["id"]
    runner = app.test_cli_runner()
    unsure = runner.invoke(args=["deploy-abandon", factory_id], input="n\n")
    assert unsure.exit_code != 0
    assert deploy.reconciliation_required(db_session, uuid.UUID(factory_id))
    done = runner.invoke(args=["deploy-abandon", factory_id, "--yes"])
    assert done.exit_code == 0, done.output
    assert "Closed 2 deployment(s)" in done.output and "8.8.8.8" in done.output
    assert not deploy.reconciliation_required(db_session, uuid.UUID(factory_id))
    event = db_session.query(AuditEvent).filter_by(action="factory.deploy_abandon").one()
    assert event.actor_id is None and event.details["by"] == "cli"
    again = runner.invoke(args=["deploy-abandon", factory_id, "--yes"])
    assert again.exit_code == 0 and "nothing changed" in again.output
    missing = runner.invoke(args=["deploy-abandon", str(uuid.uuid4()), "--yes"])
    assert missing.exit_code != 0 and "no factory" in missing.output
    page_url = f"{team.base}/pages/{factory_id}"
    assert client.delete(page_url, headers=team.owner.headers).status_code in (200, 204)


def test_giving_a_server_up_waits_for_a_running_deploy_and_needs_ssh(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team)
    owner = team.owner.headers
    give_up = f"{team.url}/deploy?confirm_reconcile=true&abandon_remote=true"
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    held = deploy.claim_next(db_session)
    # A worker holds the deploy: its claim is not taken from under it.
    running = client.delete(give_up, headers=owner)
    assert running.status_code == 409 and "running" in running.get_json()["message"]
    row = db_session.get(FactoryDeployment, held.deployment_id)
    assert row.status == "deploying" and row.lease_token == held.token
    from ymer.factory.runner import deploy_targets_for

    deploy.execute(db_session, held, deploy_targets_for(app), app.extensions["ymer_settings"])
    assert db_session.get(FactoryDeployment, held.deployment_id).status == "live"
    # A live app on a server that is gone is the same dead end, and has the same way out.
    _gone(app, server)
    assert client.delete(f"{team.url}/deploy", headers=owner).status_code == 409
    assert client.delete(give_up, headers=owner).status_code == 200
    assert deploy.live_deployment(db_session, uuid.UUID(team.factory["id"])) is None


def test_a_take_down_refused_for_a_running_deploy_says_which_refusal_it_is(app, client, team):
    # The page offers to stop tracking the app after a take-down that failed, but not
    # after this refusal. It cannot tell the two apart by a sentence, so the answer names
    # its reason.
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team)
    _ssh_target(client, team)
    owner = team.owner.headers
    take_down = f"{team.url}/deploy"
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    held = deploy.claim_next(db_session)
    for url in (take_down, f"{take_down}?confirm_reconcile=true&abandon_remote=true"):
        refused = client.delete(url, headers=owner)
        assert refused.status_code == 409 and "running" in refused.get_json()["message"]
        assert refused.get_json()["reason"] == "deploy_running"
    from ymer.factory.runner import deploy_targets_for

    deploy.execute(db_session, held, deploy_targets_for(app), app.extensions["ymer_settings"])
    # A server that does not answer is a failure of another kind, without that reason.
    _gone(app, server)
    failed = client.delete(take_down, headers=owner)
    assert failed.status_code == 409 and "reason" not in failed.get_json()


def test_a_hosted_app_cannot_be_given_up(app, client, team):
    _use(app)
    _released(app, client, team, stack="static-web")
    h = team.owner.headers
    target = client.put(
        f"{team.url}/deploy/target", json={"kind": "hosted", "name": "kept"}, headers=h
    )
    assert target.status_code == 200, target.get_json()
    assert client.post(f"{team.url}/releases/1/deploy", headers=h).status_code == 202
    work_deploys_once(app)
    factory_id = uuid.UUID(team.factory["id"])
    assert deploy.live_deployment(db_session, factory_id) is not None
    refused = client.delete(
        f"{team.url}/deploy?confirm_reconcile=true&abandon_remote=true", headers=h
    )
    assert refused.status_code == 409
    assert deploy.live_deployment(db_session, factory_id) is not None


def test_a_rekeyed_server_is_reconciled_after_its_host_key_is_forgotten(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    _live_then_armed(app, client, team, server)
    h = team.editor.headers
    same = {"kind": "ssh", "host": "8.8.8.8", "user": "deploy"}

    def target():
        return db_session.get(FactoryDeployTarget, uuid.UUID(team.factory["id"]))

    assert target().ssh_host_key == FakeRemote.host_key
    key = target().ssh_key_encrypted
    # The app may not move while its cutover is uncertain, with or without a new key.
    moved = client.put(
        f"{team.url}/deploy/target", headers=h, json={**same, "host": "8.8.4.4", "new_key": True}
    )
    assert moved.status_code == 409
    # How Ymer reaches the same server may change, so that it can be reconciled at all.
    forgot = client.put(
        f"{team.url}/deploy/target", headers=h, json={**same, "forget_host_key": True}
    )
    assert forgot.status_code == 200, forgot.get_json()
    assert forgot.get_json()["reconciliation_required"]
    assert target().ssh_host_key is None and target().ssh_key_encrypted == key
    rekeyed = client.put(f"{team.url}/deploy/target", headers=h, json={**same, "new_key": True})
    assert rekeyed.status_code == 200
    assert target().ssh_key_encrypted != key
    server.armed = False
    response = client.delete(f"{team.url}/deploy?confirm_reconcile=true", headers=h)
    assert response.status_code == 200
    assert not response.get_json()["reconciliation_required"] and not server.running


def test_a_repair_while_uncertain_changes_nothing_but_how_the_server_is_reached(app, client, team):
    server = BrokenServer(raises="docker run", fails="docker start")
    _live_then_armed(app, client, team, server)
    h = team.editor.headers
    factory_id = uuid.UUID(team.factory["id"])
    target = db_session.get(FactoryDeployTarget, factory_id)
    # As if both had been set before the cutover (the live deployment follows the address).
    target.public_url, target.auto_on_accept = "https://app.example.com", True
    deploy.live_deployment(db_session, factory_id).url = "https://app.example.com"
    db_session.commit()
    same = {
        "kind": "ssh",
        "host": "8.8.8.8",
        "user": "deploy",
        "public_url": "https://app.example.com",
        "auto_on_accept": True,
    }
    key = target.ssh_key_encrypted
    # The address people open and deploying on acceptance are not part of a repair.
    for change in (
        {"public_url": "https://other.example.com"},
        {"public_url": None},
        {"auto_on_accept": False},
    ):
        for repair in ({"forget_host_key": True}, {"new_key": True}):
            refused = client.put(
                f"{team.url}/deploy/target", headers=h, json={**same, **change, **repair}
            )
            assert refused.status_code == 409, (change, repair)
    db_session.expire_all()
    target = db_session.get(FactoryDeployTarget, factory_id)
    assert (target.public_url, target.auto_on_accept) == ("https://app.example.com", True)
    assert target.ssh_host_key == FakeRemote.host_key and target.ssh_key_encrypted == key
    assert deploy.live_deployment(db_session, factory_id).url == "https://app.example.com"
    # The repair itself, with everything else as it is, still goes through.
    forgot = client.put(
        f"{team.url}/deploy/target", headers=h, json={**same, "forget_host_key": True}
    )
    assert forgot.status_code == 200, forgot.get_json()
    db_session.expire_all()
    target = db_session.get(FactoryDeployTarget, factory_id)
    assert target.ssh_host_key is None
    assert (target.public_url, target.auto_on_accept) == ("https://app.example.com", True)
    assert deploy.live_deployment(db_session, factory_id).url == "https://app.example.com"


@pytest.mark.parametrize("left", ["hosted", "none"])
def test_an_uncertain_ssh_cutover_can_be_given_up_without_its_ssh_target(app, client, team, left):
    # The API never lets the target move while a cutover is uncertain, so this state
    # comes from a repair by hand in the database. It must not be a dead end either.
    server = BrokenServer(raises="docker run", fails="docker start")
    _live_then_armed(app, client, team, server)
    factory_id = uuid.UUID(team.factory["id"])
    target = db_session.get(FactoryDeployTarget, factory_id)
    if left == "hosted":
        target.kind, target.name = "hosted", "moved-by-hand"
    else:
        db_session.delete(target)
    db_session.commit()
    owner = team.owner.headers
    url = f"{team.url}/deploy"
    reconcile = client.delete(f"{url}?confirm_reconcile=true", headers=owner)
    assert reconcile.status_code == 409
    assert "manually" in reconcile.get_json()["message"]
    asked = len(server.commands)
    gave_up = client.delete(f"{url}?confirm_reconcile=true&abandon_remote=true", headers=owner)
    assert gave_up.status_code == 200, gave_up.get_json()
    assert not gave_up.get_json()["reconciliation_required"]
    assert len(server.commands) == asked
    rows = db_session.query(FactoryDeployment).filter_by(factory_id=factory_id).all()
    assert {row.stop_reason for row in rows} == {deploy.ABANDONED}
    # The record does not name a server the rows were not on.
    assert all("moved-by-hand" not in row.log and "its server" in row.log for row in rows)
    event = db_session.query(AuditEvent).filter_by(action="factory.deploy_abandon").one()
    assert event.details["host"] is None


# --- what the team closed is not deployed by itself --------------------------------------------


def _closed(team, number: int, since=None) -> bool:
    """Whether the team decided about this release (or a newer one): it was live, or a
    person closed its deploy, or stopped any deploy of the app from ``since`` on.
    ``ymer.billing`` asks before it deploys by itself."""
    db_session.expire_all()
    factory_id = uuid.UUID(team.factory["id"])
    return deploy.went_live_or_closed(db_session, factory_id, number, since=since)


def test_a_deploy_stopped_while_it_waited_was_closed_and_a_failed_one_was_not(app, client, team):
    server = FakeServer()
    server.build_fails = True
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    assert not _closed(team, 1)
    # Waiting, and then failed by itself: nobody decided anything about it.
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert not _closed(team, 1)
    work_deploys_once(app)
    assert db_session.query(FactoryDeployment).one().status == "failed"
    assert not _closed(team, 1)
    # Stopped by a person while it waited: closed, though it was never live.
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 200
    rows = db_session.query(FactoryDeployment).all()
    assert sorted(r.status for r in rows) == ["failed", "stopped"]
    assert all(r.live_at is None for r in rows)
    assert _closed(team, 1)
    # A newer release is another matter.
    assert not _closed(team, 2)
    # Once it is live, so is every release before it.
    server.build_fails = False
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    assert _closed(team, 2) and _closed(team, 1)


@pytest.mark.parametrize("given_up", [False, True])
def test_an_uncertain_cutover_a_person_closed_was_closed(app, client, team, given_up):
    server = BrokenServer(raises="docker run", fails="docker start")
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    client.post(f"{team.url}/releases/1/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    server.armed = True
    client.post(f"{team.url}/releases/2/deploy", headers=team.editor.headers)
    work_deploys_once(app)
    second = db_session.query(FactoryDeployment).filter_by(status="failed").one()
    assert second.stop_reason == deploy.RECONCILE_REQUIRED and second.live_at is None
    # Left in the middle of its cutover: release 2 was never live, and nobody closed it.
    assert _closed(team, 1) and not _closed(team, 2)

    url = f"{team.url}/deploy?confirm_reconcile=true"
    if given_up:
        _gone(app, server)
        closed = client.delete(f"{url}&abandon_remote=true", headers=team.owner.headers)
    else:
        server.armed = False
        closed = client.delete(url, headers=team.editor.headers)
    assert closed.status_code == 200, closed.get_json()
    db_session.expire_all()
    # The row stays failed; what the person did is in its reason.
    assert second.status == "failed" and second.live_at is None
    assert second.stop_reason == (deploy.ABANDONED if given_up else deploy.RECONCILED)
    assert _closed(team, 2)


def test_an_app_stopped_since_a_release_was_accepted_closes_that_release_too(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    before = deploy.now()
    # Release 1 is live and nothing was stopped: release 2 is open.
    assert not _closed(team, 2) and not _closed(team, 2, since=before)
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 200
    after = deploy.now()
    # No deploy of release 2 was ever closed. But for a release accepted before the
    # team took the app down, the take-down is the team's answer; for one accepted
    # after it, it is not.
    assert not _closed(team, 2)
    assert _closed(team, 2, since=before)
    assert not _closed(team, 2, since=after)
    # A deploy that failed by itself since then is nobody's decision.
    server.build_fails = True
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    assert db_session.query(FactoryDeployment).filter_by(status="failed").count() == 1
    assert not _closed(team, 2, since=after)
    # One a person stopped while it waited is.
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 200
    assert _closed(team, 2, since=after) and not _closed(team, 2)


def test_clearing_away_an_uncertain_cutover_closes_a_newer_release_only_with_a_live_app(
    app, client, team
):
    # The very first deploy is left in the middle of its cutover: nothing was live.
    server = BrokenServer(raises="docker run", fails="docker start")
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    server.armed = True
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    first = db_session.query(FactoryDeployment).one()
    assert first.stop_reason == deploy.RECONCILE_REQUIRED and first.live_at is None
    before = deploy.now()
    server.armed = False
    reconcile = f"{team.url}/deploy?confirm_reconcile=true"
    assert client.delete(reconcile, headers=h).status_code == 200
    # Clearing it away settles release 1. It took no app down, and it has to happen
    # before any release can be deployed, so it says nothing about release 2.
    assert _closed(team, 1) and not _closed(team, 2, since=before)

    # With release 1 live beside the unfinished move to release 2, clearing that away
    # takes the live app down too, and that is a stop like any other.
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    server.armed = True
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    statuses = sorted(r.status for r in db_session.query(FactoryDeployment))
    assert statuses == ["failed", "failed", "live"]
    again = deploy.now()
    assert not _closed(team, 3, since=again)
    server.armed = False
    assert client.delete(reconcile, headers=h).status_code == 200
    statuses = sorted(r.status for r in db_session.query(FactoryDeployment))
    assert statuses == ["failed", "failed", "stopped"]
    assert _closed(team, 3, since=again) and not _closed(team, 3)


def test_stale_cutover_intent_blocks_already_queued_release(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team, count=2)
    _ssh_target(client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    held = deploy.claim_next(db_session)
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    row = db_session.get(FactoryDeployment, held.deployment_id)
    row.stop_reason = deploy.CUTOVER_PENDING
    settings = app.extensions["ymer_settings"]
    timeout = max(settings.factory_deploy_timeout, settings.factory_image_timeout) + 601
    row.claimed_at = deploy.now() - timedelta(seconds=timeout)
    row.lease_expires_at = deploy.now() - timedelta(seconds=1)
    db_session.commit()
    assert deploy.fail_stale(db_session, settings) == [row]
    assert row.stop_reason == deploy.RECONCILE_REQUIRED
    assert deploy.claim_next(db_session) is None
    assert client.delete(f"{team.url}/deploy", headers=h).status_code == 409
    response = client.delete(f"{team.url}/deploy?confirm_reconcile=true", headers=h)
    assert response.status_code == 200
    assert not response.get_json()["reconciliation_required"]
    assert deploy.claim_next(db_session) is None


def test_remote_generation_drift_blocks_cutover(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team, count=2)
    target = _ssh_target(client, team)
    container, _, _ = names(target)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    work_deploys_once(app)
    live = deploy.live_deployment(db_session, target.factory_id)
    assert live.remote_generation == str(live.id)
    assert client.post(f"{team.url}/deploy/check", headers=h).json["remote_state"] == "matched"
    image, _ = server.identities[container]
    server.identities[container] = (image, str(uuid.uuid4()))
    assert client.post(f"{team.url}/deploy/check", headers=h).json["remote_state"] == "drift"
    server.commands.clear()
    client.post(f"{team.url}/releases/2/deploy", headers=h)
    work_deploys_once(app)
    assert deploy.reconciliation_required(db_session, target.factory_id)
    assert server.running
    mutations = ("docker stop", "docker rename", "docker rm")
    assert not any(c.startswith(mutations) for c in server.commands)


def test_lease_expiry_fences_worker_before_remote_changes(app, client, team):
    server = FakeServer()
    _ssh(app, server)
    _released(app, client, team)
    target = _ssh_target(client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/deploy", headers=h)
    held = deploy.claim_next(db_session)
    row = db_session.get(FactoryDeployment, held.deployment_id)
    assert row.lease_token == held.token
    from ymer.factory.lease import _renew

    table = FactoryDeployment.__table__
    renewed = db_session.execute(_renew(table, row.id, held.token, 90, strict_expiry=True))
    assert renewed.rowcount == 1
    row.lease_expires_at = deploy.now() - timedelta(seconds=1)
    db_session.commit()
    renewed = db_session.execute(_renew(table, row.id, held.token, 90, strict_expiry=True))
    assert renewed.rowcount == 0
    settings = app.extensions["ymer_settings"]
    assert deploy.fail_stale(db_session, settings) == [row]
    assert row.lease_token > held.token and row.lease_owner is None
    from ymer.factory.runner import deploy_targets_for

    deploy.execute(db_session, held, deploy_targets_for(app), settings)
    assert not server.commands
    assert not deploy.reconciliation_required(db_session, target.factory_id)
