"""The live preview proxy: a factory's preview address, forwarded to its running app.

Requests whose Host is a preview address (``YMER_FACTORY_PREVIEW_URL``, like
``<name>.apps.example.com``) never reach Ymer's own routes: :class:`PreviewDispatcher`
sits in front of the Flask app and hands them to :func:`serve`, which

1. lets in only someone holding an access token for that factory. The token comes from
   Ymer (a team member with viewer access) or the portal (the customer, while their
   private link is the one it was made with) as ``?ymer_preview_token=`` on the first
   visit; it is then kept in an HttpOnly cookie for that preview address only, and the
   address is reloaded without it;
2. forwards the request to the factory's running preview (``ymer.factory.previews``),
   without the access cookie, and streams the answer back;
3. says plainly when the preview is starting, stopped or not allowed.

Every preview address is its own origin, separate from Ymer's, so the app's pages
cannot read Ymer's cookies or storage. WebSocket upgrades are not forwarded.

``GET /api/factory-preview-host?domain=<host>`` answers 200 for preview addresses Ymer
knows, so a TLS proxy (Caddy's on-demand TLS) only gets certificates for those.
"""

from __future__ import annotations

import http.client
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from html import escape
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from flask import Blueprint, Flask, abort, current_app, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from werkzeug.wrappers import Request, Response

from ymer.app import settings_for
from ymer.config import Settings
from ymer.db import db_session
from ymer.factory import deploy, previews
from ymer.models import (
    CustomerProject,
    CustomerStatus,
    FactoryPreview,
    PreviewStatus,
    Role,
    User,
)
from ymer.permissions import WorkspaceScope

log = logging.getLogger(__name__)

SALT = "ymer.factory-live-preview"
TOKEN_PARAM = "ymer_preview_token"
COOKIE = "ymer_preview"
MAX_BODY = 20 * 1024 * 1024
CHUNK = 64 * 1024
# Hop-by-hop headers (RFC 9110 7.6.1) and ones the proxy sets itself.
HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}

host_bp = Blueprint("factory_preview_host", __name__)


# --- tokens ------------------------------------------------------------------------------


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt=SALT)


def team_token(settings: Settings, factory_id: uuid.UUID, user_id, workspace_id) -> str:
    return _serializer(settings).dumps(
        {"f": str(factory_id), "u": str(user_id), "w": str(workspace_id)}
    )


def customer_token(settings: Settings, factory_id: uuid.UUID, customer: CustomerProject) -> str:
    return _serializer(settings).dumps(
        {"f": str(factory_id), "c": str(customer.id), "h": (customer.access_hash or "")[:16]}
    )


def entry_url(settings: Settings, factory_id: uuid.UUID, token: str, path: str = "/") -> str:
    """The address someone opens: the preview address with the access token."""
    origin = previews.preview_origin(settings, factory_id)
    return f"{origin}{path}?{urlencode({TOKEN_PARAM: token})}"


# A checked token stays good for a minute in this process, so a page with many assets
# does not ask the database for each one.
_checked: dict[str, tuple[uuid.UUID, float]] = {}
_checked_lock = threading.Lock()
CHECK_SECONDS = 60


def factory_for_token(settings: Settings, token: str) -> uuid.UUID | None:
    """The factory a token lets its holder see, if it is valid and its holder still has
    access; else None."""
    with _checked_lock:
        hit = _checked.get(token)
        if hit and hit[1] > time.monotonic():
            return hit[0]
    try:
        data = _serializer(settings).loads(token, max_age=settings.factory_preview_max_minutes * 60)
        factory_id = uuid.UUID(data["f"])
        if "c" in data:
            customer = db_session.get(CustomerProject, uuid.UUID(data["c"]))
            if (
                customer is None
                or customer.access_hash is None
                or customer.access_hash[:16] != data["h"]
                or customer.factory_id != factory_id
                or customer.status not in (CustomerStatus.ACTIVE.value, CustomerStatus.CLOSED.value)
            ):
                return None
        else:
            user = db_session.get(User, uuid.UUID(data["u"]))
            if user is None:
                return None
            scope = WorkspaceScope.load(db_session, user, uuid.UUID(data["w"]))
            scope.get_page(factory_id, Role.VIEWER)  # raises when they lost access
    except (SignatureExpired, BadSignature, KeyError, TypeError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - lost access (NotFound/Forbidden) or a bad workspace
        return None
    with _checked_lock:
        if len(_checked) > 5000:
            _checked.clear()
        _checked[token] = (factory_id, time.monotonic() + CHECK_SECONDS)
    return factory_id


# --- pages the proxy itself answers ----------------------------------------------------------


def _page(
    status: int, title: str, text: str, *, refresh: int | None = None, indexable: bool = False
) -> Response:
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    body = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{meta}<title>{escape(title)}</title><style>"
        "body{font:16px/1.5 system-ui,sans-serif;margin:0;display:grid;place-items:center;"
        "min-height:100vh;background:#f4f4f5;color:#18181b}main{max-width:32rem;padding:2rem}"
        "h1{font-size:1.25rem}p{color:#52525b}</style></head><body><main>"
        f"<h1>{escape(title)}</h1><p>{escape(text)}</p></main></body></html>"
    )
    response = Response(body, status=status, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    if not indexable:
        response.headers["X-Robots-Tag"] = "noindex"
    return response


def _cookie_args(settings: Settings, secure: bool) -> dict:
    args = {
        "max_age": settings.factory_preview_max_minutes * 60,
        "httponly": True,
        "path": "/",
    }
    if secure:
        # SameSite=None and partitioned, so the preview also works inside Ymer's frame
        # when the preview domain is another site; the cookie stays this address's own.
        args |= {"secure": True, "samesite": "None", "partitioned": True}
    else:
        args["samesite"] = "Lax"
    return args


# --- forwarding ------------------------------------------------------------------------------


def _raw_path(req: Request) -> str:
    """The path as the browser sent it, still percent-encoded (``req.path`` is decoded,
    which would turn ``%20`` into a space and ``%2F`` into another path segment)."""
    raw = req.environ.get("RAW_URI") or req.environ.get("REQUEST_URI")
    if raw:
        raw = raw.split("?", 1)[0]
        if raw.startswith("/"):
            return raw
        if "://" in raw:  # an absolute request target
            return urlsplit(raw).path or "/"
    return quote(req.path or "/", safe="/:@!$&'()*+,;=-._~")


def _forward(req: Request, upstream: str, *, deployed: bool = False) -> Response:
    """Send ``req`` to ``upstream`` and stream the answer back. ``deployed``: a deployed
    app (public, may be indexed) rather than a private preview."""
    if req.headers.get("Upgrade"):
        what = "Apps hosted by Ymer" if deployed else "Live previews"
        return _page(501, "Not supported", f"{what} do not forward WebSocket connections.")
    target = urlsplit(upstream)
    length = req.content_length or 0
    if length > MAX_BODY:
        return _page(413, "Too large", "Requests to a preview may be at most 20 MB.")
    body = req.get_data(cache=False) if length or req.headers.get("Transfer-Encoding") else None
    if body is not None and len(body) > MAX_BODY:
        return _page(413, "Too large", "Requests to a preview may be at most 20 MB.")
    if deployed:
        # A public app's query and cookies are all its own: pass them on as they came.
        query = req.query_string.decode("latin-1")
    else:
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(req.query_string.decode("latin-1"), True)
                if k != TOKEN_PARAM
            ]
        )
    path = _raw_path(req) + (f"?{query}" if query else "")
    headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP}
    if not deployed:
        cookies = [c.strip() for c in req.headers.get("Cookie", "").split(";") if c.strip()]
        kept = [c for c in cookies if not c.startswith(f"{COOKIE}=")]
        headers.pop("Cookie", None)
        if kept:
            headers["Cookie"] = "; ".join(kept)
    # A deployed app gets its public address as Host, so redirects it builds from Host
    # (FastAPI's trailing-slash ones) point to that, not to the container.
    headers["Host"] = req.host if deployed else target.netloc
    headers["X-Forwarded-Host"] = req.host
    headers["X-Forwarded-Proto"] = req.scheme
    headers["X-Forwarded-For"] = req.remote_addr or ""
    if body is not None:
        headers["Content-Length"] = str(len(body))
    conn_cls = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    conn = conn_cls(target.hostname, target.port, timeout=120)
    try:
        conn.request(req.method, path, body=body, headers=headers)
        upstream_response = conn.getresponse()
    except OSError as exc:
        conn.close()
        log.info("Preview upstream %s did not answer: %s", upstream, exc)
        if deployed:
            return _page(
                502,
                "The app did not answer",
                "The app is restarting or stopped. Try again in a minute.",
                refresh=15,
                indexable=True,
            )
        return _page(
            502,
            "The app did not answer",
            "The preview is running but the app did not answer. It may have crashed; "
            "start the preview again from Ymer.",
            refresh=10,
        )

    def stream() -> Iterator[bytes]:
        try:
            while chunk := upstream_response.read(CHUNK):
                yield chunk
        finally:
            conn.close()

    response = Response(stream(), status=upstream_response.status, direct_passthrough=True)
    response.headers.clear()
    for key, value in upstream_response.getheaders():
        if key.lower() not in HOP or key.lower() == "content-length":
            response.headers.add(key, value)
    if not deployed:
        response.headers["X-Robots-Tag"] = "noindex"
    return response


def serve(app: Flask, req: Request, slug: str) -> Response:
    settings = settings_for(app)
    token = req.args.get(TOKEN_PARAM)
    if token:
        factory_id = factory_for_token(settings, token)
        if factory_id is None or previews.preview_slug(factory_id, settings.secret_key) != slug:
            return _page(
                403,
                "This preview link does not work",
                "It expired, or you no longer have access. Open the preview again from Ymer.",
            )
        # Keep the token in a cookie for this address, and drop it from the address bar.
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(req.query_string.decode("latin-1"), True)
                if k != TOKEN_PARAM
            ]
        )
        response = Response(status=303)
        response.headers["Location"] = (req.path or "/") + (f"?{query}" if query else "")
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.set_cookie(COOKIE, token, **_cookie_args(settings, req.scheme == "https"))
        return response
    token = req.cookies.get(COOKIE)
    factory_id = factory_for_token(settings, token) if token else None
    if factory_id is None or previews.preview_slug(factory_id, settings.secret_key) != slug:
        return _page(
            403,
            "Open this preview from Ymer",
            "Live previews are private. Open it with the Preview button in Ymer or in "
            "your project's portal.",
        )
    row = previews.serving(db_session, slug)
    if row is None:
        latest = previews.latest_preview(db_session, factory_id)
        if latest is not None and latest.status in previews.STARTING:
            return _page(
                503,
                "The preview is starting",
                "The app is being built and started. This page reloads by itself.",
                refresh=5,
            )
        return _page(
            404,
            "This preview is not running",
            "It stopped after a while without visits. Start it again from Ymer or your portal.",
        )
    previews.touch(db_session, row)
    if row.upstream is None:
        return _page(
            200,
            "Demo preview",
            "This server runs apps in demo mode (YMER_FACTORY_APPS=fake), so nothing really "
            "runs. With Docker or Modal, the app itself would answer here.",
        )
    upstream = row.upstream
    db_session.remove()  # the answer may stream for a while; give the connection back
    return _forward(req, upstream)


class PreviewDispatcher:
    """WSGI middleware: requests for a hosted app's address go to the deploy proxy
    (``ymer.api.deployed``), those for a preview address to :func:`serve`, the rest to
    Ymer."""

    def __init__(self, app: Flask, wsgi_app) -> None:
        self.app = app
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        settings = settings_for(self.app)
        host = environ.get("HTTP_HOST", "")
        name = deploy.name_from_host(settings, host)
        if name is not None:
            from ymer.api.deployed import serve_deployed

            req = Request(environ)
            with self.app.app_context():
                try:
                    response = serve_deployed(self.app, req, name)
                except Exception:  # noqa: BLE001
                    log.exception("Deploy proxy failed for %s", name)
                    response = _page(500, "Something went wrong", "Try again in a minute.")
                finally:
                    db_session.remove()
            return response(environ, start_response)
        slug = previews.slug_from_host(settings, host)
        if slug is None:
            return self.wsgi_app(environ, start_response)
        req = Request(environ)
        with self.app.app_context():
            try:
                response = serve(self.app, req, slug)
            except Exception:  # noqa: BLE001
                log.exception("Live preview proxy failed for %s", slug)
                response = _page(500, "Something went wrong", "The preview proxy failed.")
            finally:
                db_session.remove()
        return response(environ, start_response)


# --- the TLS question ------------------------------------------------------------------------


@host_bp.get("/factory-preview-host")
def known_host():
    """200 when ``domain`` is the preview address of a factory that has had a preview, or
    the address of an app deployed here, for Caddy's on-demand TLS ``ask``; 404
    otherwise."""
    settings = settings_for(current_app)
    domain = request.args.get("domain", "")
    name = deploy.name_from_host(settings, domain)
    if name is not None:
        from ymer.api.deployed import deployed_for

        if deployed_for(name) is None:
            abort(404)
        return {"ok": True}
    slug = previews.slug_from_host(settings, domain)
    if slug is None:
        abort(404)
    exists = db_session.scalar(
        select(FactoryPreview.id)
        .where(FactoryPreview.slug == slug, FactoryPreview.status != PreviewStatus.FAILED.value)
        .limit(1)
    )
    if exists is None:
        abort(404)
    return {"ok": True}
