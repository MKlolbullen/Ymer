"""Releases: an editor reviews a passed build and approves it as release N.

A release is a frozen copy of the app's files at that moment, so later builds can keep
changing the working files while what was approved stays downloadable, previewable and
pushable. Each release records what changed against the one before it.
"""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.factory.artifacts import release_files, save_new_release
from ymer.factory.package import changes_between
from ymer.factory.packs import DEFAULT, PackError, pack_for
from ymer.lineage import record_release
from ymer.models import (
    ChangeStatus,
    FactoryChange,
    FactoryFile,
    FactoryProject,
    FactoryPush,
    FactoryRelease,
    FactoryRun,
    User,
)


def current_files(session: Session, factory_id: uuid.UUID) -> dict[str, str]:
    return {
        f.path: f.content
        for f in session.scalars(select(FactoryFile).where(FactoryFile.factory_id == factory_id))
    }


def latest_release(session: Session, factory_id: uuid.UUID) -> FactoryRelease | None:
    return session.scalars(
        select(FactoryRelease)
        .where(FactoryRelease.factory_id == factory_id)
        .order_by(FactoryRelease.number.desc())
        .limit(1)
    ).first()


def recorded_pack(
    session: Session, project: FactoryProject, run_id: uuid.UUID | None = None
) -> tuple[str, dict | None]:
    """(stack key, pack pin) for a new release or check run: the pin of the build it
    follows, else the factory's pin. Only factories never built since 0021 have no pin."""
    run = session.get(FactoryRun, run_id) if run_id else None
    pin = (run.context or {}).get("stack_pack") if run else None
    pin = pin or project.stack_pack
    return (pin["key"] if pin else project.stack or DEFAULT), pin


def can_preview(release: FactoryRelease) -> bool:
    if "index.html" not in release_files(release):
        return False
    try:
        return pack_for(release.stack_pack, release.stack).preview == "static"
    except PackError:
        return False


def preview_fields(release: FactoryRelease) -> dict:
    """``preview`` (can it be previewed at all) and ``preview_kind`` ("static" or "live")."""
    from flask import current_app, has_app_context

    from ymer.config import get_settings
    from ymer.factory.previews import preview_kind

    settings = current_app.extensions["ymer_settings"] if has_app_context() else get_settings()
    from ymer.factory.deploy import deploy_mode

    kind = preview_kind(release, settings)
    return {
        "preview": kind is not None,
        "preview_kind": kind,
        # Can it be deployed to a server (ymer.factory.deploy)?
        "deployable": deploy_mode(release) is not None,
    }


def create_release(
    session: Session,
    project: FactoryProject,
    *,
    run_id: uuid.UUID | None,
    notes: str | None,
    user_id: uuid.UUID,
    store: str = "db",
) -> FactoryRelease:
    """Approve the working files as the next release. ``store`` is where its files go
    (``ymer.factory.artifacts``): in ``object`` mode a failed upload raises ArtifactError
    before the release exists."""
    files = current_files(session, project.page_id)
    previous = latest_release(session, project.page_id)
    number = (previous.number if previous else 0) + 1
    stack, pin = recorded_pack(session, project, run_id)
    release = FactoryRelease(
        id=uuid.uuid4(),
        factory_id=project.page_id,
        number=number,
        run_id=run_id,
        stack=stack,
        stack_pack=pin,
        notes=(notes or "").strip() or None,
        file_count=len(files),
        size=sum(len(c) for c in files.values()),
        changes=changes_between(release_files(previous) if previous else None, files),
        approved_by_id=user_id,
    )
    save_new_release(session, release, files, store)
    session.add(release)
    session.flush()
    record_release(session, release)
    # The change requests built since the last release ship in this one.
    for change in session.scalars(
        select(FactoryChange).where(
            FactoryChange.factory_id == project.page_id,
            FactoryChange.status == ChangeStatus.BUILT.value,
        )
    ):
        change.status, change.release_id = ChangeStatus.RELEASED.value, release.id
    session.flush()
    _tell_customer(session, project, release)
    return release


def _tell_customer(session: Session, project: FactoryProject, release: FactoryRelease) -> None:
    """A customer who follows this factory (``ymer.portal``) hears a release is ready."""
    from ymer.portal import customer_of
    from ymer.portal_mail import notify_customer_safely

    notify_customer_safely(
        session,
        customer_of(session, project.page_id),
        "release",
        number=release.number,
        body=release.notes or "",
    )


def release_requests(session: Session, release: FactoryRelease) -> list[FactoryChange]:
    return list(
        session.scalars(
            select(FactoryChange)
            .where(FactoryChange.release_id == release.id)
            .order_by(FactoryChange.number)
        )
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _person(session: Session, user_id: uuid.UUID | None) -> dict | None:
    user = session.get(User, user_id) if user_id else None
    return {"id": str(user.id), "display_name": user.display_name} if user else None


def push_json(session: Session, push: FactoryPush) -> dict:
    return {
        "id": str(push.id),
        "remote": push.remote,
        "branch": push.branch,
        "status": push.status,
        "commit_sha": push.commit_sha,
        "error": push.error,
        "upgrade": push.upgrade,
        "pushed_by": _person(session, push.pushed_by_id),
        "created_at": _iso(push.created_at),
    }


def release_json(session: Session, release: FactoryRelease) -> dict:
    pushes = session.scalars(
        select(FactoryPush)
        .where(FactoryPush.release_id == release.id)
        .order_by(FactoryPush.created_at.desc())
        .limit(10)
    ).all()
    return {
        "id": str(release.id),
        "number": release.number,
        "run_id": str(release.run_id) if release.run_id else None,
        "stack": release.stack,
        "stack_pack": release.stack_pack,
        "notes": release.notes,
        "file_count": release.file_count,
        "size": release.size,
        "changes": release.changes,
        "approved_by": _person(session, release.approved_by_id),
        "created_at": _iso(release.created_at),
        **preview_fields(release),
        "requests": [
            {"number": c.number, "title": c.title} for c in release_requests(session, release)
        ],
        "pushes": [push_json(session, p) for p in pushes],
    }


def delivery_json(session: Session, project: FactoryProject, git_hosts: list[str]) -> dict:
    latest = latest_release(session, project.page_id)
    count = session.scalar(select(func.count()).where(FactoryRelease.factory_id == project.page_id))
    files = current_files(session, project.page_id)
    pending = changes_between(release_files(latest) if latest else None, files) if files else None
    return {
        "latest_release": release_json(session, latest) if latest else None,
        "release_count": count,
        # What the working files would change if released now (None when there are none).
        "unreleased": pending,
        "git_remote": project.git_remote,
        "git_branch": project.git_branch,
        "git_hosts": git_hosts,
    }
