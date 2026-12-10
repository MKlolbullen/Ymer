"""Live previews: a release of a server app, running in its own container for a while.

Static web apps are previewed straight from the release's files
(``ymer.api.factory_deliver``). Apps that need a server (Flask + React, FastAPI) are
previewed here instead:

1. Someone with access (a team member, or the customer in the portal) asks for a preview
   of release N. A ``factory_previews`` row is queued.
2. A worker (or a thread, in development) takes it: it builds the image the app ships
   with, or reuses the one the container check built from the same files, starts it with
   the app host's limits, and waits for it to answer. Then the row is ``running`` and
   holds the upstream address.
3. The app is served at the factory's own preview address,
   ``YMER_FACTORY_PREVIEW_URL`` with ``*`` replaced by the factory's preview name
   (``preview_slug``), through Ymer's preview proxy (``ymer.api.live_preview``), which
   lets in only people who opened it from Ymer or the portal.
4. It stops after ``YMER_FACTORY_PREVIEW_IDLE_MINUTES`` without a visit, after
   ``YMER_FACTORY_PREVIEW_MAX_MINUTES`` in all, when someone stops it, or when a newer
   preview of the factory is ready. At most ``YMER_FACTORY_PREVIEW_MAX`` run at once;
   starting one more stops the one visited least recently.

Each factory has one address, so a customer's link and the team's link show the same
running app, and the address (and its TLS certificate) stays the same across releases.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ymer.config import Settings
from ymer.factory.apps import AppHost, AppHostError, limits_for, resolve_kind, wait_http
from ymer.factory.artifacts import release_files
from ymer.factory.container import ensure_image
from ymer.factory.packs import Pack, PackError, pack_for
from ymer.factory.sandbox import clip
from ymer.models import (
    ACTIVE_PREVIEW_STATUSES,
    FactoryPreview,
    FactoryRelease,
    PreviewStatus,
)

log = logging.getLogger(__name__)

LOG_LIMIT = 12_000
# How often a visit moves last_seen_at (fewer writes; the idle timeout is in minutes).
TOUCH_SECONDS = 60
# A preview that has been building or starting this much longer than the image timeout
# lost its worker.
STALE_MARGIN = timedelta(minutes=10)
STARTING = (
    PreviewStatus.QUEUED.value,
    PreviewStatus.BUILDING.value,
    PreviewStatus.STARTING.value,
)


def now() -> datetime:
    return datetime.now(UTC)


# --- addresses ---------------------------------------------------------------------------


def preview_slug(factory_id: uuid.UUID, secret: str) -> str:
    """The factory's preview name: 20 lowercase letters and digits, the same every time,
    and not guessable from the factory's id without the server's secret."""
    mac = hmac.new(secret.encode(), b"ymer-preview:" + factory_id.bytes, hashlib.sha256)
    return base64.b32encode(mac.digest()).decode().lower().rstrip("=")[:20]


def _pattern(settings: Settings) -> tuple[str, str] | None:
    """(scheme, host suffix with any port) from YMER_FACTORY_PREVIEW_URL, e.g.
    ("https", ".apps.example.com")."""
    raw = (settings.factory_preview_url or "").strip()
    if not raw and settings.preview_domain:
        raw = f"https://*.{settings.preview_domain.strip().strip('.')}"
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc.startswith("*."):
        return None
    return parts.scheme, parts.netloc[1:].lower()


def live_enabled(settings: Settings) -> bool:
    return _pattern(settings) is not None and resolve_kind(settings) != "off"


def preview_origin(settings: Settings, factory_id: uuid.UUID) -> str | None:
    pattern = _pattern(settings)
    if pattern is None:
        return None
    scheme, suffix = pattern
    return f"{scheme}://{preview_slug(factory_id, settings.secret_key)}{suffix}"


def slug_from_host(settings: Settings, host: str) -> str | None:
    """The preview name in a request's Host header, or None when it is not a preview."""
    pattern = _pattern(settings)
    if pattern is None or not host:
        return None
    host = host.strip().lower()
    _scheme, suffix = pattern
    if not host.endswith(suffix) and ":" not in suffix:
        # The proxy in front may keep or drop a default port.
        host = host.rsplit(":", 1)[0] if host.rsplit(":", 1)[-1].isdigit() else host
    if not host.endswith(suffix):
        return None
    label = host[: -len(suffix)]
    if len(label) != 20 or not label.isalnum():
        return None
    return label


def preview_kind(release: FactoryRelease, settings: Settings) -> str | None:
    """How a release can be previewed: "static" (its files in a frame), "live" (its
    container, at the factory's preview address), or None."""
    try:
        pack = pack_for(release.stack_pack, release.stack)
    except PackError:
        return None
    if pack.preview == "static":
        return "static" if "index.html" in release_files(release) else None
    if pack.preview == "container" and pack.container and live_enabled(settings):
        return "live"
    return None


# --- asking for one ------------------------------------------------------------------------


def latest_preview(session: Session, factory_id: uuid.UUID) -> FactoryPreview | None:
    """The preview to show for a factory: the one starting, else the one running, else
    the newest that ended."""
    rows = session.scalars(
        select(FactoryPreview)
        .where(FactoryPreview.factory_id == factory_id)
        .order_by(FactoryPreview.created_at.desc())
        .limit(10)
    ).all()
    for wanted in (STARTING, (PreviewStatus.RUNNING.value,)):
        for row in rows:
            if row.status in wanted:
                return row
    return rows[0] if rows else None


def serving(session: Session, slug: str) -> FactoryPreview | None:
    """The running preview behind a preview address."""
    return session.scalars(
        select(FactoryPreview)
        .where(FactoryPreview.slug == slug, FactoryPreview.status == PreviewStatus.RUNNING.value)
        .order_by(FactoryPreview.ready_at.desc())
        .limit(1)
    ).first()


def request_preview(
    session: Session,
    release: FactoryRelease,
    settings: Settings,
    *,
    user_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
) -> tuple[FactoryPreview, bool]:
    """Ask for a live preview of ``release``. Returns (preview, queued): an existing one
    for the same release is reused; one starting for another release is replaced."""
    active = session.scalars(
        select(FactoryPreview)
        .where(
            FactoryPreview.factory_id == release.factory_id,
            FactoryPreview.status.in_(ACTIVE_PREVIEW_STATUSES),
        )
        .order_by(FactoryPreview.created_at.desc())
        .with_for_update()
    ).all()
    for row in active:
        if row.release_id == release.id:
            if row.status == PreviewStatus.RUNNING.value:
                row.last_seen_at = now()
            return row, False
    for row in active:
        if row.status in STARTING:
            # A worker that already took it notices the change and stops what it started.
            _ended(row, "replaced")
    preview = FactoryPreview(
        factory_id=release.factory_id,
        release_id=release.id,
        slug=preview_slug(release.factory_id, settings.secret_key),
        status=PreviewStatus.QUEUED.value,
        started_by_id=user_id,
        customer_id=customer_id,
    )
    session.add(preview)
    session.flush()
    return preview, True


def touch(session: Session, preview: FactoryPreview) -> None:
    """A visit: keep the preview from stopping for being idle (at most one write a minute)."""
    moment = now()
    if preview.last_seen_at is None or moment - preview.last_seen_at > timedelta(
        seconds=TOUCH_SECONDS
    ):
        session.execute(
            update(FactoryPreview)
            .where(FactoryPreview.id == preview.id)
            .values(last_seen_at=moment)
        )
        session.commit()


# --- running one ---------------------------------------------------------------------------


def claim_next(session: Session) -> uuid.UUID | None:
    row = session.scalars(
        select(FactoryPreview)
        .where(FactoryPreview.status == PreviewStatus.QUEUED.value)
        .order_by(FactoryPreview.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        session.rollback()
        return None
    row.status, row.claimed_at = PreviewStatus.BUILDING.value, now()
    session.commit()
    return row.id


def claim(session: Session, preview_id: uuid.UUID) -> bool:
    row = session.scalars(
        select(FactoryPreview)
        .where(
            FactoryPreview.id == preview_id,
            FactoryPreview.status == PreviewStatus.QUEUED.value,
        )
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        session.rollback()
        return False
    row.status, row.claimed_at = PreviewStatus.BUILDING.value, now()
    session.commit()
    return True


def _ended(row: FactoryPreview, reason: str, status: PreviewStatus = PreviewStatus.STOPPED):
    row.status, row.stopped_at, row.stop_reason = status.value, now(), reason


def _append(row: FactoryPreview, text: str) -> None:
    joined = f"{row.log or ''}\n{text.strip()}".strip()
    row.log = joined[-LOG_LIMIT:]


def _still_wanted(session: Session, row: FactoryPreview) -> bool:
    """Saves the row, then reads it again: False when someone stopped or replaced it."""
    session.commit()
    session.refresh(row)
    return row.status in STARTING


def execute(session: Session, preview_id: uuid.UUID, host: AppHost | None, settings: Settings):
    """Build (or reuse) the image, start the app and wait for it to answer."""
    row = session.get(FactoryPreview, preview_id, populate_existing=True)
    if row is None or row.status not in STARTING:
        return
    if row.status == PreviewStatus.QUEUED.value:
        if not claim(session, preview_id):
            return
        session.refresh(row)

    def fail(message: str) -> None:
        row.error = message
        _ended(row, "failed", PreviewStatus.FAILED)
        session.commit()

    if host is None:
        return fail("Live previews are off on this server (YMER_FACTORY_APPS).")
    release = session.get(FactoryRelease, row.release_id)
    try:
        pack: Pack = pack_for(release.stack_pack, release.stack)
    except PackError as exc:
        return fail(str(exc))
    if pack.preview != "container" or not pack.container:
        return fail(f"The {pack.name} stack has no live preview.")
    spec = pack.container
    row.host = host.name
    session.commit()
    try:
        built = ensure_image(host, row.factory_id, release_files(release), pack, settings)
        row.image = built.image
        row.simulated = built.simulated
        _append(row, built.output)
        if not built.ok:
            return fail("The app's image did not build. Its log is below.")
        if not _still_wanted(session, row):
            return
        row.status = PreviewStatus.STARTING.value
        session.commit()
        started = host.start(
            built.image,
            name=f"ymer-preview-{row.id.hex[:12]}",
            port=spec["port"],
            limits=limits_for(settings),
        )
        row.handle, row.upstream = started.handle, started.upstream
        row.simulated = row.simulated or started.simulated
        session.commit()
        if started.upstream is not None:
            ok, message = wait_http(
                started.upstream.rstrip("/") + spec["path"],
                seconds=spec["ready_seconds"],
                alive=lambda: host.alive(started.handle),
            )
            _append(row, message)
            if not ok:
                _append(row, host.logs(started.handle))
                _stop_quietly(host, started.handle)
                return fail("The app started but did not answer. Its output is below.")
        if not _still_wanted(session, row):
            _stop_quietly(host, started.handle)
            return
        moment = now()
        row.status, row.ready_at, row.last_seen_at = PreviewStatus.RUNNING.value, moment, moment
        row.expires_at = moment + timedelta(minutes=settings.factory_preview_max_minutes)
        session.commit()
    except AppHostError as exc:
        if row.handle:
            _stop_quietly(host, row.handle)
        return fail(str(exc))
    # The new one answers: stop the one it replaces, then keep the server's limit.
    for old in session.scalars(
        select(FactoryPreview).where(
            FactoryPreview.factory_id == row.factory_id,
            FactoryPreview.status == PreviewStatus.RUNNING.value,
            FactoryPreview.id != row.id,
        )
    ).all():
        stop(session, old, host, "replaced")
    enforce_limit(session, host, settings, keep=row.id)


def _stop_quietly(host: AppHost, handle: str) -> None:
    try:
        host.stop(handle)
    except AppHostError:
        log.warning("Could not stop preview container %s", handle, exc_info=True)


def stop(session: Session, row: FactoryPreview, host: AppHost | None, reason: str) -> None:
    if row.handle and host is not None:
        _stop_quietly(host, row.handle)
    if row.status in ACTIVE_PREVIEW_STATUSES:
        _ended(row, reason)
    session.commit()


def enforce_limit(
    session: Session, host: AppHost | None, settings: Settings, keep: uuid.UUID | None = None
) -> None:
    running = session.scalars(
        select(FactoryPreview)
        .where(FactoryPreview.status == PreviewStatus.RUNNING.value)
        .order_by(FactoryPreview.last_seen_at.asc().nullsfirst())
    ).all()
    extra = len(running) - settings.factory_preview_max
    for row in running:
        if extra <= 0:
            break
        if row.id == keep:
            continue
        stop(session, row, host, "server limit")
        extra -= 1


def reap(session: Session, host: AppHost | None, settings: Settings, *, strays: bool = False):
    """Stop idle and expired previews, fail ones whose worker vanished, and (``strays``)
    remove preview containers Ymer no longer knows about. Returns how many it stopped."""
    moment = now()
    idle = moment - timedelta(minutes=settings.factory_preview_idle_minutes)
    stopped = 0
    for row in session.scalars(
        select(FactoryPreview).where(FactoryPreview.status == PreviewStatus.RUNNING.value)
    ).all():
        if row.expires_at is not None and row.expires_at < moment:
            stop(session, row, host, "time limit")
        elif (row.last_seen_at or row.ready_at or moment) < idle:
            stop(session, row, host, "idle")
        elif host is not None and row.handle and not row.simulated and not host.alive(row.handle):
            row.error = "The app stopped by itself."
            stop(session, row, host, "exited")
        else:
            continue
        stopped += 1
    stale = moment - timedelta(seconds=settings.factory_image_timeout) - STALE_MARGIN
    for row in session.scalars(
        select(FactoryPreview).where(
            FactoryPreview.status.in_((PreviewStatus.BUILDING.value, PreviewStatus.STARTING.value)),
            FactoryPreview.claimed_at < stale,
        )
    ).all():
        row.error = "The worker starting this preview stopped responding. Start it again."
        if row.handle and host is not None:
            _stop_quietly(host, row.handle)
        _ended(row, "worker lost", PreviewStatus.FAILED)
        session.commit()
        stopped += 1
    if strays and host is not None:
        known = set(
            session.scalars(
                select(FactoryPreview.handle).where(
                    FactoryPreview.status.in_(ACTIVE_PREVIEW_STATUSES),
                    FactoryPreview.handle.is_not(None),
                )
            )
        )
        try:
            for handle in host.running():
                # Check containers stop by themselves; only previews are Ymer's to clean.
                if handle.startswith("ymer-preview-") and handle not in known:
                    _stop_quietly(host, handle)
                    stopped += 1
            for handle in getattr(host, "expired", lambda: [])():
                _stop_quietly(host, handle)
        except AppHostError:
            log.warning("Could not list preview containers", exc_info=True)
    return stopped


def running_count(session: Session) -> int:
    return session.scalar(
        select(func.count()).where(FactoryPreview.status == PreviewStatus.RUNNING.value)
    )


# --- showing one ---------------------------------------------------------------------------


def preview_json(
    session: Session, row: FactoryPreview, url: str | None, *, with_log: bool = True
) -> dict:
    release = session.get(FactoryRelease, row.release_id)

    def iso(value: datetime | None) -> str | None:
        return value.isoformat() if value else None

    return {
        "id": str(row.id),
        "release_number": release.number if release else None,
        "status": row.status,
        "host": row.host,
        "simulated": row.simulated,
        "error": row.error,
        "log": clip(row.log or "", 4000) if with_log and row.status == "failed" else None,
        # Only while it runs: the address, with a token that lets the viewer in.
        "url": url if row.status == PreviewStatus.RUNNING.value else None,
        "created_at": iso(row.created_at),
        "ready_at": iso(row.ready_at),
        "expires_at": iso(row.expires_at),
        "stopped_at": iso(row.stopped_at),
        "stop_reason": row.stop_reason,
    }
