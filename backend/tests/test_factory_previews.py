# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Built apps' own containers: the container check, live previews and their proxy."""

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from tests.test_portal import _request, shop  # noqa: F401 (fixture)
from ymer.db import db_session
from ymer.factory import previews
from ymer.factory.apps import BuildResult, Started
from ymer.factory.apps.fake import FakeAppHost
from ymer.factory.apps.modal import dockerfile_command
from ymer.factory.container import check_container, context_files, image_tag
from ymer.factory.packs import STEP_KEYS, get_pack
from ymer.factory.runner import work_once, work_previews_once
from ymer.models import FactoryPreview, WorkspaceMember

PREVIEW_URL = "http://*.preview.test"

# --- a stand-in app: an HTTP server that says what it got ----------------------------------


class _Echo(BaseHTTPRequestHandler):
    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        data = {
            "method": self.command,
            "path": self.path,
            "cookie": self.headers.get("Cookie"),
            "host": self.headers.get("Host"),
            "forwarded_host": self.headers.get("X-Forwarded-Host"),
            "body": body,
        }
        out = json.dumps(data).encode()
        self.send_response(500 if self.path.startswith("/boom") else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", "app_session=1; Path=/")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = _answer

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def echo():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class EchoHost(FakeAppHost):
    """Builds nothing, but "runs" every app as the echo server."""

    name = "test"

    def __init__(self, upstream: str, *, build_ok: bool = True, answers: bool = True) -> None:
        super().__init__()
        self.upstream = upstream
        self.build_ok = build_ok
        self.answers = answers
        self.builds: list[str] = []

    def build(self, files, *, image, dockerfile, timeout):
        self.builds.append(image)
        if not self.build_ok:
            return BuildResult(False, "pip: no such package", image)
        self.images.add(image)
        assert dockerfile in files
        return BuildResult(True, "built", image)

    def start(self, image, *, name, port, limits):
        self.apps[name] = image
        upstream = self.upstream if self.answers else "http://127.0.0.1:9"
        return Started(handle=name, upstream=upstream)


def _use(app, host, **settings) -> None:
    app.extensions["ymer_factory_apphost"] = host
    app.extensions["ymer_settings"] = app.extensions["ymer_settings"].model_copy(
        update={"factory_preview_url": PREVIEW_URL, **settings}
    )


def _released(app, client, team, stack="python-api"):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": stack}, headers=h)
    client.post(f"{team.url}/approve-plan", headers=h)
    client.post(f"{team.url}/runs", headers=h)
    work_once(app)
    resp = client.post(f"{team.url}/releases", json={}, headers=h)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["release"]


def _host_of(url: str) -> str:
    return url.split("://", 1)[1].split("/", 1)[0]


# --- pure helpers ----------------------------------------------------------------------------


def test_image_tags_follow_the_files_and_the_pack():
    pack = get_pack("python-api")
    fid = uuid.uuid4()
    a = image_tag(fid, {"app/main.py": "x"}, pack)
    assert a == image_tag(fid, {"app/main.py": "x"}, pack)
    assert a != image_tag(fid, {"app/main.py": "y"}, pack)
    assert a != image_tag(fid, {"app/main.py": "x"}, get_pack("python-api@1"))
    assert a.startswith(f"ymer-app-{fid.hex[:12]}:")
    # The build context is what a delivered release has: the app's own files win.
    files = context_files({"Dockerfile": "FROM mine"}, pack)
    assert files["Dockerfile"] == "FROM mine" and ".gitignore" in files


def test_the_dockerfile_command_is_read_for_modal():
    text = (
        'FROM node:22 AS build\nCMD ["npm", "test"]\n\nFROM python:3.12-slim\n'
        'WORKDIR /app\nWORKDIR sub\n# CMD ["no"]\nCMD ["uvicorn", "app.main:app", \\\n'
        '  "--port", "8000"]\n'
    )
    assert dockerfile_command(text) == (
        [],
        ["uvicorn", "app.main:app", "--port", "8000"],
        "/app/sub",
    )
    entry, cmd, _ = dockerfile_command('FROM x\nENTRYPOINT ["node", "bin/cli.mjs"]\n')
    assert (entry, cmd) == (["node", "bin/cli.mjs"], [])
    assert dockerfile_command("FROM x\nCMD gunicorn app:app\n")[1] == [
        "/bin/sh",
        "-c",
        "gunicorn app:app",
    ]


def test_preview_addresses(app):
    settings = app.extensions["ymer_settings"].model_copy(
        update={"factory_preview_url": PREVIEW_URL}
    )
    fid = uuid.uuid4()
    slug = previews.preview_slug(fid, settings.secret_key)
    assert len(slug) == 20 and slug.isalnum() and slug == slug.lower()
    assert slug != previews.preview_slug(fid, "another secret")
    assert previews.preview_origin(settings, fid) == f"http://{slug}.preview.test"
    assert previews.slug_from_host(settings, f"{slug}.preview.test") == slug
    assert previews.slug_from_host(settings, f"{slug}.preview.test:80") == slug
    assert previews.slug_from_host(settings, f"{slug.upper()}.Preview.Test") == slug
    for host in ("preview.test", "x.preview.test", f"a.{slug}.preview.test", "ymer.test", ""):
        assert previews.slug_from_host(settings, host) is None
    off = settings.model_copy(update={"factory_preview_url": None})
    assert previews.slug_from_host(off, f"{slug}.preview.test") is None
    assert previews.preview_origin(off, fid) is None
    bad = settings.model_copy(update={"factory_preview_url": "https://apps.example.com"})
    assert previews.preview_origin(bad, fid) is None


# --- the container check ------------------------------------------------------------------------


def test_the_container_check(app):
    settings = app.extensions["ymer_settings"]
    fid = uuid.uuid4()
    api, cli = get_pack("python-api"), get_pack("node-cli")
    assert check_container(FakeAppHost(), fid, {"a": ""}, get_pack("static-web"), settings) is None
    off = check_container(None, fid, {"a": ""}, api, settings)
    assert off["status"] == "skipped" and "off" in off["output"]

    host = FakeAppHost()
    step = check_container(host, fid, {"app/main.py": ""}, api, settings)
    assert step["key"] == "container" and step["status"] == "passed" and step["simulated"]
    assert host.stopped  # the server is never left running
    assert check_container(host, fid, {"bin/cli.mjs": ""}, cli, settings)["status"] == "passed"

    broken = EchoHost("http://unused", build_ok=False)
    failed = check_container(broken, fid, {"app/main.py": ""}, api, settings)
    assert failed["status"] == "failed" and "pip: no such package" in failed["output"]


def test_a_server_that_never_answers_fails_the_container_check(app, echo):
    settings = app.extensions["ymer_settings"]
    pack = get_pack("python-api")
    pack = type(pack)(**{**pack.__dict__, "container": {**pack.container, "ready_seconds": 2}})
    host = EchoHost(echo, answers=False)
    step = check_container(host, uuid.uuid4(), {"app/main.py": ""}, pack, settings)
    assert step["status"] == "failed" and "did not answer" in step["output"]
    assert not host.apps  # stopped all the same
    ok = check_container(EchoHost(echo), uuid.uuid4(), {"app/main.py": ""}, pack, settings)
    assert ok["status"] == "passed" and "answered 200" in ok["output"]


def test_a_failed_container_check_blocks_the_release(app, client, team, echo):
    _use(app, EchoHost(echo, build_ok=False))
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": "python-api"}, headers=h)
    client.post(f"{team.url}/approve-plan", headers=h)
    client.post(f"{team.url}/runs", headers=h)
    work_once(app)
    checks = client.get(f"{team.url}/checks", headers=h).get_json()["checks"]
    latest = checks["latest"]
    assert latest["status"] == "failed", latest
    assert [s["key"] for s in latest["steps"]] == [*STEP_KEYS, "container", "evaluation", "review"]
    assert [s["status"] for s in latest["steps"][-2:]] == ["skipped", "skipped"]
    assert "Container" in latest["summary"]
    resp = client.post(f"{team.url}/releases", json={}, headers=h)
    assert resp.status_code == 409 and "Container" in resp.get_json()["message"]


def test_an_app_host_failure_skips_the_step_without_blocking(app, client, team):
    class Broken(FakeAppHost):
        def build(self, *a, **k):
            from ymer.factory.apps import AppHostError

            raise AppHostError("Docker was not found (docker).")

    _use(app, Broken())
    release = _released(app, client, team)  # released: the skipped step did not block it
    checks = client.get(f"{team.url}/checks", headers=team.editor.headers).get_json()["checks"]
    step = next(s for s in checks["latest"]["steps"] if s["key"] == "container")
    assert step["status"] == "skipped"
    assert release["number"] == 1


# --- live previews ------------------------------------------------------------------------------


def test_static_web_still_previews_from_its_files(app, client, team, echo):
    _use(app, EchoHost(echo))
    rel = _released(app, client, team, "static-web")
    assert rel["preview_kind"] == "static"
    link = client.post(f"{team.url}/releases/1/preview", headers=team.viewer.headers).get_json()
    assert link["kind"] == "static" and link["url"].startswith("/api/factory-preview/")


def test_live_previews_need_an_address_and_an_app_host(app, client, team, echo):
    rel = _released(app, client, team)
    assert rel["preview"] is False and rel["preview_kind"] is None  # no preview URL set
    assert (
        client.post(f"{team.url}/releases/1/preview", headers=team.viewer.headers).status_code
        == 422
    )
    _use(app, EchoHost(echo), factory_apps="off")
    listed = client.get(f"{team.url}/releases", headers=team.viewer.headers).get_json()
    assert listed["releases"][0]["preview_kind"] is None


def test_a_live_preview_runs_and_is_served_through_the_proxy(app, client, team, echo):
    host = EchoHost(echo)
    _use(app, host)
    rel = _released(app, client, team)
    assert rel["preview_kind"] == "live"
    resp = client.post(f"{team.url}/releases/1/preview", headers=team.viewer.headers)
    started = resp.get_json()
    assert resp.status_code == 200 and started["kind"] == "live"
    assert started["preview"]["status"] == "queued" and started["preview"]["url"] is None
    # Asking again does not start a second one.
    again = client.post(f"{team.url}/releases/1/preview", headers=team.editor.headers).get_json()
    assert again["preview"]["id"] == started["preview"]["id"]

    built = list(host.builds)
    assert len(built) == 1  # by the container check
    assert work_previews_once(app) is True
    assert host.builds == built  # the preview reused the image the check built
    got = client.get(f"{team.url}/preview", headers=team.viewer.headers).get_json()["preview"]
    assert got["status"] == "running" and got["release_number"] == 1
    url = got["url"]
    fid = uuid.UUID(team.factory["id"])
    slug = previews.preview_slug(fid, app.extensions["ymer_settings"].secret_key)
    assert url.startswith(f"http://{slug}.preview.test/docs?ymer_preview_token=")
    base = f"http://{_host_of(url)}"

    # Without the token: not allowed.
    stranger = app.test_client()
    denied = stranger.get("/docs", base_url=base)
    assert denied.status_code == 403 and b"Open this preview from Ymer" in denied.data
    assert stranger.get("/docs?ymer_preview_token=forged", base_url=base).status_code == 403

    # With it: a cookie for this address only, and the address without the token.
    viewer = app.test_client()
    entry = viewer.get(url.split(_host_of(url), 1)[1], base_url=base)
    assert entry.status_code == 303 and entry.headers["Location"] == "/docs"
    cookie = entry.headers["Set-Cookie"]
    assert "ymer_preview=" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    viewer.set_cookie("theme", "dark", domain=_host_of(url))
    page = viewer.get("/docs?q=1", base_url=base)
    assert page.status_code == 200, page.data
    data = page.get_json()
    assert data["path"] == "/docs?q=1" and data["method"] == "GET"
    assert data["forwarded_host"] == _host_of(url)
    assert "ymer_preview" not in (data["cookie"] or "")  # Ymer's cookie stays with Ymer
    assert "theme=dark" in data["cookie"]
    assert page.headers["X-Robots-Tag"] == "noindex"
    assert "app_session=1" in page.headers["Set-Cookie"]  # the app's own cookies work
    posted = viewer.post("/api/items", base_url=base, json={"name": "boat"}).get_json()
    assert posted["method"] == "POST" and json.loads(posted["body"]) == {"name": "boat"}
    assert viewer.get("/boom", base_url=base).status_code == 500  # passed on as it is

    # Ymer's own routes are not reachable on a preview address.
    assert viewer.get("/api/health", base_url=base).get_json()["path"] == "/api/health"

    # Losing access to the factory ends the visit (after the short cache).
    with app.app_context():
        db_session.query(WorkspaceMember).filter_by(user_id=team.viewer.id).delete()
        db_session.commit()
    from ymer.api import live_preview

    live_preview._checked.clear()
    assert viewer.get("/docs", base_url=base).status_code == 403

    # Stopping it takes an editor; the address then says so.
    assert client.delete(f"{team.url}/preview", headers=team.viewer.headers).status_code == 404
    stopped = client.delete(f"{team.url}/preview", headers=team.editor.headers).get_json()
    assert stopped["preview"]["status"] == "stopped" and stopped["preview"]["url"] is None
    assert not host.apps
    from ymer.api.live_preview import entry_url, team_token

    settings = app.extensions["ymer_settings"]
    editor = app.test_client()
    token = team_token(settings, fid, team.editor.id, team.ws.id)
    editor.get(entry_url(settings, fid, token).split(".test", 1)[1], base_url=base)
    gone = editor.get("/docs", base_url=base)
    assert gone.status_code == 404 and b"not running" in gone.data
    url = client.post(f"{team.url}/releases/1/preview", headers=team.editor.headers).get_json()
    assert url["preview"]["status"] == "queued"  # a new one


def test_the_tls_question_and_the_starting_page(app, client, team, echo):
    _use(app, EchoHost(echo))
    _released(app, client, team)
    fid = uuid.UUID(team.factory["id"])
    slug = previews.preview_slug(fid, app.extensions["ymer_settings"].secret_key)
    ask = "/api/factory-preview-host?domain="
    assert client.get(f"{ask}{slug}.preview.test").status_code == 404  # never previewed
    client.post(f"{team.url}/releases/1/preview", headers=team.editor.headers)
    assert client.get(f"{ask}{slug}.preview.test").status_code == 200
    assert client.get(f"{ask}{'a' * 20}.preview.test").status_code == 404
    assert client.get(f"{ask}evil.example.com").status_code == 404

    # A visitor arriving while it is starting is asked to wait.
    from ymer.api.live_preview import entry_url, team_token

    settings = app.extensions["ymer_settings"]
    token = team_token(settings, fid, team.editor.id, team.ws.id)
    visitor = app.test_client()
    base = f"http://{slug}.preview.test"
    visitor.get(entry_url(settings, fid, token).split(".test", 1)[1], base_url=base)
    waiting = visitor.get("/", base_url=base)
    assert waiting.status_code == 503 and b"starting" in waiting.data


def test_a_new_release_replaces_the_running_preview(app, client, team, echo):
    host = EchoHost(echo)
    _use(app, host)
    _released(app, client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/preview", headers=h)
    work_previews_once(app)
    first = client.get(f"{team.url}/preview", headers=h).get_json()["preview"]
    # Release 2 with other files.
    with app.app_context():
        from ymer.models import FactoryFile

        row = (
            db_session.query(FactoryFile)
            .filter_by(factory_id=uuid.UUID(team.factory["id"]))
            .first()
        )
        row.content += "\n# v2\n"
        db_session.commit()
    client.post(f"{team.url}/checks", headers=h)
    work_once(app)
    assert client.post(f"{team.url}/releases", json={}, headers=h).status_code == 201
    second = client.post(f"{team.url}/releases/2/preview", headers=h).get_json()["preview"]
    assert second["id"] != first["id"]
    # Until the new one answers, the old one keeps serving.
    with app.app_context():
        assert db_session.get(FactoryPreview, uuid.UUID(first["id"])).status == "running"
    work_previews_once(app)
    with app.app_context():
        assert db_session.get(FactoryPreview, uuid.UUID(first["id"])).stop_reason == "replaced"
    now = client.get(f"{team.url}/preview", headers=h).get_json()["preview"]
    assert now["id"] == second["id"] and now["status"] == "running" and now["release_number"] == 2
    assert len(host.apps) == 1


def test_previews_that_fail_say_why(app, client, team, echo):
    _use(app, EchoHost(echo))
    _released(app, client, team)
    # The app answered in the checks, but does not when previewed.
    app.extensions["ymer_factory_apphost"] = EchoHost(echo, answers=False)
    h = team.editor.headers
    import ymer.factory.previews as module

    real = module.wait_http
    module.wait_http = lambda url, seconds, alive=None: real(url, seconds=1, alive=alive)
    try:
        client.post(f"{team.url}/releases/1/preview", headers=h)
        work_previews_once(app)
    finally:
        module.wait_http = real
    got = client.get(f"{team.url}/preview", headers=h).get_json()["preview"]
    assert got["status"] == "failed" and "did not answer" in got["error"]
    assert "did not answer" in got["log"]


def test_idle_expired_and_over_the_limit_previews_stop(app, client, team, echo):
    host = EchoHost(echo)
    _use(app, host, factory_preview_max=1)
    _released(app, client, team)
    h = team.editor.headers
    client.post(f"{team.url}/releases/1/preview", headers=h)
    work_previews_once(app)
    settings = app.extensions["ymer_settings"]
    with app.app_context():
        row = db_session.query(FactoryPreview).one()
        assert row.status == "running" and row.expires_at > datetime.now(UTC)
        row.last_seen_at = datetime.now(UTC) - timedelta(
            minutes=settings.factory_preview_idle_minutes + 1
        )
        db_session.commit()
        assert previews.reap(db_session, host, settings) == 1
        assert db_session.query(FactoryPreview).one().stop_reason == "idle"

    client.post(f"{team.url}/releases/1/preview", headers=h)
    work_previews_once(app)
    with app.app_context():
        row = db_session.query(FactoryPreview).filter_by(status="running").one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()
        previews.reap(db_session, host, settings)
        assert db_session.get(FactoryPreview, row.id).stop_reason == "time limit"
        # A stray preview container Ymer does not know is removed.
        host.apps["ymer-preview-stray"] = "x"
        previews.reap(db_session, host, settings, strays=True)
        assert "ymer-preview-stray" not in host.apps
        # Over the server's limit, the one visited least recently stops.
        a = FactoryPreview(
            factory_id=row.factory_id,
            release_id=row.release_id,
            slug=row.slug,
            status="running",
            last_seen_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        b = FactoryPreview(
            factory_id=row.factory_id,
            release_id=row.release_id,
            slug=row.slug,
            status="running",
            last_seen_at=datetime.now(UTC),
        )
        db_session.add_all([a, b])
        db_session.commit()
        previews.enforce_limit(db_session, host, settings)
        assert (a.status, a.stop_reason, b.status) == ("stopped", "server limit", "running")
        # A preview whose worker vanished while building is failed.
        c = FactoryPreview(
            factory_id=row.factory_id,
            release_id=row.release_id,
            slug=row.slug,
            status="building",
            claimed_at=datetime.now(UTC) - timedelta(hours=2),
        )
        db_session.add(c)
        db_session.commit()
        previews.reap(db_session, host, settings)
        assert c.status == "failed" and "stopped responding" in c.error


# --- the customer's side ------------------------------------------------------------------------


def test_customers_open_live_previews_from_the_portal(app, client, shop, echo):
    _use(app, EchoHost(echo))
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    client.post(f"{factory}/customer/accept", headers=h)
    client.patch(f"{factory}/customer", json={"require_signoff": False}, headers=h)
    data = client.post(f"{factory}/brief", headers=h).get_json()["factory"]
    for q in data["questions"]:
        client.patch(f"{factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    client.post(f"{factory}/approve", headers=h)
    client.post(f"{factory}/architecture", json={"stack": "flask-react"}, headers=h)
    client.post(f"{factory}/approve-plan", headers=h)
    client.post(f"{factory}/runs", headers=h)
    work_once(app)
    assert client.post(f"{factory}/releases", json={}, headers=h).status_code == 201

    release = client.get(portal).get_json()["project"]["releases"][0]
    assert release["preview_kind"] == "live"
    assert client.get(f"{portal}/preview").get_json()["preview"] is None
    started = client.post(f"{portal}/releases/1/preview").get_json()
    assert started["kind"] == "live" and started["preview"]["status"] == "queued"
    assert "host" not in started["preview"]
    work_previews_once(app)
    got = client.get(f"{portal}/preview").get_json()["preview"]
    assert got["status"] == "running" and "/?ymer_preview_token=" in got["url"]
    base = f"http://{_host_of(got['url'])}"
    visitor = app.test_client()
    assert visitor.get(got["url"].split(".test", 1)[1], base_url=base).status_code == 303
    assert visitor.get("/", base_url=base).get_json()["path"] == "/"
    # The team sees the same running app.
    team_view = client.get(f"{factory}/preview", headers=h).get_json()["preview"]
    assert team_view["id"] == got["id"]

    # A new private link ends the customer's preview access.
    from ymer.api import live_preview

    client.post(f"{factory}/customer/link", headers=h)
    live_preview._checked.clear()
    assert visitor.get("/", base_url=base).status_code == 403
