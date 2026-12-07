"""Persisted provenance, idempotency and permission-filtered graph traversal."""

import uuid

import pytest
from sqlalchemy import delete, select

from tests.factories import grant, make_page, make_user, make_workspace
from ymer.db import db_session
from ymer.factory.releases import create_release
from ymer.lineage import record_passed_run, record_release
from ymer.models import (
    FactoryProject,
    FactoryRun,
    LineageEdge,
    Page,
    PagePermission,
    PageType,
    Role,
    RunStatus,
)
from ymer.proposals import propose_factory_document

pytestmark = pytest.mark.db


def test_lineage_from_agent_proposal_and_release(app, db, client):
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    viewer = make_user(app, "viewer")
    guest = make_user(app, "guest")
    ws = make_workspace(owner, {editor: Role.EDITOR, viewer: Role.VIEWER})
    factory = make_page(ws, "Factory", type=PageType.FACTORY)
    project = FactoryProject(page_id=factory.id)
    db_session.add(project)
    db_session.flush()
    run = FactoryRun(
        factory_id=factory.id, started_by_id=editor.id, status=RunStatus.PASSED.value
    )
    db_session.add(run)
    db_session.flush()
    record_passed_run(db_session, run)
    record_passed_run(db_session, run)
    proposal = propose_factory_document(
        db_session, run, "lineage-call", {"title": "Design", "content_md": "Draft"}
    )
    release = create_release(db_session, project, run_id=run.id, notes=None, user_id=owner.id)
    record_release(db_session, release)
    db_session.commit()
    run_id, release_id, proposal_id = str(run.id), str(release.id), str(proposal.id)
    path = f"/api/workspaces/{ws.id}"
    accepted = client.post(
        f"{path}/proposals/{proposal_id}/accept", headers=owner.headers, json={}
    )
    assert accepted.status_code == 200
    page_id = accepted.json["proposal"]["result_page_id"]

    def get(actor, kind, value):
        response = client.get(f"{path}/lineage?{kind}_id={value}", headers=actor.headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        return response.json["edges"]

    page_edges = get(owner, "page", page_id)
    assert {(e["to"]["type"], e["to"]["id"]) for e in page_edges} == {
        ("proposal", proposal_id),
        ("run", run_id),
    }
    assert len(get(viewer, "page", page_id)) == 1
    run_edges = get(owner, "run", run_id)
    assert {e["from"]["type"] for e in run_edges} == {"page", "release"}
    assert len(run_edges) == 3
    assert len(get(owner, "release", release_id)) == 2
    assert len(db_session.scalars(select(LineageEdge)).all()) == 5

    # A guest can see the generated page without seeing its parent Factory/run.
    generated = db_session.get(Page, uuid.UUID(page_id))
    grant(generated, guest, Role.VIEWER)
    assert get(guest, "page", page_id) == []
    denied = client.get(f"{path}/lineage?run_id={run_id}", headers=guest.headers)
    assert denied.status_code == 404
    other = make_workspace(owner)
    cross = client.get(
        f"/api/workspaces/{other.id}/lineage?page_id={page_id}", headers=owner.headers
    )
    assert cross.status_code == 404
    invalid = client.get(f"{path}/lineage?page_id=invalid", headers=owner.headers)
    assert invalid.status_code == 400
    assert client.post(f"{path}/lineage", headers=owner.headers, json={}).status_code == 405

    # Revoking the only page grant removes the guest's access immediately.
    db_session.execute(
        delete(PagePermission).where(
            PagePermission.page_id == generated.id, PagePermission.user_id == guest.id
        )
    )
    db_session.commit()
    revoked = client.get(f"{path}/lineage?page_id={page_id}", headers=guest.headers)
    assert revoked.status_code == 404
    # Removing a supporting page deletes its recorded edges.
    deleted = client.delete(f"{path}/pages/{page_id}", headers=owner.headers)
    assert deleted.status_code == 204
    assert len(get(owner, "run", run_id)) == 2
