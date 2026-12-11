"""Workspace proposals, transactional review and actor-bound Factory calls."""

import uuid

import pytest
from sqlalchemy import select
from werkzeug.exceptions import Forbidden

from tests.factories import grant, make_page, make_user, make_workspace
from ymer.content import outline
from ymer.db import db_session
from ymer.factory.agent import function_tools, validate_input
from ymer.models import (
    AuditEvent,
    DocumentContent,
    FactoryProject,
    FactoryRun,
    Page,
    PageType,
    Proposal,
    Role,
)
from ymer.proposals import propose_factory_document

pytestmark = pytest.mark.db


@pytest.fixture
def actors(app):
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    viewer = make_user(app, "viewer")
    outsider = make_user(app, "outsider")
    ws = make_workspace(owner, {editor: Role.EDITOR, viewer: Role.VIEWER})
    parent = make_page(ws, "Project")
    return owner, editor, viewer, outsider, ws, parent


def test_accept_edit_and_replay(app, db, client, actors):
    owner, editor, viewer, outsider, ws, parent = actors
    path = f"/api/workspaces/{ws.id}/proposals"
    body = {
        "kind": "create_page",
        "anchor_page_id": str(parent.id),
        "title": "Draft title",
        "content_md": "Draft text",
    }
    assert client.post(path, headers=viewer.headers, json=body).status_code == 403
    assert client.get(path, headers=outsider.headers).status_code == 404
    response = client.post(path, headers=editor.headers, json=body)
    assert response.status_code == 201
    proposal = response.json["proposal"]
    assert proposal["status"] == "pending" and proposal["result_page_id"] is None
    assert not db_session.scalars(select(Page).where(Page.parent_id == parent.id)).all()
    assert client.get(path, headers=viewer.headers).json["proposals"] == []
    endpoint = f"{path}/{proposal['id']}/accept"
    assert client.post(endpoint, headers=viewer.headers, json={}).status_code == 403
    accepted = client.post(
        endpoint,
        headers=owner.headers,
        json={"title": "Reviewed", "content_md": "# Spec\n\nAccepted text"},
    )
    assert accepted.status_code == 200
    data = accepted.json["proposal"]
    assert data["status"] == "accepted"
    assert data["payload"]["title"] == "Draft title"
    assert data["reviewed_payload"]["title"] == "Reviewed"
    lineage_path = f"/api/workspaces/{ws.id}/lineage?page_id={data['result_page_id']}"
    lineage = client.get(lineage_path, headers=owner.headers).json
    assert len(lineage["edges"]) == 1
    assert lineage["edges"][0]["to"]["id"] == proposal["id"]
    assert client.get(lineage_path, headers=viewer.headers).json["edges"] == []
    assert data["reviewer_id"] == str(owner.id)
    page_id = uuid.UUID(data["result_page_id"])
    page = db_session.get(Page, page_id)
    assert page.title == "Reviewed"
    state = db_session.get(DocumentContent, page_id)
    assert "Accepted text" in outline(state.state, page.type)
    again = client.post(endpoint, headers=owner.headers, json={}).json["proposal"]
    assert again["result_page_id"] == data["result_page_id"]
    assert len(client.get(lineage_path, headers=owner.headers).json["edges"]) == 1
    assert len(db_session.scalars(select(Page).where(Page.parent_id == parent.id)).all()) == 1
    rejected = client.post(f"{path}/{proposal['id']}/reject", headers=owner.headers, json={})
    assert rejected.status_code == 409
    audit = db_session.scalars(
        select(AuditEvent).where(AuditEvent.target_id == proposal["id"])
    ).all()
    assert {event.action for event in audit} == {"proposal.created", "proposal.accepted"}
    assert len(audit) == 2


def test_an_accepted_page_goes_after_its_siblings(app, db, client, actors):
    # As any new page does (ymer.pages.next_position); it used to be given position 0,
    # which after a drag and drop in the tree showed it second.
    owner, _, _, _, ws, parent = actors
    for position, title in enumerate(("first", "second", "third")):
        make_page(ws, title, parent=parent).position = position
    db_session.commit()
    path = f"/api/workspaces/{ws.id}/proposals"
    for kind in ("create_page", "create_database"):
        draft = {"kind": kind, "anchor_page_id": str(parent.id), "title": kind}
        proposal = client.post(path, headers=owner.headers, json=draft).json["proposal"]
        accepted = client.post(f"{path}/{proposal['id']}/accept", headers=owner.headers, json={})
        assert accepted.status_code == 200, accepted.json
    children = db_session.scalars(
        select(Page).where(Page.parent_id == parent.id).order_by(Page.position, Page.created_at)
    ).all()
    assert [(p.title, p.position) for p in children][3:] == [
        ("create_page", 3),
        ("create_database", 4),
    ]


def test_stale_rename_and_revoked_actor(app, db, client, actors):
    owner, editor, _, _, ws, parent = actors
    path = f"/api/workspaces/{ws.id}/proposals"
    draft = {"kind": "rename_page", "anchor_page_id": str(parent.id), "title": "New title"}
    response = client.post(path, headers=editor.headers, json=draft)
    proposal = response.json["proposal"]["id"]
    page_path = f"/api/workspaces/{ws.id}/pages/{parent.id}"
    changed = client.patch(page_path, headers=owner.headers, json={"title": "Changed"})
    assert changed.status_code == 200
    stale = client.post(f"{path}/{proposal}/accept", headers=owner.headers, json={})
    assert stale.status_code == 409
    response = client.post(path, headers=editor.headers, json=draft)
    second = response.json["proposal"]["id"]
    grant(parent, editor, Role.VIEWER)
    assert client.get(path, headers=editor.headers).json["proposals"] == []
    denied = client.post(f"{path}/{second}/accept", headers=owner.headers, json={})
    assert denied.status_code == 403
    rejected = client.post(
        f"{path}/{second}/reject", headers=owner.headers, json={"comment": "No longer relevant"}
    )
    assert rejected.status_code == 200
    assert client.get(page_path, headers=owner.headers).json["page"]["title"] == "Changed"


def test_database_creation_and_spoofing_denied(app, db, client, actors):
    owner, editor, _, _, ws, parent = actors
    path = f"/api/workspaces/{ws.id}/proposals"
    draft = {"kind": "create_database", "title": "New database"}
    spoofed = client.post(
        path, headers=editor.headers, json={**draft, "source_run_id": str(uuid.uuid4())}
    )
    assert spoofed.status_code == 422
    other = make_page(make_workspace(owner))
    foreign = client.post(
        path, headers=editor.headers, json={**draft, "anchor_page_id": str(other.id)}
    )
    assert foreign.status_code == 404
    response = client.post(
        path, headers=editor.headers, json={**draft, "anchor_page_id": str(parent.id)}
    )
    proposal = response.json["proposal"]["id"]
    accepted = client.post(f"{path}/{proposal}/accept", headers=owner.headers, json={})
    result = accepted.json["proposal"]["result_page_id"]
    database = client.get(f"/api/workspaces/{ws.id}/databases/{result}", headers=owner.headers)
    assert database.status_code == 200
    assert any(p["type"] == "title" for p in database.json["properties"])


def test_factory_tool_bound_to_run_and_deduplicated(app, db, actors):
    _, editor, _, _, ws, _ = actors
    factory = make_page(ws, "Factory", type=PageType.FACTORY)
    db_session.add(FactoryProject(page_id=factory.id))
    db_session.flush()
    run = FactoryRun(factory_id=factory.id, started_by_id=editor.id)
    db_session.add(run)
    db_session.commit()
    body = {"title": "Generated spec", "content_md": "Proposed content"}
    first = propose_factory_document(db_session, run, "call-one", body)
    second = propose_factory_document(db_session, run, "call-one", body)
    assert first.id == second.id
    assert first.source_run_id == run.id and first.anchor_page_id == factory.id
    assert first.actor_id == editor.id and first.status == "pending"
    db_session.commit()
    proposals = db_session.scalars(select(Proposal).where(Proposal.source_run_id == run.id)).all()
    assert len(proposals) == 1
    assert not db_session.scalars(select(Page).where(Page.parent_id == factory.id)).all()
    grant(factory, editor, Role.VIEWER)
    with pytest.raises(Forbidden):
        propose_factory_document(db_session, run, "call-two", body)


def test_workspace_tool_schema_opt_in():
    assert "propose_document" not in {t["function"]["name"] for t in function_tools()}
    assert "propose_document" in {t["function"]["name"] for t in function_tools(True)}
    assert validate_input("propose_document", {"title": "T", "content_md": "C"}) is None
    assert validate_input("propose_document", {"title": "T"}) is not None
