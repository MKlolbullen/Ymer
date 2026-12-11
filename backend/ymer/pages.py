"""The page tree: where a page sits among its siblings.

Siblings are shown by ``position``, then by when they were made. Positions only have to
order one parent's children: they start out all 0, and a drag and drop renumbers that
parent's children 0..n (:func:`ymer.api.pages.move_page`).
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.models import Page


def next_position(session: Session, workspace_id: uuid.UUID, parent_id: uuid.UUID | None) -> int:
    """The position that puts a new page after everything now under ``parent_id`` (None:
    the top level).

    Not 0: once the siblings have been renumbered, a new page at 0 is level with the
    first of them and, being newer, shows second instead of last."""
    parent = Page.parent_id.is_(None) if parent_id is None else Page.parent_id == parent_id
    current = session.scalar(
        select(func.max(Page.position)).where(Page.workspace_id == workspace_id, parent)
    )
    return (current or 0) + 1
