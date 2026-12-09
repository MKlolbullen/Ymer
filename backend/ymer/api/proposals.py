"""Human-reviewed workspace proposals; never trust a client-supplied run identity."""

import uuid

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import or_, select
from werkzeug.exceptions import NotFound, UnprocessableEntity

from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import login_required
from ymer.db import db_session
from ymer.models import FactoryRun, Proposal, Role
from ymer.proposals import Draft, Review, create_proposal, require_review_access, review_proposal

proposals_bp = Blueprint(
    "proposals", __name__, url_prefix="/workspaces/<uuid:workspace_id>/proposals"
)


def render(proposal: Proposal) -> dict:
    return {
        "id": str(proposal.id),
        "kind": proposal.kind,
        "status": proposal.status,
        "anchor_page_id": str(proposal.anchor_page_id) if proposal.anchor_page_id else None,
        "payload": proposal.payload,
        "reviewed_payload": proposal.reviewed_payload,
        "expected_title": proposal.expected_title,
        "actor_id": str(proposal.actor_id) if proposal.actor_id else None,
        "source_run_id": str(proposal.source_run_id) if proposal.source_run_id else None,
        "reviewer_id": str(proposal.reviewer_id) if proposal.reviewer_id else None,
        "review_note": proposal.review_note,
        "reviewed_at": proposal.reviewed_at.isoformat() if proposal.reviewed_at else None,
        "created_at": proposal.created_at.isoformat(),
        "result_page_id": str(proposal.result_page_id) if proposal.result_page_id else None,
    }


def response(**data):
    result = jsonify(**data)
    result.headers["Cache-Control"] = "no-store"
    return result


@proposals_bp.get("")
@login_required
def list_proposals(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    status = request.args.get("status", "pending")
    if status not in {"pending", "accepted", "rejected"}:
        raise UnprocessableEntity("Unknown proposal status.")
    visible = scope.visible_pages()
    editable = [page.id for page, role in visible if role.at_least(Role.EDITOR)]
    readable = [page.id for page, _ in visible]
    anchors = Proposal.anchor_page_id.in_(editable)
    if scope.role is not None and scope.role.at_least(Role.EDITOR):
        anchors = or_(anchors, Proposal.anchor_page_id.is_(None))
    stmt = (
        select(Proposal)
        .outerjoin(FactoryRun, FactoryRun.id == Proposal.source_run_id)
        .where(
            Proposal.workspace_id == workspace_id,
            Proposal.status == status,
            anchors,
            or_(Proposal.source_run_id.is_(None), FactoryRun.factory_id.in_(editable)),
            or_(Proposal.result_page_id.is_(None), Proposal.result_page_id.in_(readable)),
        )
        .order_by(Proposal.created_at.desc(), Proposal.id)
        .limit(100)
    )
    if raw_id := request.args.get("proposal_id"):
        try:
            proposal_id = uuid.UUID(raw_id)
        except ValueError as exc:
            raise UnprocessableEntity("Invalid proposal ID.") from exc
        # Apply the same visibility predicate, then select the requested record.
        stmt = stmt.where(Proposal.id == proposal_id)
    return response(proposals=[render(item) for item in db_session.scalars(stmt)])


@proposals_bp.post("")
@login_required
def submit(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    proposal = create_proposal(scope, parse_body(Draft))
    db_session.commit()
    return response(proposal=render(proposal)), 201


@proposals_bp.post("/<uuid:proposal_id>/<decision>")
@login_required
def decide(workspace_id: uuid.UUID, proposal_id: uuid.UUID, decision: str):
    if decision not in {"accept", "reject"}:
        raise NotFound()
    scope = scope_for(workspace_id)
    proposal = db_session.scalar(
        select(Proposal)
        .where(Proposal.id == proposal_id, Proposal.workspace_id == workspace_id)
        .with_for_update()
    )
    if proposal is None:
        raise NotFound("Proposal not found.")
    require_review_access(scope, proposal)
    review_proposal(
        scope,
        proposal,
        parse_body(Review),
        accept=decision == "accept",
        version_interval=settings_for(current_app).version_interval,
    )
    db_session.commit()
    return response(proposal=render(proposal))
