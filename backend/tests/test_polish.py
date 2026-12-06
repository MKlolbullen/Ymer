from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, select, update

from tests.factories import grant, make_page, make_user, make_workspace
from tests.test_links_search import store, yjs_document
from ymer.db import db_session
from ymer.models import Page, Role, WorkspaceMember

pytestmark = pytest.mark.db


def test_public_snapshot_rotation_and_revocation(app, db, client):
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    ws = make_workspace(owner, {editor: Role.EDITOR})
    page = make_page(ws, "Published title")
    path = f"/api/workspaces/{ws.id}/pages/{page.id}/public-share"
    assert client.post(path, headers=editor.headers).status_code == 403
    store(client, page, yjs_document(["Published content"]))
    first = client.post(path, headers=owner.headers).get_json()["share"]
    db_session.expire_all()
    listed_page = db_session.scalar(select(Page).where(Page.id == page.id))
    assert "public_content" in inspect(listed_page).unloaded
    assert client.get(path, headers=owner.headers).get_json()["share"] == first
    public_path = "/api/public/" + first["token"]
    response = client.get(public_path)
    assert response.status_code == 200
    assert response.get_json() == {"title": "Published title", "content": "Published content"}
    assert response.headers["Cache-Control"] == "no-store"
    client.patch(
        f"/api/workspaces/{ws.id}/pages/{page.id}",
        json={"title": "Private edit"},
        headers=owner.headers,
    )
    store(client, page, yjs_document(["Private changes"]))
    assert client.get(public_path).get_json() == {
        "title": "Published title",
        "content": "Published content",
    }
    second = client.post(path, headers=owner.headers).get_json()["share"]
    assert second["token"] != first["token"]
    assert client.get("/api/public/" + second["token"]).get_json() == {
        "title": "Private edit",
        "content": "Private changes",
    }
    assert client.get(public_path).status_code == 404
    assert client.delete(path, headers=owner.headers).status_code == 200
    assert client.get("/api/public/" + second["token"]).status_code == 404


def test_presence_is_workspace_scoped_and_expires(app, db, client):
    owner = make_user(app, "owner")
    viewer = make_user(app, "viewer")
    outsider = make_user(app, "outsider")
    ws = make_workspace(owner, {viewer: Role.VIEWER})
    path = f"/api/workspaces/{ws.id}/presence"
    assert client.post(path, headers=outsider.headers).status_code == 404
    grant(make_page(ws), outsider, Role.VIEWER)
    assert client.post(path, headers=outsider.headers).status_code == 403
    assert len(client.post(path, headers=owner.headers).get_json()["members"]) == 1
    assert len(client.post(path, headers=viewer.headers).get_json()["members"]) == 2
    db_session.execute(
        update(WorkspaceMember)
        .where(WorkspaceMember.user_id == viewer.id)
        .values(last_seen_at=datetime.now(UTC) - timedelta(minutes=2))
    )
    db_session.commit()
    result = client.post(path, headers=owner.headers).get_json()["members"]
    assert result == [{"id": str(owner.id), "display_name": owner.user.display_name}]
