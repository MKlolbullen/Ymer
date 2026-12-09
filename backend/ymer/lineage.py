"""Server-derived lineage, with current permission checks on both endpoints."""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from werkzeug.exceptions import NotFound

from ymer.models import FactoryRelease, FactoryRun, LineageEdge, Page, Proposal, Role
from ymer.permissions import WorkspaceScope

NodeType = Literal["page", "run", "release", "proposal"]
Node = tuple[NodeType, uuid.UUID]
MAX_EDGES = 100


def _record(
    session: Session,
    page: Page,
    source: Node,
    target: Node,
    relation: str,
    *,
    run_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    proposal_id: uuid.UUID | None = None,
    created_by_agent: bool = False,
    created_at: datetime | None = None,
) -> None:
    values = {
        "workspace_id": page.workspace_id,
        "anchor_page_id": page.id,
        "source_type": source[0],
        "source_id": source[1],
        "target_type": target[0],
        "target_id": target[1],
        "relation": relation,
        "run_id": run_id,
        "release_id": release_id,
        "proposal_id": proposal_id,
        "created_by_agent": created_by_agent,
    }
    if created_at is not None:
        values["created_at"] = created_at
    session.execute(
        insert(LineageEdge).values(**values).on_conflict_do_nothing(constraint="uq_lineage_edge")
    )


def record_proposal(session: Session, proposal: Proposal) -> None:
    if proposal.status != "accepted" or proposal.result_page_id is None:
        return
    page = session.get(Page, proposal.result_page_id)
    if page is None or page.workspace_id != proposal.workspace_id:
        raise ValueError("Invalid proposal result for lineage.")
    _record(
        session,
        page,
        ("page", page.id),
        ("proposal", proposal.id),
        "updated_by" if proposal.kind == "rename_page" else "generated_by",
        proposal_id=proposal.id,
        created_by_agent=proposal.source_run_id is not None,
        created_at=proposal.reviewed_at,
    )
    if proposal.source_run_id is not None and proposal.kind == "create_page":
        run = session.get(FactoryRun, proposal.source_run_id)
        factory = session.get(Page, run.factory_id) if run is not None else None
        if factory is None or factory.workspace_id != page.workspace_id:
            raise ValueError("Invalid proposal run for lineage.")
        _record(
            session,
            page,
            ("page", page.id),
            ("run", run.id),
            "generated_by",
            run_id=run.id,
            proposal_id=proposal.id,
            created_by_agent=True,
            created_at=proposal.reviewed_at,
        )


def record_passed_run(session: Session, run: FactoryRun) -> None:
    if run.status != "passed":
        return
    page = session.get(Page, run.factory_id)
    if page is None:
        raise ValueError("Factory page no longer exists.")
    _record(
        session,
        page,
        ("page", page.id),
        ("run", run.id),
        "updated_by",
        run_id=run.id,
        created_by_agent=True,
        created_at=run.finished_at,
    )


def record_release(session: Session, release: FactoryRelease) -> None:
    page = session.get(Page, release.factory_id)
    if page is None:
        raise ValueError("Factory page no longer exists.")
    _record(
        session,
        page,
        ("release", release.id),
        ("page", page.id),
        "derived_from",
        release_id=release.id,
        created_at=release.created_at,
    )
    if release.run_id is not None:
        run = session.get(FactoryRun, release.run_id)
        if run is None or run.factory_id != release.factory_id:
            raise ValueError("Invalid release run for lineage.")
        _record(
            session,
            page,
            ("release", release.id),
            ("run", run.id),
            "generated_by",
            run_id=run.id,
            release_id=release.id,
            created_by_agent=True,
            created_at=release.created_at,
        )


def node_json(scope: WorkspaceScope, kind: str, node_id: uuid.UUID) -> dict:
    session = scope.session
    node = {"type": kind, "id": str(node_id)}
    if kind == "page":
        page = scope.get_page(node_id)
        return {**node, "page_id": str(page.id), "label": page.title or "Untitled"}
    if kind == "run":
        run = session.get(FactoryRun, node_id)
        if run is not None:
            page = scope.get_page(run.factory_id)
            return {
                **node,
                "page_id": str(page.id),
                "label": f"Build {str(run.id)[:8]} ({run.status})",
            }
    if kind == "release":
        release = session.get(FactoryRelease, node_id)
        if release is not None:
            page = scope.get_page(release.factory_id)
            return {**node, "page_id": str(page.id), "label": f"Release {release.number}"}
    if kind == "proposal":
        from ymer.proposals import require_review_access

        proposal = session.get(Proposal, node_id)
        if (
            proposal is not None
            and proposal.workspace_id == scope.workspace.id
            and proposal.status == "accepted"
            and proposal.result_page_id is not None
        ):
            require_review_access(scope, proposal)
            return {
                **node,
                "page_id": str(proposal.result_page_id) if proposal.result_page_id else None,
                "label": f"Accepted proposal {str(proposal.id)[:8]}",
            }
    raise NotFound("Lineage node not found.")


def edges_for(scope: WorkspaceScope, kind: str, node_id: uuid.UUID) -> dict:
    requested = node_json(scope, kind, node_id)
    # Filter both endpoints in SQL before applying the limit. A private endpoint
    # cannot consume the visible result budget or reveal its existence.
    visible = scope.visible_pages()
    readable = [page.id for page, _ in visible]
    editable = [page.id for page, role in visible if role.at_least(Role.EDITOR)]
    runs = select(FactoryRun.id).where(FactoryRun.factory_id.in_(readable))
    releases = select(FactoryRelease.id).where(FactoryRelease.factory_id.in_(readable))
    anchors = Proposal.anchor_page_id.in_(editable)
    if scope.role is not None and scope.role.at_least(Role.EDITOR):
        anchors = or_(anchors, Proposal.anchor_page_id.is_(None))
    proposals = (
        select(Proposal.id)
        .outerjoin(FactoryRun, FactoryRun.id == Proposal.source_run_id)
        .where(
            Proposal.workspace_id == scope.workspace.id,
            Proposal.status == "accepted",
            anchors,
            or_(Proposal.source_run_id.is_(None), FactoryRun.factory_id.in_(editable)),
            Proposal.result_page_id.in_(readable),
        )
    )

    def allowed(node_type, identifier):
        return or_(
            and_(node_type == "page", identifier.in_(readable)),
            and_(node_type == "run", identifier.in_(runs)),
            and_(node_type == "release", identifier.in_(releases)),
            and_(node_type == "proposal", identifier.in_(proposals)),
        )

    rows = list(
        scope.session.scalars(
            select(LineageEdge)
            .where(
                LineageEdge.workspace_id == scope.workspace.id,
                LineageEdge.anchor_page_id.in_(readable),
                or_(
                    and_(LineageEdge.source_type == kind, LineageEdge.source_id == node_id),
                    and_(LineageEdge.target_type == kind, LineageEdge.target_id == node_id),
                ),
                allowed(LineageEdge.source_type, LineageEdge.source_id),
                allowed(LineageEdge.target_type, LineageEdge.target_id),
            )
            .order_by(LineageEdge.created_at.desc(), LineageEdge.id)
            .limit(MAX_EDGES + 1)
        )
    )
    cache = {(kind, node_id): requested}

    def resolve(kind, identifier):
        key = (kind, identifier)
        if key not in cache:
            cache[key] = node_json(scope, kind, identifier)
        return cache[key]

    return {
        "node": requested,
        "edges": [
            {
                "id": str(edge.id),
                "from": resolve(edge.source_type, edge.source_id),
                "to": resolve(edge.target_type, edge.target_id),
                "relation": edge.relation,
                "created_by_agent": edge.created_by_agent,
                "created_at": edge.created_at.isoformat(),
            }
            for edge in rows[:MAX_EDGES]
        ],
        "truncated": len(rows) > MAX_EDGES,
    }
