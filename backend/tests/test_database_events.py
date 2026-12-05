import uuid

import pytest

from tests.conftest import TEST_COLLAB_SECRET
from tests.factories import make_user, make_workspace
from ymer.database_events import workspace_change
from ymer.models import Role


def test_change_routing():
    wid = uuid.uuid4()
    args = {"workspace_id": wid}
    assert workspace_change("api.databases.update_row", "PATCH", args) == wid
    assert workspace_change("api.databases.chart", "POST", args) is None
    assert workspace_change("api.databases.list_rows", "GET", args) is None
    assert workspace_change("api.polish.presence", "POST", args) is None
    assert workspace_change("api.templates.duplicate_page", "POST", args) == wid
    assert workspace_change("api.pages.create_page", "POST", None) is None


@pytest.mark.db
def test_workspace_events_auth(app, client, db):
    owner = make_user(app, "owner")
    member = make_user(app, "member")
    stranger = make_user(app, "stranger")
    workspace = make_workspace(owner, {member: Role.VIEWER})
    name = f"workspace-events:{workspace.id}"
    headers = {"X-Ymer-Collab-Secret": TEST_COLLAB_SECRET}
    for actor in (owner, member, stranger):
        token = actor.headers["Authorization"].removeprefix("Bearer ")
        response = client.post(
            "/internal/collab/authorize",
            json={"document": name, "token": token},
            headers=headers,
        )
        if actor is stranger:
            assert response.status_code == 404
        else:
            assert response.status_code == 200
            assert response.get_json()["read_only"] is True


@pytest.mark.db
def test_only_successful_mutations_notify(app, client, db, monkeypatch):
    owner = make_user(app, "owner")
    viewer = make_user(app, "viewer")
    workspace = make_workspace(owner, {viewer: Role.VIEWER})
    seen = []
    monkeypatch.setattr("ymer.api.publish_change", seen.append)
    base = f"/api/workspaces/{workspace.id}"
    response = client.post(
        base + "/pages", json={"type": "database"}, headers=owner.headers
    )
    assert response.status_code == 201
    database_id = response.get_json()["page"]["id"]
    seen.clear()
    rows = f"{base}/databases/{database_id}/rows"
    assert client.post(rows, json={}, headers=viewer.headers).status_code == 403
    assert client.get(rows, headers=owner.headers).status_code == 200
    assert seen == []
    assert client.post(rows, json={}, headers=owner.headers).status_code == 201
    assert seen == [workspace.id]
