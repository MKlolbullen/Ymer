import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import delete

from tests.conftest import TEST_COLLAB_SECRET
from tests.factories import make_user, make_workspace
from ymer.database_events import workspace_change
from ymer.db import db_session
from ymer.models import Role, User, Workspace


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
    response = client.post(base + "/pages", json={"type": "database"}, headers=owner.headers)
    assert response.status_code == 201
    database_id = response.get_json()["page"]["id"]
    seen.clear()
    rows = f"{base}/databases/{database_id}/rows"
    assert client.post(rows, json={}, headers=viewer.headers).status_code == 403
    assert client.get(rows, headers=owner.headers).status_code == 200
    assert seen == []
    assert client.post(rows, json={}, headers=owner.headers).status_code == 201
    assert seen == [workspace.id]


@pytest.mark.db
def test_concurrent_row_patches_preserve_unrelated_values(app, migrated_database, monkeypatch):
    # Independent connections and real commits, unlike the usual savepoint fixture.
    from ymer.api import databases

    with app.app_context():
        owner = make_user(app, "concurrent-owner")
        workspace = make_workspace(owner)
        user_id, workspace_id = owner.user.id, workspace.id
        headers = owner.headers.copy()
    base = f"/api/workspaces/{workspace_id}"
    first_entered, release_first, second_entered = Event(), Event(), Event()
    try:
        with app.test_client() as client:
            response = client.post(base + "/pages", json={"type": "database"}, headers=headers)
            assert response.status_code == 201
            database_id = response.get_json()["page"]["id"]
            path = f"{base}/databases/{database_id}"
            title = client.get(path, headers=headers).get_json()["properties"][0]["id"]
            response = client.post(
                path + "/properties", json={"name": "Details", "type": "text"}, headers=headers
            )
            assert response.status_code == 201
            details = response.get_json()["property"]["id"]
            response = client.post(path + "/rows", json={}, headers=headers)
            assert response.status_code == 201
            row_path = path + "/rows/" + response.get_json()["row"]["id"]

        original = databases._write_values

        def delayed(scope, page, props, row, values):
            if title in values:
                first_entered.set()
                assert release_first.wait(10)
            elif details in values:
                second_entered.set()
            return original(scope, page, props, row, values)

        monkeypatch.setattr(databases, "_write_values", delayed)

        def write(values):
            with app.test_client() as client:
                return client.patch(row_path, json={"values": values}, headers=headers).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(write, {title: "First edit"})
            try:
                assert first_entered.wait(5)
                second = pool.submit(write, {details: "Second edit"})
                assert not second_entered.wait(0.25)
            finally:
                release_first.set()
            assert first.result(timeout=10) == 200
            assert second.result(timeout=10) == 200

        with app.test_client() as client:
            row = client.get(row_path, headers=headers).get_json()["row"]
        assert row["values"][title] == "First edit"
        assert row["values"][details] == "Second edit"
    finally:
        release_first.set()
        with app.app_context():
            db_session.execute(delete(Workspace).where(Workspace.id == workspace_id))
            db_session.execute(delete(User).where(User.id == user_id))
            db_session.commit()
