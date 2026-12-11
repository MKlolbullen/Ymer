"""Customer portal email: what customers and the team are told, the outbox, and SMTP."""

import smtplib
from types import SimpleNamespace

import pytest

from tests.factories import make_user, make_workspace
from tests.test_portal import IDEA, set_settings
from ymer import mail
from ymer.db import db_session
from ymer.factory.runner import work_once
from ymer.models import CustomerProject, EmailMessage, Role

pytestmark = pytest.mark.db

BASE = "https://ymer.example.com"


@pytest.fixture
def outbox():
    mail.sent.clear()
    yield mail.sent
    mail.sent.clear()


@pytest.fixture
def shop(app, db, client, outbox):
    set_settings(app, email_backend="memory", email_send_inline=True, public_url=BASE + "/")
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    ws = make_workspace(owner, {editor: Role.EDITOR})
    base = f"/api/workspaces/{ws.id}"
    portal = client.put(
        f"{base}/intake-portal", json={"enabled": True}, headers=owner.headers
    ).get_json()["portal"]
    return SimpleNamespace(form="/api" + portal["path"], **locals())


def _request(client, shop):
    resp = client.post(shop.form, json=IDEA)
    assert resp.status_code == 201
    customer = db_session.query(CustomerProject).one()
    return "/api" + resp.get_json()["path"], f"{shop.base}/factories/{customer.factory_id}"


def _to(outbox, address):
    return [m for m in outbox if m.to == address]


def test_a_request_emails_the_customer_their_link_and_the_owners(client, shop, outbox):
    portal, _factory = _request(client, shop)
    secret = portal.rsplit("/", 1)[1]
    (mine,) = _to(outbox, "grace@example.com")
    assert mine.kind == "customer.submitted" and "Boat booking app" in mine.subject
    assert f"{BASE}/portal/{secret}" in mine.body  # the link works from the email
    assert "Hi Grace Hopper" in mine.body

    (team,) = _to(outbox, shop.owner.user.email)
    assert team.kind == "team.submitted" and "pay at the pier" in team.body
    assert f"{BASE}/w/{shop.ws.id}/p/" in team.body
    assert not _to(outbox, shop.editor.user.email)  # owners only, by default

    # Sent messages keep no body: it held the private link.
    rows = db_session.query(EmailMessage).all()
    assert {r.status for r in rows} == {"sent"} and {r.body for r in rows} == {""}


def test_email_off_changes_nothing(app, client, shop, outbox):
    set_settings(app, email_backend="auto", smtp_host=None)
    _request(client, shop)
    assert outbox == [] and db_session.query(EmailMessage).count() == 0
    got = client.get(f"{shop.base}/intake-portal", headers=shop.owner.headers).get_json()
    assert got["email"] is False
    assert client.post("/api/portal/lost-link", json={"email": "a@b.co"}).status_code == 404


def test_the_team_and_the_customer_hear_about_each_step(client, shop, outbox):
    portal, factory = _request(client, shop)
    h = shop.editor.headers
    outbox.clear()

    client.post(f"{factory}/customer/accept", headers=h)
    client.post(f"{factory}/customer/messages", json={"body": "Hello Grace!"}, headers=h)
    assert [m.kind for m in outbox] == ["customer.accepted", "customer.message"]
    assert "Hello Grace!" in outbox[1].body
    # Later emails never carry the link (it is not stored); they say where to get one.
    assert "/portal/" not in outbox[1].body.replace(f"{BASE}/portal\n", "")
    assert f"{BASE}/portal\n" in outbox[1].body

    outbox.clear()
    client.post(f"{portal}/messages", json={"body": "When is it ready?"})
    (note,) = outbox
    assert note.to == shop.owner.user.email and note.kind == "team.message"
    assert "When is it ready?" in note.body

    # A brief, its questions and the sign-off.
    outbox.clear()
    data = client.post(f"{factory}/brief", headers=h).get_json()["factory"]
    (brief,) = outbox
    assert brief.kind == "customer.brief"
    assert f"{len(data['questions'])} question" in brief.body
    outbox.clear()
    for q in data["questions"]:
        client.post(f"{portal}/questions/{q['id']}", json={"answer": "Yes."})
    assert [m.kind for m in outbox] == ["team.answer"] * len(data["questions"])
    outbox.clear()
    client.post(f"{portal}/signoff")
    assert [m.kind for m in outbox] == ["team.signoff"]


def test_releases_and_acceptance(app, client, shop, outbox):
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
    outbox.clear()
    client.post(f"{factory}/releases", json={"notes": "First cut."}, headers=h)
    (ready,) = outbox
    assert ready.kind == "customer.release" and "Release 1" in ready.subject
    assert "First cut." in ready.body

    outbox.clear()
    client.post(f"{portal}/releases/1/changes", json={"title": "Euro prices"})
    client.post(f"{portal}/releases/1/accept", json={"comment": "Works!"})
    assert [m.kind for m in outbox] == ["team.changes_requested", "team.release_accepted"]
    assert "Euro prices" in outbox[0].body and "Works!" in outbox[1].body


def test_declining_emails_the_reason(client, shop, outbox):
    _portal, factory = _request(client, shop)
    outbox.clear()
    client.post(
        f"{factory}/customer/decline",
        json={"reason": "We do not build games."},
        headers=shop.editor.headers,
    )
    (declined,) = outbox
    assert declined.kind == "customer.declined" and "We do not build games." in declined.body


def test_portal_email_settings(client, shop, outbox):
    url = f"{shop.base}/intake-portal"
    h = shop.owner.headers
    assert client.put(url, json={"team_email": "nope"}, headers=h).status_code == 422
    saved = client.put(
        url, json={"team_email": " Sales@Example.com ", "email_customers": False}, headers=h
    ).get_json()["portal"]
    assert saved["team_email"] == "sales@example.com" and saved["email_customers"] is False
    assert client.get(url, headers=h).get_json()["email"] is True

    portal, factory = _request(client, shop)
    assert [(m.to, m.kind) for m in outbox] == [("sales@example.com", "team.submitted")]

    # A new link is still emailed when asked for: there is no other way to get it.
    outbox.clear()
    resp = client.post(f"{factory}/customer/link", headers=shop.editor.headers).get_json()
    assert resp["emailed"] is True
    (link,) = outbox
    assert link.kind == "customer.link" and f"{BASE}{resp['path']}" in link.body
    assert link.reply_to == "sales@example.com"

    outbox.clear()
    resp = client.post(
        f"{factory}/customer/link", json={"email": False}, headers=shop.editor.headers
    ).get_json()
    assert resp["emailed"] is False and outbox == []

    client.put(url, json={"email_team": False, "team_email": ""}, headers=h)
    client.post("/api" + resp["path"] + "/messages", json={"body": "Hi"})
    assert outbox == []


def test_a_lost_link_is_emailed_to_its_owner_only(client, shop, outbox):
    portal, factory = _request(client, shop)
    outbox.clear()
    resp = client.post("/api/portal/lost-link", json={"email": "nobody@example.com"})
    assert resp.status_code == 202 and outbox == []

    resp = client.post("/api/portal/lost-link", json={"email": " GRACE@example.com"})
    assert resp.status_code == 202 and resp.get_json() == {"sent": True}
    (link,) = outbox
    assert link.to == "grace@example.com" and link.kind == "customer.link"
    new = link.body.split(f"{BASE}/portal/", 1)[1].split()[0]
    assert client.get(portal).status_code == 404  # the old link was replaced
    assert client.get(f"/api/portal/{new}").status_code == 200

    # A link the team turned off is not brought back.
    client.delete(f"{factory}/customer/link", headers=shop.editor.headers)
    outbox.clear()
    client.post("/api/portal/lost-link", json={"email": "grace@example.com"})
    assert outbox == []


def test_failed_sends_are_retried_then_given_up(app, client, shop, outbox, monkeypatch):
    set_settings(app, email_max_attempts=2)

    def broken(settings, message, backend=None):
        raise mail.MailError("SMTP is down")

    monkeypatch.setattr(mail, "send", broken)
    _request(client, shop)
    rows = db_session.query(EmailMessage).all()
    assert rows and all(r.status == "pending" and r.attempts == 1 for r in rows)
    assert all("SMTP is down" in r.last_error and r.body for r in rows)

    # Not due yet: nothing is tried again.
    settings = app.extensions["ymer_settings"]
    assert mail.deliver_due(db_session, settings) == 0
    for r in rows:
        r.next_attempt_at = r.created_at
    db_session.commit()
    assert mail.deliver_due(db_session, settings) == 0
    assert all(r.status == "failed" and r.body == "" for r in rows)


def test_headers_stay_on_one_line(client, shop, outbox):
    client.post(shop.form, json={**IDEA, "title": "Boat\r\nBcc: evil@example.com"})
    (mine,) = _to(outbox, "grace@example.com")
    assert "\n" not in mine.subject and "\r" not in mine.subject
    message = mail.mime(client.application.extensions["ymer_settings"], mine)
    assert message["Bcc"] is None


class FakeSmtp:
    instances: list["FakeSmtp"] = []

    def __init__(self, host, port, timeout=None, context=None, starttls=True):
        self.host, self.port, self.calls = host, port, []
        self.offers_tls = FakeSmtp.offers_tls
        FakeSmtp.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        return self.offers_tls

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.calls.append(("send", message["To"], message["From"]))


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSmtp.instances, FakeSmtp.offers_tls = [], True
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)
    return FakeSmtp


def _smtp_settings(**changes):
    from ymer.config import Settings

    base = {
        "smtp_host": "smtp.example.com",
        "smtp_from": "Ymer <ymer@example.com>",
        "smtp_user": "ymer",
        "smtp_password": "secret",
    }
    return Settings(**{**base, **changes})


MESSAGE = mail.Outgoing(to="a@example.com", subject="Hi", body="Hello", reply_to=None, kind="t")


def test_smtp_uses_starttls_and_logs_in(fake_smtp):
    settings = _smtp_settings()
    assert mail.backend_of(settings) == "smtp"
    mail.send(settings, MESSAGE)
    (smtp,) = fake_smtp.instances
    assert (smtp.host, smtp.port) == ("smtp.example.com", 587)
    assert smtp.calls == [
        "ehlo",
        "starttls",
        "ehlo",
        ("login", "ymer", "secret"),
        ("send", "a@example.com", "Ymer <ymer@example.com>"),
    ]


def test_smtp_never_sends_a_password_in_the_clear(fake_smtp):
    fake_smtp.offers_tls = False
    with pytest.raises(mail.MailError, match="STARTTLS"):
        mail.send(_smtp_settings(smtp_host="mail.example.com:25"), MESSAGE)
    # A local relay with no password may go without.
    mail.send(_smtp_settings(smtp_host="localhost:25", smtp_user=None, smtp_password=None), MESSAGE)
    assert fake_smtp.instances[-1].calls[-1][0] == "send"


def test_smtp_port_465_and_auto_off():
    from ymer.config import Settings

    assert mail.backend_of(Settings(smtp_host="smtp.example.com")) == "off"  # no sender
    assert mail._server(_smtp_settings(smtp_host="smtp.example.com:465")) == (
        "smtp.example.com",
        465,
    )
    with pytest.raises(mail.MailError):
        mail._server(_smtp_settings(smtp_host="smtp.example.com:abc"))


def test_the_form_says_the_link_is_emailed_and_live_apps_are_announced(client, shop, outbox):
    assert client.get(shop.form).get_json()["emails"] is True
    _portal, factory = _request(client, shop)
    client.post(f"{factory}/customer/accept", headers=shop.editor.headers)
    outbox.clear()

    from ymer.factory.deploy import _tell_customer_live

    customer = db_session.query(CustomerProject).one()
    row = SimpleNamespace(
        simulated=False, url="https://boat.example.app", factory_id=customer.factory_id
    )
    with client.application.app_context():  # as in the deploy worker
        _tell_customer_live(db_session, row)
        _tell_customer_live(db_session, SimpleNamespace(**{**vars(row), "simulated": True}))
        db_session.commit()
    mail.deliver_due(db_session, client.application.extensions["ymer_settings"])
    (live,) = outbox
    assert live.kind == "customer.live" and "https://boat.example.app" in live.body
