"""The monthly Factory budget of a workspace: tokens all its builds may use per month.

Each build already has its own caps (steps and tokens per run). On top of that, a
workspace has a monthly token limit, counted over the build runs of every factory in it
since the first of the month (UTC), with the review roles' tokens on its check runs. The
server sets the default (``YMER_FACTORY_WORKSPACE_MONTHLY_TOKENS``) and a workspace owner
can set its own; 0
means no limit. A build that starts gets at most what is left, so a run stops and says
so when the month's budget runs out. Brief, architecture and planning calls are single
requests and are not counted.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.config import Settings
from ymer.models import FactoryCiRun, FactoryRun, Page, Workspace

MAX_MONTHLY_TOKENS = 1_000_000_000


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def monthly_limit(workspace: Workspace, settings: Settings) -> int:
    """Tokens per month; 0 means no limit."""
    if workspace.factory_monthly_tokens is not None:
        return workspace.factory_monthly_tokens
    return settings.factory_workspace_monthly_tokens


def _builds_used(workspace_id: uuid.UUID):
    return (
        select(func.coalesce(func.sum(FactoryRun.tokens), 0))
        .join(Page, Page.id == FactoryRun.factory_id)
        .where(Page.workspace_id == workspace_id, FactoryRun.created_at >= month_start())
        .scalar_subquery()
    )


def _reviews_used(workspace_id: uuid.UUID):
    return (
        select(func.coalesce(func.sum(FactoryCiRun.tokens), 0))
        .join(Page, Page.id == FactoryCiRun.factory_id)
        .where(Page.workspace_id == workspace_id, FactoryCiRun.created_at >= month_start())
        .scalar_subquery()
    )


def used_this_month(session: Session, workspace_id: uuid.UUID) -> int:
    """Build tokens, plus the review roles' tokens on check runs (ymer.factory.review)."""
    row = session.execute(select(_builds_used(workspace_id), _reviews_used(workspace_id))).one()
    return int(row[0] or 0) + int(row[1] or 0)


def used_and_held(session: Session, settings: Settings, workspace_id: uuid.UUID) -> tuple[int, int]:
    """Used tokens and open reservations, read in one statement: a call settling in
    between can never be counted as both used and reserved."""
    from ymer.factory.usage import held_query

    row = session.execute(
        select(
            _builds_used(workspace_id),
            _reviews_used(workspace_id),
            held_query(settings, workspace_id=workspace_id).scalar_subquery(),
        )
    ).one()
    return int(row[0] or 0) + int(row[1] or 0), int(row[2] or 0)


def remaining(session: Session, workspace: Workspace, settings: Settings) -> int | None:
    """Tokens left this month, after what running calls have reserved (ymer.factory.usage),
    or None when there is no limit."""
    limit = monthly_limit(workspace, settings)
    if limit <= 0:
        return None
    used, held = used_and_held(session, settings, workspace.id)
    return max(0, limit - used - held)


def budget_json(
    session: Session, workspace: Workspace, settings: Settings, *, can_edit: bool
) -> dict:
    from ymer.factory.usage import workspace_usage

    limit = monthly_limit(workspace, settings)
    used, held = used_and_held(session, settings, workspace.id)
    return {
        "limit": limit,
        "used": used,
        # Held by model calls that are out now; settled into "used" when they answer.
        "reserved": held,
        "remaining": max(0, limit - used - held) if limit > 0 else None,
        # Per model: calls, tokens, cost with its price sources (unknown prices flagged).
        "usage": workspace_usage(session, workspace.id, settings),
        "period_start": month_start().isoformat(),
        "custom": workspace.factory_monthly_tokens is not None,
        "default_limit": settings.factory_workspace_monthly_tokens,
        "can_edit": can_edit,
    }
