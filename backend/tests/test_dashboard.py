import pytest

from tests.factories import grant, make_page, make_user, make_workspace
from ymer.models import Role

pytestmark = pytest.mark.db


def test_private_favourites_and_recent_history(app, client, db):
    owner = make_user(app, "owner")
    viewer = make_user(app, "viewer")
    workspace = make_workspace(owner, {viewer: Role.VIEWER})
    first = make_page(workspace, "First")
    second = make_page(workspace, "Second")
    base = f"/api/workspaces/{workspace.id}/dashboard"

    for page in (first, second):
        response = client.put(
            f"{base}/pages/{page.id}/favourite", json={"favourite": True}, headers=viewer.headers
        )
        assert response.status_code == 204
    assert client.post(f"{base}/pages/{first.id}/opened", headers=viewer.headers).status_code == 204
    response = client.put(
        base + "/favourites/order",
        json={"page_ids": [str(second.id), str(first.id)]},
        headers=viewer.headers,
    )
    assert response.status_code == 204
    data = client.get(base, headers=viewer.headers).get_json()
    assert [entry["page"]["id"] for entry in data["favourites"]] == [
        str(second.id),
        str(first.id),
    ]
    assert [entry["page"]["id"] for entry in data["recents"]] == [str(first.id)]
    assert data["page_count"] == 2
    assert len(data["modified"]) == 2
    own = client.get(base, headers=owner.headers).get_json()
    assert own["favourites"] == [] and own["recents"] == []

    assert client.delete(base + "/recents", headers=viewer.headers).status_code == 204
    data = client.get(base, headers=viewer.headers).get_json()
    assert data["recents"] == []
    assert len(data["favourites"]) == 2
    response = client.put(
        base + "/favourites/order",
        json={"page_ids": [str(first.id), str(first.id)]},
        headers=viewer.headers,
    )
    assert response.status_code == 409


def test_dashboard_guest_visibility_and_page_deletion(app, client, db):
    owner = make_user(app, "owner")
    guest = make_user(app, "guest")
    workspace = make_workspace(owner)
    visible = make_page(workspace, "Shared")
    hidden = make_page(workspace, "Private")
    grant(visible, guest, Role.VIEWER)
    base = f"/api/workspaces/{workspace.id}/dashboard"
    assert client.post(f"{base}/pages/{hidden.id}/opened", headers=guest.headers).status_code == 404
    response = client.put(
        f"{base}/pages/{visible.id}/favourite", json={"favourite": True}, headers=guest.headers
    )
    assert response.status_code == 204
    data = client.get(base, headers=guest.headers).get_json()
    assert data["page_count"] == 1
    assert [entry["page"]["id"] for entry in data["modified"]] == [str(visible.id)]
    assert len(data["favourites"]) == 1

    owner_base = f"/api/workspaces/{workspace.id}"
    response = client.delete(f"{owner_base}/pages/{visible.id}", headers=owner.headers)
    assert response.status_code == 204
    assert client.get(base, headers=guest.headers).status_code == 404
    assert client.get(base, headers=owner.headers).get_json()["page_count"] == 1
