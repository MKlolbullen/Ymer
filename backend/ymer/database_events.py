"""Best-effort post-commit invalidation events for connected workspace members."""

import logging
import uuid
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from flask import current_app

from ymer.app import settings_for

log = logging.getLogger(__name__)
_MUTATION_GROUPS = {
    "databases",
    "pages",
    "templates",
    "files",
    "workspaces",
    "proposals",
    "mcp_requests",  # applying a request can change a task row
}


def workspace_change(endpoint: str | None, method: str, args: dict | None) -> uuid.UUID | None:
    if method not in {"POST", "PUT", "PATCH", "DELETE"} or not endpoint or not args:
        return None
    parts = endpoint.split(".")
    if len(parts) != 3 or parts[0] != "api" or parts[1] not in _MUTATION_GROUPS:
        return None
    if endpoint == "api.databases.chart":
        return None  # POST, but a read-only aggregation
    if parts[1] == "proposals" and (
        endpoint != "api.proposals.decide" or args.get("decision") != "accept"
    ):
        return None
    workspace_id = args.get("workspace_id")
    return workspace_id if isinstance(workspace_id, uuid.UUID) else None


def publish_change(workspace_id: uuid.UUID) -> None:
    """No row contents on this channel. Failure cannot undo a committed write."""
    settings = settings_for(current_app)
    if settings.env == "test" or not settings.collab_notify_url:
        return
    connection = None
    try:
        url = urlsplit(settings.collab_notify_url)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("Invalid collab notification URL")
        cls = HTTPSConnection if url.scheme == "https" else HTTPConnection
        connection = cls(url.hostname, port=url.port, timeout=0.75)
        connection.request(
            "POST",
            f"/internal/database-changed/{workspace_id}",
            headers={"X-Ymer-Collab-Secret": settings.collab_secret},
        )
        response = connection.getresponse()
        if response.status != 204:
            log.warning("Database notification not accepted: HTTP %s", response.status)
    except (HTTPException, OSError, ValueError):
        log.warning("Database notification unavailable; clients will refresh by polling.")
    finally:
        if connection is not None:
            connection.close()
