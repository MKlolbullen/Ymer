"""The deploy proxy: apps deployed to this server, at ``<name>.YMER_DEPLOY_DOMAIN``.

Requests whose Host is a hosted app's address never reach Ymer's own routes
(``PreviewDispatcher`` in ``ymer.api.live_preview`` hands them here). Unlike previews,
deployed apps are public: anyone with the address may use them.

- A static app is served from its live release's files. A path without a file falls
  back to ``index.html`` when it has no extension, so client-side routes work.
- A server app is forwarded to its container (``ymer.factory.deploy.hosted``).

Each address is its own origin, separate from Ymer's, so an app cannot read Ymer's
cookies or storage.
"""

from __future__ import annotations

import mimetypes
import posixpath
from urllib.parse import quote

from flask import Flask
from sqlalchemy import select
from werkzeug.wrappers import Request, Response

from ymer.api.live_preview import _forward, _page
from ymer.db import db_session
from ymer.factory.artifacts import release_files
from ymer.models import DeployKind, DeployStatus, FactoryDeployment, FactoryRelease


def deployed_for(name: str) -> FactoryDeployment | None:
    """The live hosted deployment behind a name."""
    return db_session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.kind == DeployKind.HOSTED.value,
            FactoryDeployment.name == name,
            FactoryDeployment.status == DeployStatus.LIVE.value,
        )
        .order_by(FactoryDeployment.live_at.desc())
        .limit(1)
    ).first()


def _static(req: Request, row: FactoryDeployment) -> Response:
    if req.method not in ("GET", "HEAD"):
        return _page(405, "Not allowed", "This app only serves pages.", indexable=True)
    release = db_session.get(FactoryRelease, row.release_id)
    files = release_files(release) if release else {}
    path = posixpath.normpath("/" + (req.path or "/").lstrip("/")).lstrip("/")
    if path in ("", "."):
        path = "index.html"
    elif path not in files and f"{path}/index.html" in files:
        if not (req.path or "").endswith("/"):
            # /docs -> /docs/, so the page's relative links resolve inside docs/.
            query = req.query_string.decode("latin-1")
            location = f"/{quote(path)}/" + (f"?{query}" if query else "")
            return Response(status=301, headers={"Location": location})
        path = f"{path}/index.html"
    if path not in files:
        if "." in path.rsplit("/", 1)[-1] or "index.html" not in files:
            return _page(404, "Not found", "There is no such page here.", indexable=True)
        path = "index.html"
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    body = files[path].encode()
    response = Response(b"" if req.method == "HEAD" else body, mimetype=mime)
    if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
        response.charset = "utf-8"
    response.headers["Content-Length"] = str(len(body))
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-cache"
    return response


def serve_deployed(app: Flask, req: Request, name: str) -> Response:
    row = deployed_for(name)
    if row is None:
        return _page(
            404,
            "Nothing is deployed here",
            "This address has no app deployed right now.",
            indexable=True,
        )
    if row.static:
        return _static(req, row)
    if row.upstream is None:
        return _page(
            200,
            "Demo deploy",
            "This server runs apps in demo mode (YMER_FACTORY_APPS=fake), so nothing really "
            "runs. With Docker, the app itself would answer here.",
            indexable=True,
        )
    upstream = row.upstream
    db_session.remove()  # the answer may stream for a while; give the connection back
    return _forward(req, upstream, deployed=True)
