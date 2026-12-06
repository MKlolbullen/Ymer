"""The customer portal: the intake form, the customer's private project page, and the
team's side of it (accepting, declining, messages, sign-off and links)."""

import io
import zipfile
from types import SimpleNamespace

import pytest

from tests.factories import make_user, make_workspace
from ymer import ratelimit
from ymer.content import outline
from ymer.db import db_session
from ymer.extensions import get_redis
from ymer.factory.runner import work_once
from ymer.models import (
    AuditEvent,
    CustomerProject,
    DocumentContent,
    FactoryChange,
    FactorySource,
    Page,
    PageType,
    Role,
)
from ymer.portal import token_hash
from ymer.ratelimit import PREFIX

pytestmark = pytest.mark.db

IDEA = {
    "name": "Grace Hopper",
    "email": "Grace@Example.com",
    "company": "Harbour Tours",
    "title": "Boat booking app",
    "idea": "Customers book a seat on our harbour boat tours and pay at the pier.\n\n"
    "We also want a list of today's bookings for the crew.",
    "goals": "Fewer phone bookings.",
    "audience": "Tourists and our crew.",
    "platforms": ["web", "android"],
    "timeline": "Before summer",
    "budget": "",
}


def set_settings(app, **changes):
    app.extensions["ymer_settings"] = app.extensions["ymer_settings"].model_copy(update=changes)


@pytest.fixture
def shop(app, db, client):
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    viewer = make_user(app, "viewer")
    ws = make_workspace(owner, {editor: Role.EDITOR, viewer: Role.VIEWER})
    base = f"/api/workspaces/{ws.id}"
    portal = client.put(
        f"{base}/intake-portal",
        json={"enabled": True, "title": "Start a project", "intro": "Tell us your idea."},
        headers=owner.headers,
    ).get_json()["portal"]
    form = "/api" + portal["path"]
    return SimpleNamespace(**locals())


def _submit(client, shop, **changes):
    resp = client.post(shop.form, json={**IDEA, **changes})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["path"]


def _request(client, shop):
    """Send an idea in; answers the customer's API url and the factory's API url."""
    path = _submit(client, shop)
    customer = db_session.query(CustomerProject).one()
    factory = f"{shop.base}/factories/{customer.factory_id}"
    return "/api" + path, factory


# --- the workspace's portal ---------------------------------------------------------------


def test_only_owners_set_up_the_portal(client, shop):
    assert (
        client.put(
            f"{shop.base}/intake-portal", json={"enabled": False}, headers=shop.editor.headers
        ).status_code
        == 403
    )
    got = client.get(f"{shop.base}/intake-portal", headers=shop.editor.headers).get_json()
    assert got["portal"] is None and got["can_edit"] is False and got["projects"] == []
    mine = client.get(f"{shop.base}/intake-portal", headers=shop.owner.headers).get_json()
    assert mine["portal"]["enabled"] and mine["portal"]["title"] == "Start a project"
    assert mine["can_edit"] is True


def test_the_form_is_public_while_enabled(client, shop):
    form = client.get(shop.form)
    assert form.status_code == 200 and form.headers["Cache-Control"] == "no-store"
    assert form.get_json()["title"] == "Start a project"
    assert form.get_json()["team"] == "Test workspace"

    client.put(f"{shop.base}/intake-portal", json={"enabled": False}, headers=shop.owner.headers)
    assert client.get(shop.form).status_code == 404
    assert client.post(shop.form, json=IDEA).status_code == 404

    client.put(f"{shop.base}/intake-portal", json={"enabled": True}, headers=shop.owner.headers)
    rotated = client.post(
        f"{shop.base}/intake-portal/rotate", headers=shop.owner.headers
    ).get_json()["portal"]
    assert client.get(shop.form).status_code == 404  # the old link is off
    assert client.get("/api" + rotated["path"]).status_code == 200
    assert client.get("/api/intake/x").status_code == 404


def test_an_idea_becomes_a_factory_with_a_spec(client, shop):
    path = _submit(client, shop)
    assert path.startswith("/portal/") and len(path) == len("/portal/") + 43

    customer = db_session.query(CustomerProject).one()
    assert customer.email == "grace@example.com" and customer.status == "new"
    assert customer.access_hash == token_hash(path.rsplit("/", 1)[1])  # only the hash is kept
    factory = db_session.get(Page, customer.factory_id)
    assert factory.type is PageType.FACTORY and factory.title == "Boat booking app"
    folder = db_session.get(Page, factory.parent_id)
    assert folder.title == "Customer requests" and folder.parent_id is None
    assert factory.created_by_id == shop.owner.id

    source = db_session.query(FactorySource).filter_by(factory_id=factory.id).one()
    assert source.page_id == customer.spec_page_id
    spec = outline(db_session.get(DocumentContent, source.page_id).state, PageType.DOCUMENT)
    assert "Sent in by Grace Hopper (Harbour Tours)" in spec
    assert "## The idea" in spec and "pay at the pier" in spec
    assert "- Android" in spec and "## Budget" not in spec
    assert "grace@example.com" not in spec  # the email stays out of the workspace's pages

    # A second idea goes under the same folder.
    _submit(client, shop, title="Second idea")
    assert db_session.query(Page).filter_by(title="Customer requests").count() == 1

    listed = client.get(f"{shop.base}/intake-portal", headers=shop.viewer.headers).get_json()
    # Newest first; both arrive within one test transaction, so compare as a set here.
    assert {p["title"] for p in listed["projects"]} == {"Second idea", "Boat booking app"}
    assert "events" not in listed["projects"][0]
    assert db_session.query(AuditEvent).filter_by(action="customer.submit").count() == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"email": "not-an-email"},
        {"idea": "too short"},
        {"platforms": ["playstation"]},
        {"name": ""},
    ],
)
def test_the_form_checks_what_is_sent(client, shop, changes):
    assert client.post(shop.form, json={**IDEA, **changes}).status_code == 422
    assert db_session.query(CustomerProject).count() == 0


def test_bots_that_fill_the_hidden_field_get_nothing(client, shop):
    resp = client.post(shop.form, json={**IDEA, "website": "http://spam.example"})
    assert resp.status_code == 201 and resp.get_json()["path"] is None
    assert db_session.query(CustomerProject).count() == 0


def test_the_form_is_rate_limited(app, client, shop, monkeypatch):
    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(time=lambda: 1_800_000_001.0))
    with app.app_context():
        redis = get_redis()
        for key in redis.scan_iter(f"{PREFIX}:*"):
            redis.delete(key)
    set_settings(app, rate_limit_enabled=True, rate_limit_intake=2, rate_limit_api=0)
    _submit(client, shop)
    _submit(client, shop)
    assert client.post(shop.form, json=IDEA).status_code == 429


# --- the customer's page and the team's side ------------------------------------------


def test_a_new_request_waits_for_the_team(client, shop):
    portal, factory = _request(client, shop)
    view = client.get(portal)
    assert view.headers["Cache-Control"] == "no-store"
    assert view.headers["Referrer-Policy"] == "no-referrer"
    project = view.get_json()["project"]
    assert project["stage"] == "received" and project["status"] == "new"
    assert "pay at the pier" in project["request"]
    assert project["brief"] is None and project["questions"] == [] and project["releases"] == []
    assert [e["kind"] for e in project["events"]] == ["submitted"]

    # Messages go both ways; the customer sees the member's name only.
    assert client.post(f"{portal}/messages", json={"body": "Any news?"}).status_code == 201
    team = client.post(
        f"{factory}/customer/messages",
        json={"body": "Looking at it today."},
        headers=shop.editor.headers,
    ).get_json()["customer"]
    assert [e["kind"] for e in team["events"]] == ["submitted", "message", "message"]
    assert team["email"] == "grace@example.com"
    seen = client.get(portal).get_json()["project"]["events"][-1]
    assert seen["author"] == "team" and seen["name"] == "Editor" and "user_id" not in seen

    # The customer cannot do anything that needs the team to have taken it on.
    assert client.post(f"{portal}/signoff").status_code == 409

    summary = client.get(factory, headers=shop.viewer.headers).get_json()["factory"]["customer"]
    assert summary["name"] == "Grace Hopper" and summary["status"] == "new"


def test_declining_tells_the_customer_why(client, shop):
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    assert (
        client.post(f"{factory}/customer/decline", json={"reason": " "}, headers=h).status_code
        == 400
    )
    assert (
        client.post(
            f"{factory}/customer/decline", json={"reason": "x"}, headers=shop.viewer.headers
        ).status_code
        == 403
    )
    client.post(f"{factory}/customer/decline", json={"reason": "We do not build games."}, headers=h)
    project = client.get(portal).get_json()["project"]
    assert project["stage"] == "declined" and project["decline_reason"] == "We do not build games."
    assert client.post(f"{portal}/messages", json={"body": "Please?"}).status_code == 409


def test_brief_questions_and_sign_off(client, shop):
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    assert client.post(f"{factory}/customer/accept", headers=h).status_code == 200
    assert client.post(f"{factory}/customer/accept", headers=h).status_code == 409

    data = client.post(f"{factory}/brief", headers=h).get_json()["factory"]
    assert data["questions"], "the demo model asks about gaps in the notes"
    project = client.get(portal).get_json()["project"]
    assert project["stage"] == "brief" and project["brief"]
    assert "## Sources" not in project["brief"]  # links to the team's own pages stay out
    assert project["team"] == "Test workspace"
    assert project["can_answer"] and not project["can_sign"]
    assert len(project["questions"]) == len(data["questions"])

    # Signing off needs every question answered (or closed by the team).
    assert client.post(f"{portal}/signoff").status_code == 409
    first, *rest = data["questions"]
    resp = client.post(f"{portal}/questions/{first['id']}", json={"answer": "Card at the pier."})
    assert resp.status_code == 200
    answered = resp.get_json()["project"]["questions"][0]
    assert answered["status"] == "answered" and answered["answer"] == "Card at the pier."
    for q in rest:
        client.patch(f"{factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    if rest:  # a question the team closed cannot be answered
        closed = client.post(f"{portal}/questions/{rest[0]['id']}", json={"answer": "x"})
        assert closed.status_code == 409

    # The team cannot approve until the customer signs this brief off.
    resp = client.post(f"{factory}/approve", headers=h)
    assert resp.status_code == 409 and "signed off" in resp.get_json()["message"]

    project = client.post(f"{portal}/signoff").get_json()["project"]
    assert project["brief_signed"] and not project["can_sign"]
    assert client.post(f"{portal}/signoff").status_code == 409

    # A rewritten brief is a new page, so the sign-off no longer counts.
    client.post(f"{factory}/brief", headers=h)
    team = client.get(f"{factory}/customer", headers=h).get_json()["customer"]
    assert team["brief_signed"] is False
    assert client.post(f"{factory}/approve", headers=h).status_code == 409

    # The team can choose not to wait.
    client.patch(f"{factory}/customer", json={"require_signoff": False}, headers=h)
    factory_data = client.get(factory, headers=h).get_json()["factory"]
    for q in factory_data["questions"]:
        if q["status"] == "open":
            client.patch(f"{factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    assert client.post(f"{factory}/approve", headers=h).status_code == 200
    assert client.get(portal).get_json()["project"]["stage"] == "design"
    assert client.post(f"{portal}/signoff").status_code == 409


def test_releases_review_download_and_changes(app, client, shop):
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    client.post(f"{factory}/customer/accept", headers=h)
    client.patch(f"{factory}/customer", json={"require_signoff": False}, headers=h)
    data = client.post(f"{factory}/brief", headers=h).get_json()["factory"]
    for q in data["questions"]:
        client.patch(f"{factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    assert client.post(f"{factory}/approve", headers=h).status_code == 200
    client.post(f"{factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{factory}/approve-plan", headers=h)
    client.post(f"{factory}/runs", headers=h)
    assert client.get(portal).get_json()["project"]["stage"] == "build"
    work_once(app)
    assert (
        client.post(f"{factory}/releases", json={"notes": "First cut."}, headers=h).status_code
        == 201
    )

    project = client.get(portal).get_json()["project"]
    assert project["stage"] == "review"
    (release,) = project["releases"]
    assert release["number"] == 1 and release["notes"] == "First cut." and release["preview"]
    assert release["decision"] is None and project["can_request_changes"]

    zipped = client.get(f"{portal}/releases/1/download")
    assert zipped.status_code == 200 and zipped.mimetype == "application/zip"
    assert any(
        n.endswith("/index.html") for n in zipfile.ZipFile(io.BytesIO(zipped.data)).namelist()
    )
    assert client.get(f"{portal}/releases/9/download").status_code == 404

    link = client.post(f"{portal}/releases/1/preview").get_json()
    assert link["url"].startswith("/api/factory-preview/")
    page = client.get(link["url"])
    assert page.status_code == 200 and page.headers["Content-Security-Policy"].startswith("sandbox")

    resp = client.post(
        f"{portal}/releases/1/changes", json={"title": "Show prices in euro", "detail": "Not SEK."}
    )
    assert resp.status_code == 201
    assert resp.get_json()["project"]["releases"][0]["decision"] == "changes"
    change = db_session.query(FactoryChange).one()
    assert change.origin == "customer" and change.status == "open" and change.created_by_id is None
    assert "Not SEK." in change.detail
    team = client.get(factory, headers=h).get_json()["factory"]
    assert team["changes"][0]["title"] == "Show prices in euro"

    project = client.post(f"{portal}/releases/1/accept", json={"comment": "Works!"}).get_json()[
        "project"
    ]
    assert project["stage"] == "delivered" and project["releases"][0]["decision"] == "accepted"

    # A new link ends the old one, and previews made with it.
    resp = client.post(f"{factory}/customer/link", headers=h).get_json()
    assert resp["path"].startswith("/portal/") and resp["customer"]["link_active"]
    assert client.get(portal).status_code == 404
    assert client.get(link["url"]).status_code == 404
    new = "/api" + resp["path"]
    assert client.get(new).status_code == 200
    client.delete(f"{factory}/customer/link", headers=h)
    assert client.get(new).status_code == 404


def test_customer_routes_need_the_right_role_and_a_portal_factory(client, shop):
    _portal, factory = _request(client, shop)
    assert client.post(f"{factory}/customer/link", headers=shop.viewer.headers).status_code == 403
    assert client.post(f"{factory}/customer/accept", headers=shop.viewer.headers).status_code == 403
    assert client.get(f"{factory}/customer", headers=shop.viewer.headers).status_code == 200
    stranger = make_user(client.application, "stranger")
    assert client.get(f"{factory}/customer", headers=stranger.headers).status_code == 404

    plain = client.post(
        f"{shop.base}/pages",
        json={"type": "factory", "title": "Own idea"},
        headers=shop.editor.headers,
    ).get_json()["page"]
    url = f"{shop.base}/factories/{plain['id']}"
    assert client.get(f"{url}/customer", headers=shop.editor.headers).status_code == 404
    assert client.get(url, headers=shop.editor.headers).get_json()["factory"]["customer"] is None
    assert client.get("/api/portal/" + "x" * 43).status_code == 404
    assert client.get("/api/portal/short").status_code == 404
