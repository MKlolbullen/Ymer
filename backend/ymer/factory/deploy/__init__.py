"""One-step deploy: put a release of a built app live, at an address that stays.

A factory has one deploy target (``factory_deploy_targets``), set once by an editor.
After that, deploying a release is one action, from the factory's Deliver tab, or by
itself when the customer accepts a release in the portal (``auto_on_accept``).

Targets, behind :class:`Target`:

- ``hosted`` (``ymer.factory.deploy.hosted``): Ymer itself serves the app, at
  ``<name>.YMER_DEPLOY_DOMAIN``. A static web app is served straight from the release's
  files, so it needs nothing else. A server app runs in its own container on Ymer's app
  host (Docker), restarts by itself, and keeps a volume for its data. No extra accounts.
- ``ssh`` (``ymer.factory.deploy.ssh``): a Linux server with Docker that the team or the
  customer owns. Ymer connects over SSH with a key it keeps encrypted, builds the image
  there and runs it with ``--restart unless-stopped``, published on a port of that server.

Deploying runs in the worker (or a thread, in development), like a live preview:

1. ``request_deploy`` queues a ``factory_deployments`` row. One queued or deploying at a
   time per factory; asking again while one runs returns that one.
2. ``execute`` hands it to the target. The target builds the image and starts the new
   release, and it must answer before it counts as live. A release that does not answer
   is taken away again and the one that was live stays live.
3. Once the new one is live, the one before it is ``replaced`` (its container removed).

Which releases can be deployed: a static web app (pack preview ``static``), and a server
app whose pack ships a container with a port (``container.port``). Command-line tools,
mobile and desktop apps are delivered as downloads instead.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import Engine, and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from ymer.config import Settings
from ymer.factory import lease
from ymer.factory.artifacts import release_files
from ymer.factory.packs import Pack, PackError, pack_for
from ymer.factory.sandbox import clip
from ymer.models import (
    DeployKind,
    DeployStatus,
    FactoryDeployment,
    FactoryDeployTarget,
    FactoryRelease,
    Page,
)

log = logging.getLogger(__name__)

LOG_LIMIT = 16_000
CUTOVER_PENDING = "cutover pending"
RECONCILE_REQUIRED = "reconcile required"
ABANDONED = "abandoned"  # closed by the owner without contacting its server (take_down)
RECONCILED = "reconciled"  # an uncertain cutover whose containers a person removed (take_down)
IN_PROGRESS = (DeployStatus.QUEUED.value, DeployStatus.DEPLOYING.value)
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,40}[a-z0-9])$")
# Names a hosted app may not take: they look like the server's own or mislead visitors.
_RESERVED = (
    "www api app admin ymer mail smtp imap ftp ssh login auth account accounts static "
    "assets cdn status help support docs billing portal preview previews dashboard root "
    "localhost secure security webmail ns ns1 ns2"
)
RESERVED = frozenset(_RESERVED.split(" "))
HOST_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
USER_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")


class DeployError(Exception):
    """A deploy did not go live; the message is safe to show to the team."""


def now() -> datetime:
    return datetime.now(UTC)


# --- what can be deployed -------------------------------------------------------------------


def deploy_mode(release: FactoryRelease) -> str | None:
    """How a release is deployed: "static" (its files), "container" (its own image, a
    server), or None when it cannot be (a tool, a mobile or desktop app)."""
    try:
        pack = pack_for(release.stack_pack, release.stack)
    except PackError:
        return None
    return mode_for(pack, release_files(release))


def mode_for(pack: Pack, files: dict[str, str]) -> str | None:
    if pack.preview == "static":
        return "static" if "index.html" in files else None
    if pack.container and pack.container.get("port"):
        return "container"
    return None


# --- hosted addresses ---------------------------------------------------------------------


def _pattern(raw: str | None) -> tuple[str, str] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc.startswith("*."):
        return None
    return parts.scheme, parts.netloc[1:].lower()


def hosted_pattern(settings: Settings) -> tuple[str, str] | None:
    """(scheme, host suffix with any port) of hosted deploys, e.g. ("https", ".example.app");
    None when hosted deploys are off. They are off, too, when the pattern is the same as
    the live previews' one: previews are private and deployed apps public, so they must
    not share a domain."""
    raw = settings.factory_deploy_url
    if not (raw or "").strip() and settings.deploy_domain:
        raw = f"https://*.{settings.deploy_domain.strip().strip('.')}"
    pattern = _pattern(raw)
    if pattern is None:
        return None
    preview_raw = settings.factory_preview_url
    if not (preview_raw or "").strip() and settings.preview_domain:
        preview_raw = f"https://*.{settings.preview_domain.strip().strip('.')}"
    preview = _pattern(preview_raw)
    if preview is not None and preview[1] == pattern[1]:
        log.warning("YMER_DEPLOY_DOMAIN must differ from the preview domain; hosting is off")
        return None
    cookie = (settings.cookie_domain or "").strip().strip(".").lower()
    host = pattern[1].lstrip(".").split(":", 1)[0]
    if cookie and (host == cookie or host.endswith(f".{cookie}")):
        # Ymer's session cookies would reach every deployed app: browsers send a cookie
        # for its domain and all names under it.
        log.warning(
            "YMER_COOKIE_DOMAIN (%s) covers the deploy domain; hosting is off. Use a deploy "
            "domain outside it.",
            cookie,
        )
        return None
    return pattern


def hosted_enabled(settings: Settings) -> bool:
    return hosted_pattern(settings) is not None


def hosted_url(settings: Settings, name: str) -> str | None:
    pattern = hosted_pattern(settings)
    if pattern is None:
        return None
    scheme, suffix = pattern
    return f"{scheme}://{name}{suffix}"


def name_from_host(settings: Settings, host: str) -> str | None:
    """The hosted name in a request's Host header, or None when it is not a hosted app."""
    pattern = hosted_pattern(settings)
    if pattern is None or not host:
        return None
    host = host.strip().lower()
    _scheme, suffix = pattern
    if not host.endswith(suffix) and ":" not in suffix:
        host = host.rsplit(":", 1)[0] if host.rsplit(":", 1)[-1].isdigit() else host
    if not host.endswith(suffix):
        return None
    label = host[: -len(suffix)]
    if not NAME_RE.match(label):
        return None
    for origin in settings.cors_origins:
        # Ymer's own address is never a deployed app, even under the deploy domain.
        if (urlsplit(origin).hostname or "") == host.rsplit(":", 1)[0]:
            return None
    return label


def check_name(name: str) -> str:
    name = (name or "").strip().lower()
    if not NAME_RE.match(name) or "--" in name:
        raise ValueError(
            "Use 3 to 42 lowercase letters, digits and single dashes, starting and ending "
            "with a letter or digit."
        )
    if name in RESERVED:
        raise ValueError(f"“{name}” is kept for the server itself. Pick another name.")
    return name


def suggest_name(title: str | None, factory_id: uuid.UUID) -> str:
    base = "".join(c if c.isalnum() and c.isascii() else "-" for c in (title or "").lower())
    base = "-".join(p for p in base.split("-") if p)[:34].strip("-")
    name = f"{base}-{factory_id.hex[:6]}" if len(base) >= 3 else f"app-{factory_id.hex[:8]}"
    return name if name not in RESERVED else f"app-{factory_id.hex[:8]}"


# --- SSH servers ---------------------------------------------------------------------------


def check_ssh_host(host: str, settings: Settings, *, resolve: bool = True) -> str:
    """A host name or address editors may deploy to. Private, loopback and link-local
    addresses are refused (they would let editors reach machines inside Ymer's network)
    unless ``YMER_FACTORY_DEPLOY_SSH_ALLOW_PRIVATE`` is on."""
    host = (host or "").strip().lower().strip("[]")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        if not HOST_RE.match(host):
            raise ValueError("Give the server's host name or IP address.") from None
        addresses = []
        if resolve and not settings.factory_deploy_ssh_allow_private:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            except OSError as exc:
                raise ValueError(f"{host} could not be found ({exc.strerror or exc}).") from exc
            addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not settings.factory_deploy_ssh_allow_private:
        for address in addresses:
            if (
                address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_multicast
                or address.is_reserved
                or address.is_unspecified
            ):
                raise ValueError(
                    f"{host} is a private or local address. Deploy to a server on the "
                    "internet, or ask the server's admin to allow private addresses."
                )
    return host


def check_ssh_user(user: str) -> str:
    user = (user or "").strip()
    if not USER_RE.match(user):
        raise ValueError("Give the user name Ymer signs in as on the server, like deploy.")
    return user


def check_public_url(url: str | None) -> str | None:
    url = (url or "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        raise ValueError("The address must start with http:// or https://.")
    if parts.path in ("", "/") and not parts.query and not parts.fragment:
        return url.rstrip("/")  # a bare site: no trailing slash
    return url  # a path or query may matter: kept as given


def ssh_host_of(target: FactoryDeployTarget | None) -> str | None:
    """The server an SSH target names. None for no target and for a hosted one, which
    may still carry the host it had before it was changed."""
    if target is None or target.kind != DeployKind.SSH.value:
        return None
    return target.ssh_host


def ssh_url(target: FactoryDeployTarget) -> str:
    if target.public_url:
        return target.public_url
    host = target.ssh_host or ""
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{target.public_port}"


# --- targets -------------------------------------------------------------------------------


@dataclass
class Job:
    """One deploy, as a target sees it."""

    deployment: FactoryDeployment
    target: FactoryDeployTarget
    release: FactoryRelease
    pack: Pack
    mode: str  # "static" or "container"
    app_title: str
    settings: Settings
    # Called while deploying, as soon as each is known (see ``execute``).
    pin_host_key: Callable[[str], None] = lambda key: None
    started: Callable[[str], None] = lambda handle: None
    begin_cutover: Callable[[], None] = lambda: None
    expected_live: FactoryDeployment | None = None
    expected_previous: FactoryDeployment | None = None


@dataclass
class Outcome:
    url: str
    handle: str | None = None
    upstream: str | None = None
    image: str | None = None
    static: bool = False
    simulated: bool = False
    # Target settings learned while deploying (the SSH host key pinned on first use).
    pinned_host_key: str | None = None
    # The port the app listens on in its container (to find it again after a reboot).
    app_port: int | None = None
    remote_generation: str | None = None


class Target(Protocol):
    kind: str

    def deploy(self, job: Job, say: Callable[[str], None]) -> Outcome:
        """Put ``job``'s release live; raise :class:`DeployError` when it does not answer.
        The release that was live before must still be live after a failure."""
        ...

    def retire(self, old: FactoryDeployment, target: FactoryDeployTarget) -> None:
        """Clean up after ``old`` once a newer deployment is live (it no longer serves)."""
        ...

    def take_down(self, row: FactoryDeployment, target: FactoryDeployTarget) -> None:
        """Stop serving ``row`` (a person took the app down). Its data is kept."""
        ...


TargetFactory = Callable[[str], Target]


def default_targets(settings: Settings, apphost_for: Callable[[], object]) -> TargetFactory:
    def build(kind: str) -> Target:
        if kind == DeployKind.HOSTED.value:
            from ymer.factory.deploy.hosted import HostedTarget

            return HostedTarget(apphost_for(), settings)
        if kind == DeployKind.SSH.value:
            from ymer.factory.deploy.ssh import SshTarget

            return SshTarget(settings)
        raise DeployError(f"Unknown deploy target {kind}.")

    return build


# --- asking for one ------------------------------------------------------------------------


def target_for(session: Session, factory_id: uuid.UUID) -> FactoryDeployTarget | None:
    return session.get(FactoryDeployTarget, factory_id)


def live_deployment(session: Session, factory_id: uuid.UUID) -> FactoryDeployment | None:
    return session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == factory_id,
            FactoryDeployment.status == DeployStatus.LIVE.value,
        )
        .order_by(FactoryDeployment.live_at.desc())
        .limit(1)
    ).first()


def in_progress(session: Session, factory_id: uuid.UUID) -> FactoryDeployment | None:
    return session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == factory_id,
            FactoryDeployment.status.in_(IN_PROGRESS),
        )
        .order_by(FactoryDeployment.created_at.desc())
        .limit(1)
    ).first()


def went_live_or_closed(
    session: Session, factory_id: uuid.UUID, number: int, *, since: datetime | None = None
) -> bool:
    """The team has decided about the release with this number already, so nothing that
    deploys by itself may publish it (``ymer.billing`` asks). That is so when:

    - the release, or a newer one, has been live at some time, or a person closed a
      deploy of it (``take_down``): took the app down, stopped the deploy while it
      waited, or cleared away or gave up an uncertain cutover. A deploy that only
      failed is neither;
    - ``since`` is given (when the customer accepted the release) and a person took
      the app down, or stopped a waiting deploy, at or after that moment, whichever
      release that deploy was of. The team then stopped the app knowing of the
      acceptance. The release's own deploy may not be on record either: a deploy by
      hand of another release takes the place of a waiting one (``request_deploy``).
      A stop before ``since`` says nothing about a release accepted after it. Nor does
      clearing away an uncertain cutover of an older release (its status stays failed):
      that has to happen before anything can be deployed, the accepted release too. A
      live app taken down with it is a stop like any other. Both moments are read from
      the app's clock (``now`` here, ``portal.add_event``), so they compare.

    The factory's target is locked first, as ``take_down`` and ``request_deploy`` lock
    it, so the answer holds until the caller's transaction ends: a take-down at the
    same moment is either counted here, or waits and then stops what the caller queued."""
    session.scalars(
        select(FactoryDeployTarget.factory_id)
        .where(FactoryDeployTarget.factory_id == factory_id)
        .with_for_update()
    ).first()
    closed = or_(
        # Live now or before: live, replaced, or taken down.
        FactoryDeployment.live_at.is_not(None),
        # Stopped while it waited, so it was never live.
        FactoryDeployment.status == DeployStatus.STOPPED.value,
        # An uncertain cutover keeps the status failed when a person closes it.
        FactoryDeployment.stop_reason.in_((RECONCILED, ABANDONED)),
    )
    decided = and_(FactoryRelease.number >= number, closed)
    if since is not None:
        # Only a person sets the status to stopped (take_down), and the moment with it.
        stopped_since = and_(
            FactoryDeployment.status == DeployStatus.STOPPED.value,
            FactoryDeployment.stopped_at >= since,
        )
        decided = or_(decided, stopped_since)
    return (
        session.scalar(
            select(FactoryDeployment.id)
            .join(FactoryRelease, FactoryRelease.id == FactoryDeployment.release_id)
            .where(FactoryDeployment.factory_id == factory_id, decided)
            .limit(1)
        )
        is not None
    )


def reconciliation_required(session: Session, factory_id: uuid.UUID) -> bool:
    return bool(
        session.scalar(
            select(FactoryDeployment.id)
            .where(
                FactoryDeployment.factory_id == factory_id,
                FactoryDeployment.kind == DeployKind.SSH.value,
                FactoryDeployment.stop_reason == RECONCILE_REQUIRED,
            )
            .limit(1)
        )
    )


def blocking_delete(session: Session, *, page_ids=None, workspace_id=None) -> int:
    """How many apps of these factories (pages, or a whole workspace) run somewhere Ymer
    must stop them: live or deploying, with a container (here or on an SSH server).
    Deleting the factory would forget how to reach them, so it waits for a take-down."""
    query = (
        select(func.count())
        .select_from(FactoryDeployment)
        .where(
            or_(
                FactoryDeployment.status.in_((*IN_PROGRESS, DeployStatus.LIVE.value)),
                FactoryDeployment.stop_reason == RECONCILE_REQUIRED,
            ),
            or_(
                FactoryDeployment.kind == DeployKind.SSH.value,
                FactoryDeployment.static.is_(False),
            ),
        )
    )
    if page_ids is not None:
        query = query.where(FactoryDeployment.factory_id.in_(list(page_ids)))
    if workspace_id is not None:
        query = query.join(Page, Page.id == FactoryDeployment.factory_id).where(
            Page.workspace_id == workspace_id
        )
    return session.scalar(query) or 0


def history(session: Session, factory_id: uuid.UUID, limit: int = 10) -> list[FactoryDeployment]:
    return list(
        session.scalars(
            select(FactoryDeployment)
            .where(FactoryDeployment.factory_id == factory_id)
            .order_by(FactoryDeployment.created_at.desc())
            .limit(limit)
        ).all()
    )


def target_problem(target: FactoryDeployTarget | None, settings: Settings) -> str | None:
    """Why the factory cannot deploy now, or None."""
    if target is None:
        return "Choose where this app is deployed first."
    if target.kind == DeployKind.HOSTED.value:
        if not hosted_enabled(settings):
            return (
                "Hosting on this server is off. The server's admin turns it on with "
                "YMER_DEPLOY_DOMAIN; or deploy to your own server over SSH."
            )
        if not target.name:
            return "Pick the app's address first."
    elif target.kind == DeployKind.SSH.value:
        if not (target.ssh_host and target.ssh_user and target.ssh_key_encrypted):
            return "Finish the server settings first."
    else:
        return f"Unknown deploy target {target.kind}."
    return None


def _payment_problem(session: Session, release: FactoryRelease) -> str | None:
    """A portal customer's app goes live only once the payments delivery waits for are
    made (``ymer.billing``)."""
    from ymer.billing.service import gate_problem
    from ymer.portal import customer_of

    customer = customer_of(session, release.factory_id)
    return gate_problem(session, customer.id, "delivery") if customer else None


def request_deploy(
    session: Session,
    release: FactoryRelease,
    target: FactoryDeployTarget,
    settings: Settings,
    *,
    user_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    only_if_newer: bool = False,
) -> tuple[FactoryDeployment | None, bool]:
    """Queue a deploy of ``release`` to ``target``. Returns (deployment, queued).

    One deploy runs at a time per factory, and at most one more waits behind it:

    - the same release already queued or deploying is returned as it is (queued False);
    - a deploy of another release while one runs waits behind it, and takes the place of
      a queued one (the newest request wins);
    - ``only_if_newer`` (a customer's acceptance) queues nothing when the release is not
      newer than the one live or on its way, or the target no longer deploys on
      acceptance, and returns (None, False).

    The checks run with the factory's target row locked, so requests at the same moment
    see each other's rows."""
    problem = target_problem(target, settings)
    if problem:
        raise DeployError(problem)
    problem = _payment_problem(session, release)
    if problem:
        raise DeployError(problem)
    if deploy_mode(release) is None:
        raise DeployError(
            "This kind of app is not deployed to a server. Download it, or push it to a "
            "git repository."
        )
    locked = session.scalars(
        select(FactoryDeployTarget)
        .where(FactoryDeployTarget.factory_id == release.factory_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if locked is None:
        raise DeployError("The deploy target no longer exists.")
    if reconciliation_required(session, release.factory_id):
        raise DeployError("Remote state is uncertain. Reconcile the SSH deployment first.")
    if only_if_newer and not locked.auto_on_accept:
        return None, False  # the team turned automatic deploys off meanwhile
    target = locked
    if problem := target_problem(target, settings):
        raise DeployError(problem)
    rows = session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == release.factory_id,
            FactoryDeployment.status.in_(IN_PROGRESS),
        )
        .order_by(FactoryDeployment.created_at)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if only_if_newer:
        live = live_deployment(session, release.factory_id)
        others = [*rows, *([live] if live else [])]
        numbers = [
            r.number
            for r in (session.get(FactoryRelease, d.release_id) for d in others)
            if r is not None
        ]
        if numbers and max(numbers) >= release.number:
            return None, False
    for row in rows:
        if row.release_id == release.id:
            return row, False
    waiting = next((r for r in rows if r.status == DeployStatus.QUEUED.value), None)
    if waiting is not None:
        waiting.release_id = release.id
        waiting.kind = target.kind
        waiting.name = target.name if target.kind == DeployKind.HOSTED.value else None
        waiting.started_by_id, waiting.customer_id = user_id, customer_id
        session.flush()
        return waiting, True
    row = FactoryDeployment(
        factory_id=release.factory_id,
        release_id=release.id,
        kind=target.kind,
        status=DeployStatus.QUEUED.value,
        name=target.name if target.kind == DeployKind.HOSTED.value else None,
        started_by_id=user_id,
        customer_id=customer_id,
    )
    session.add(row)
    session.flush()
    return row, True


# --- running one ---------------------------------------------------------------------------


def _busy(factory_id) -> object:
    """A deploy of the same factory is running (a queued one waits for it)."""
    other = aliased(FactoryDeployment)
    return (
        select(other.id)
        .where(
            other.factory_id == factory_id,
            or_(
                other.status == DeployStatus.DEPLOYING.value,
                other.stop_reason == RECONCILE_REQUIRED,
            ),
        )
        .exists()
    )


@dataclass(frozen=True)
class Claim:
    """A worker's hold on one deployment: its id and the claimed_at it set. Only the
    holder of the claim runs the deploy and may publish its result."""

    deployment_id: uuid.UUID
    claimed_at: datetime
    token: int


def _claim(session: Session, where, seconds: int) -> Claim | None:
    # The target is the per-factory mutex shared with request_deploy/take_down.
    # Lock it before the deployment row, then recheck in a fresh statement.
    row_id = session.scalar(
        select(FactoryDeployment.id)
        .join(FactoryDeployTarget, FactoryDeployTarget.factory_id == FactoryDeployment.factory_id)
        .where(
            FactoryDeployment.status == DeployStatus.QUEUED.value,
            ~_busy(FactoryDeployment.factory_id),
            *where,
        )
        .order_by(FactoryDeployment.created_at, FactoryDeployment.id)
        .limit(1)
        .with_for_update(of=FactoryDeployTarget, skip_locked=True)
    )
    if row_id is None:
        session.rollback()
        return None
    row = session.scalar(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.id == row_id,
            FactoryDeployment.status == DeployStatus.QUEUED.value,
            ~_busy(FactoryDeployment.factory_id),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        session.rollback()
        return None
    moment = session.scalar(select(func.clock_timestamp()))
    row.status, row.claimed_at = DeployStatus.DEPLOYING.value, moment
    lease.take_lease(row, seconds)
    session.commit()
    return Claim(row.id, moment, row.lease_token)


def claim_next(
    session: Session,
    factory_id: uuid.UUID | None = None,
    *,
    seconds: int = lease.DEFAULT_LEASE_SECONDS,
) -> Claim | None:
    """Claim the oldest queued deployment (of one factory, if given) whose factory has
    no deploy running."""
    where = [FactoryDeployment.factory_id == factory_id] if factory_id else []
    return _claim(session, where, seconds)


def claim(
    session: Session, deployment_id: uuid.UUID, *, seconds: int = lease.DEFAULT_LEASE_SECONDS
) -> Claim | None:
    return _claim(session, [FactoryDeployment.id == deployment_id], seconds)


def _append(row: FactoryDeployment, text: str) -> None:
    text = (text or "").strip()
    if text:
        row.log = f"{row.log or ''}\n{text}".strip()[-LOG_LIMIT:]


def _still_ours(session: Session, row: FactoryDeployment, held: Claim) -> bool:
    """Lock the row again and check this worker still holds its claim (``fail_stale``
    may have given up on it)."""
    session.refresh(row, with_for_update=True)
    return (
        row.status == DeployStatus.DEPLOYING.value
        and row.claimed_at == held.claimed_at
        and row.lease_token == held.token
        and row.lease_owner == lease.WORKER_ID
    )


def execute(
    session: Session,
    held: Claim | uuid.UUID,
    targets: TargetFactory,
    settings: Settings,
) -> None:
    """Run one deploy and retire the one it replaces. ``held`` is the claim the caller
    got from ``claim_next``/``claim``; given a bare id, ``execute`` claims it itself, and
    does nothing when it cannot (someone else holds it, or it is no longer queued)."""
    if not isinstance(held, Claim):
        got = claim(session, held, seconds=settings.factory_lease_seconds)
        if got is None:
            return
        held = got
    with lease.executing_here(FactoryDeployment, held.deployment_id) as mine:
        if not mine:
            return
        _execute_claim(session, held, targets, settings)


def _execute_claim(
    session: Session, held: Claim, targets: TargetFactory, settings: Settings
) -> None:
    row = session.get(FactoryDeployment, held.deployment_id, populate_existing=True)
    if row is None or row.status != DeployStatus.DEPLOYING.value:
        return
    if (
        row.claimed_at != held.claimed_at
        or row.lease_token != held.token
        or row.lease_owner != lease.WORKER_ID
    ):
        return
    # In production the heartbeat has its own pooled connection. Transactional
    # test fixtures bind a single connection, so their progress commits renew
    # the lease instead (the heartbeat cannot see their uncommitted fixture).
    bind = session.get_bind()
    beat = None
    if isinstance(bind, Engine):
        beat = lease.Heartbeat(
            bind,
            FactoryDeployment.__table__,
            row.id,
            held.token,
            settings.factory_lease_seconds,
            max(settings.factory_deploy_timeout, settings.factory_image_timeout) + 600,
            strict_expiry=True,
        )
    try:
        if beat is not None:
            beat.start()
        _execute_held(session, row, held, targets, settings, beat)
    finally:
        if beat is not None:
            beat.stop()


def _execute_held(
    session: Session,
    row: FactoryDeployment,
    held: Claim,
    targets: TargetFactory,
    settings: Settings,
    beat: lease.Heartbeat | None,
) -> None:
    cutover = False

    def fail(message: str) -> None:
        if cutover:
            session.flush()  # preserve buffered logs while the cutover lock is held
        if not _still_ours(session, row, held):
            if row.claimed_at == held.claimed_at and row.status == DeployStatus.FAILED.value:
                _append(row, "The worker was given up on; no further cutover is permitted.")
            session.commit()
            return
        uncertain = row.kind == DeployKind.SSH.value and row.stop_reason == CUTOVER_PENDING
        row.error = message
        row.status, row.stopped_at = DeployStatus.FAILED.value, now()
        row.stop_reason = RECONCILE_REQUIRED if uncertain else "failed"
        lease.give_up_lease(row)
        if uncertain:
            _append(row, "Remote state requires explicit reconciliation before another deploy.")
        session.commit()
        if row.handle and row.kind == DeployKind.HOSTED.value:
            # The target removes what it started; if that failed, retry it from here
            # and, failing again, leave it for retry_cleanups.
            _cleanup(session, row, targets)

    target = session.get(FactoryDeployTarget, row.factory_id)
    release = session.get(FactoryRelease, row.release_id)
    if target is None or target.kind != row.kind:
        return fail("The deploy target changed before this deploy started. Deploy again.")
    try:
        pack = pack_for(release.stack_pack, release.stack)
    except PackError as exc:
        return fail(str(exc))
    mode = mode_for(pack, release_files(release))
    if mode is None:
        return fail("This kind of app is not deployed to a server.")
    # The customer's payment may have been refunded since this deploy was queued.
    if problem := _payment_problem(session, release):
        return fail(problem)
    page = session.get(Page, row.factory_id)
    endpoint = (target.ssh_host, target.ssh_port)

    def guard() -> None:
        if not _still_ours(session, row, held):
            raise DeployError("This worker was given up on; no further cutover is permitted.")
        clock = session.scalar(select(func.clock_timestamp()))
        if row.lease_expires_at is None or row.lease_expires_at <= clock:
            raise DeployError("The deployment lease expired; no further cutover is permitted.")
        row.lease_expires_at = lease.lease_until(settings.factory_lease_seconds)
        row.heartbeat_at = func.clock_timestamp()
        if beat is not None:
            beat.progress()

    def say(text: str) -> None:
        # Keep the row lock from cutover through the final result transaction.
        # Before cutover, check the claim before each progress commit.
        if not cutover:
            guard()
        _append(row, text)
        if cutover:
            session.flush()
        else:
            session.commit()

    def begin_cutover() -> None:
        nonlocal cutover
        # The heartbeat would wait on the cutover row lock. Stop it before
        # acquiring that lock; guarded progress now owns the critical section.
        if beat is not None:
            beat.stop()
        guard()
        if problem := _payment_problem(session, release):
            raise DeployError(problem)
        # Persist intent before remote mutations. If the process dies after this
        # commit, recovery must not assume the previous container is still live.
        row.stop_reason = CUTOVER_PENDING
        session.commit()
        guard()
        cutover = True

    def pin_host_key(key: str) -> None:
        # Kept as soon as the connection succeeds, whether or not the deploy does, but
        # only for the server this deploy connected to and while it still holds its claim.
        locked = session.get(
            FactoryDeployTarget, row.factory_id, with_for_update=True, populate_existing=True
        )
        if (
            locked is not None
            and not locked.ssh_host_key
            and (locked.ssh_host, locked.ssh_port) == endpoint
            and _still_ours(session, row, held)
        ):
            locked.ssh_host_key = key
        session.commit()

    def started(handle: str) -> None:
        # Kept before the container starts, so a deploy that dies later still knows
        # what to clean up (and the hosted capacity count sees it).
        guard()
        row.handle = handle
        session.commit()

    expected_live = live_deployment(session, row.factory_id)
    expected_previous = session.scalar(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == row.factory_id,
            FactoryDeployment.kind == DeployKind.SSH.value,
            FactoryDeployment.status == DeployStatus.REPLACED.value,
        )
        .order_by(FactoryDeployment.live_at.desc(), FactoryDeployment.id)
        .limit(1)
    )
    job = Job(
        deployment=row,
        target=target,
        release=release,
        pack=pack,
        mode=mode,
        app_title=(page.title if page else None) or "App",
        settings=settings,
        pin_host_key=pin_host_key,
        started=started,
        begin_cutover=begin_cutover,
        expected_live=expected_live,
        expected_previous=expected_previous,
    )
    try:
        guard()
        session.commit()
        outcome = targets(row.kind).deploy(job, say)
    except DeployError as exc:
        return fail(str(exc))
    except Exception as exc:  # noqa: BLE001 - one broken deploy must not stop the worker
        log.exception("Factory deploy %s crashed", held.deployment_id)
        _append(row, f"{exc.__class__.__name__}: {clip(str(exc), 2000)}")
        return fail("The deploy crashed. Its log is below; the server log has the details.")
    if cutover:
        session.flush()
    if not _still_ours(session, row, held):
        _abandon(session, row, outcome, targets)
        return
    if not cutover:
        try:
            guard()
        except DeployError as exc:
            return fail(str(exc))
        # Hosted deploys have no cutover step: check the payment once more before the
        # new app goes live (fail removes what this deploy started).
        if problem := _payment_problem(session, release):
            return fail(problem)
    row.url, row.handle, row.upstream = outcome.url, outcome.handle, outcome.upstream
    row.image, row.static, row.simulated = outcome.image, outcome.static, outcome.simulated
    row.app_port = outcome.app_port
    row.remote_generation = outcome.remote_generation
    lease.give_up_lease(row)
    moment = now()
    row.status, row.live_at = DeployStatus.LIVE.value, moment
    row.stop_reason = None
    previous = session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == row.factory_id,
            FactoryDeployment.status == DeployStatus.LIVE.value,
            FactoryDeployment.id != row.id,
        )
        .with_for_update()
    ).all()
    for old in previous:
        old.status, old.stopped_at, old.stop_reason = (
            DeployStatus.REPLACED.value,
            moment,
            "replaced" if old.kind == DeployKind.SSH.value else CLEANUP_PENDING,
        )
    _tell_customer_live(session, row)
    session.commit()
    for old in previous:
        # The stopped SSH predecessor is retained until the next fenced
        # cutover or explicit take-down. Deferred cleanup by a shared name
        # could otherwise delete a newer worker's rollback container.
        if old.kind != DeployKind.SSH.value:
            _retire(session, old, target, targets)


CLEANUP_PENDING = "cleaning up"


def _tell_customer_live(session: Session, row: FactoryDeployment) -> None:
    """A customer who follows this factory (``ymer.portal``) hears where their app is
    live. A demo deploy (nothing really runs) is not worth an email."""
    if row.simulated or not row.url:
        return
    from ymer.portal import customer_of
    from ymer.portal_mail import notify_customer_safely

    notify_customer_safely(session, customer_of(session, row.factory_id), "live", url=row.url)


def _retire(
    session: Session,
    old: FactoryDeployment,
    target: FactoryDeployTarget,
    targets: TargetFactory,
) -> bool:
    """Clean up after a replaced deployment. One that fails keeps ``CLEANUP_PENDING`` as
    its reason, and ``retry_cleanups`` tries it again."""
    try:
        targets(old.kind).retire(old, target)
    except Exception:  # noqa: BLE001 - the new one is live; the leftover is tried again
        log.warning("Could not clean up deployment %s", old.id, exc_info=True)
        return False
    old.stop_reason = "replaced"
    session.commit()
    return True


def _cleanup(session: Session, row: FactoryDeployment, targets: TargetFactory) -> bool:
    """Remove what a failed or abandoned hosted deploy started (by its own handle, so
    never another deployment's container). A failure leaves ``CLEANUP_PENDING``."""
    target = session.get(FactoryDeployTarget, row.factory_id)
    try:
        if target is not None:
            targets(row.kind).take_down(row, target)
    except Exception:  # noqa: BLE001
        log.warning("Could not remove what deployment %s started", row.id, exc_info=True)
        row.stop_reason = CLEANUP_PENDING
        session.commit()
        return False
    if row.stop_reason == CLEANUP_PENDING:
        row.stop_reason = "failed"
        session.commit()
    return True


def retry_cleanups(session: Session, targets: TargetFactory) -> int:
    """Clean up replaced, failed and abandoned deployments whose clean-up failed before.
    Returns how many are done now."""
    rows = session.scalars(
        select(FactoryDeployment).where(
            FactoryDeployment.status.in_(
                (
                    DeployStatus.REPLACED.value,
                    DeployStatus.FAILED.value,
                    DeployStatus.STOPPED.value,
                )
            ),
            FactoryDeployment.stop_reason == CLEANUP_PENDING,
        )
    ).all()
    done = 0
    for old in rows:
        target = session.get(FactoryDeployTarget, old.factory_id)
        if old.status == DeployStatus.REPLACED.value and old.kind == DeployKind.SSH.value:
            # Older versions scheduled cleanup by a shared remote name.
            # Leave that predecessor for the next fenced cutover instead.
            old.stop_reason = "replaced"
            session.commit()
            done += 1
        elif old.status == DeployStatus.REPLACED.value and target is not None:
            done += _retire(session, old, target, targets)
        elif target is None:
            old.stop_reason = "failed"
            session.commit()
        else:
            done += _cleanup(session, old, targets)
    return done


def _abandon(
    session: Session,
    row: FactoryDeployment,
    outcome: Outcome,
    targets: TargetFactory,
) -> None:
    """A deploy finished after ``fail_stale`` gave up on it. It does not go live. A
    hosted container (its own name) is removed; over SSH the server already runs the
    new release under the app's one container name, which a later deploy or take-down
    owns, so nothing there is touched."""
    if row.kind == DeployKind.HOSTED.value and outcome.handle:
        row.handle = outcome.handle
        _append(row, "The deploy finished after it was given up on; its container is removed.")
        session.commit()
        _cleanup(session, row, targets)
        return
    _append(
        row,
        "The deploy finished after it was given up on. The server may run this release now; "
        "deploy again to make Ymer's record match.",
    )
    session.commit()


class DeployRunning(DeployError):
    """Take-down asked for while a deploy is running."""


def take_down(
    session: Session,
    factory_id: uuid.UUID,
    targets: TargetFactory,
    reason: str = "stopped",
    *,
    confirm_reconcile: bool = False,
    abandon_remote: bool = False,
) -> list[FactoryDeployment]:
    """Stop the factory's live deployment and cancel a queued one. While a deploy is
    running it is refused (the deploy and the take-down would both act on the same
    container); the deploy finishes within YMER_FACTORY_DEPLOY_TIMEOUT.

    ``abandon_remote`` is the way out when an SSH server no longer exists or can no
    longer be reached, where a take-down (or the reconciliation of an uncertain
    cutover) can never succeed: the deployments are closed without asking the server
    anything. It is refused like any take-down while a worker holds a deploy, so it
    never takes one from under a worker; what ran on the server may still be there."""
    target = session.scalars(
        select(FactoryDeployTarget)
        .where(FactoryDeployTarget.factory_id == factory_id)
        .with_for_update()
    ).first()
    rows = session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.factory_id == factory_id,
            or_(
                FactoryDeployment.status.in_((*IN_PROGRESS, DeployStatus.LIVE.value)),
                FactoryDeployment.stop_reason == RECONCILE_REQUIRED,
            ),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if any(r.status == DeployStatus.DEPLOYING.value for r in rows):
        session.rollback()
        raise DeployRunning(
            "A deploy is running. Take the app down once it has finished (the page shows when)."
        )
    uncertain = next((r for r in rows if r.stop_reason == RECONCILE_REQUIRED), None)
    if abandon_remote:
        if not confirm_reconcile:
            raise DeployError(
                "Giving up a server leaves what runs there untouched. Confirm the old "
                "worker and remote commands have stopped first."
            )
        return _abandon_remote(session, rows, target)
    if uncertain is not None:
        if not confirm_reconcile:
            raise DeployError(
                "Remote state is uncertain. Confirm the old worker and remote commands "
                "have stopped before reconciling."
            )
        if target is None or target.kind != DeployKind.SSH.value:
            raise DeployError("The original SSH target is unavailable; reconcile it manually.")
        # Explicit recovery removes both names, not the data volume. A failed
        # remote cleanup leaves all records unchanged and still blocked.
        targets(uncertain.kind).take_down(uncertain, target)
    moment = now()
    for row in rows:
        if uncertain is None and row.status == DeployStatus.LIVE.value and target is not None:
            try:
                targets(row.kind).take_down(row, target)
            except DeployError as exc:
                raise DeployError(f"Could not take the app down: {exc}") from exc
        if row.stop_reason == RECONCILE_REQUIRED:
            row.stop_reason = RECONCILED
            _append(row, "Operator reconciled the remote containers; data volume retained.")
        else:
            row.status, row.stopped_at, row.stop_reason = DeployStatus.STOPPED.value, moment, reason
    session.commit()
    return list(rows)


def _abandon_remote(
    session: Session, rows: list[FactoryDeployment], target: FactoryDeployTarget | None
) -> list[FactoryDeployment]:
    """Close ``rows`` (locked by ``take_down``, none of them deploying) without remote
    work. Only for SSH: a hosted app runs on Ymer's own app host, which can be asked.
    What the rows are decides that, not the target: SSH rows whose target is gone or
    no longer SSH cannot be reconciled the normal way either, so this is their way out."""
    if any(r.kind != DeployKind.SSH.value for r in rows):
        session.rollback()
        raise DeployError(
            "Only an app on a server reached over SSH can be given up. Take this one down."
        )
    if not rows:
        session.rollback()
        return []
    base = f"ymer-{rows[0].factory_id.hex[:12]}"  # as ssh.names gives them
    host = ssh_host_of(target)
    where = f"the server {host}" if host else "its server"
    note = (
        f"Given up without contacting {where}. If that server still exists, the "
        f"containers {base} and {base}-previous and the data volume {base}-data may "
        "still be on it; remove them there by hand."
    )
    moment = now()
    for row in rows:
        if row.stop_reason != RECONCILE_REQUIRED:  # live or queued; a failed one stays so
            row.status, row.stopped_at = DeployStatus.STOPPED.value, moment
        row.stop_reason = ABANDONED
        _append(row, note)
    session.commit()
    return list(rows)


def fail_stale(session: Session, settings: Settings) -> list[FactoryDeployment]:
    """Deploys whose worker vanished (deploying far longer than any deploy may take).
    Returns them, so the caller can take down what they started. Such a deploy never
    goes live later (``execute`` checks its claim), so removing its container is safe."""
    limit = max(settings.factory_deploy_timeout, settings.factory_image_timeout) + 600
    stale = func.clock_timestamp() - timedelta(seconds=limit)
    rows = session.scalars(
        select(FactoryDeployment)
        .where(
            FactoryDeployment.status == DeployStatus.DEPLOYING.value,
            or_(
                FactoryDeployment.lease_expires_at < func.clock_timestamp(),
                and_(
                    FactoryDeployment.lease_expires_at.is_(None),
                    FactoryDeployment.claimed_at < stale,
                ),
            ),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for row in rows:
        uncertain = row.kind == DeployKind.SSH.value and row.stop_reason == CUTOVER_PENDING
        row.error = (
            "The worker stopped during SSH cutover. Reconcile the remote state first."
            if uncertain
            else "The worker deploying this stopped responding. Deploy again."
        )
        row.status, row.stopped_at = DeployStatus.FAILED.value, now()
        row.stop_reason = RECONCILE_REQUIRED if uncertain else "worker lost"
        lease.give_up_lease(row)
    if rows:
        session.commit()
    return list(rows)


def clean_failed(session: Session, rows: list[FactoryDeployment], targets: TargetFactory) -> None:
    """Remove hosted containers that lost deploys left behind (their handle is saved
    before they start). An SSH deploy's container has the live app's name, so it is
    left for the next deploy to replace."""
    for row in rows:
        if row.kind == DeployKind.HOSTED.value and row.handle:
            _cleanup(session, row, targets)


# --- showing one ---------------------------------------------------------------------------


def deployment_json(session: Session, row: FactoryDeployment, *, with_log: bool = True) -> dict:
    release = session.get(FactoryRelease, row.release_id)

    def iso(value: datetime | None) -> str | None:
        return value.isoformat() if value else None

    return {
        "id": str(row.id),
        "release_number": release.number if release else None,
        "kind": row.kind,
        "status": row.status,
        "url": row.url,
        "static": row.static,
        "simulated": row.simulated,
        "error": row.error,
        "log": clip(row.log or "", 6000) if with_log else None,
        "by_customer": row.customer_id is not None,
        "created_at": iso(row.created_at),
        "live_at": iso(row.live_at),
        "stopped_at": iso(row.stopped_at),
        "stop_reason": row.stop_reason,
        "remote_generation": row.remote_generation,
    }


def target_json(target: FactoryDeployTarget | None, settings: Settings) -> dict | None:
    if target is None:
        return None
    out = {
        "kind": target.kind,
        "auto_on_accept": target.auto_on_accept,
        "problem": target_problem(target, settings),
    }
    if target.kind == DeployKind.HOSTED.value:
        out |= {"name": target.name, "url": hosted_url(settings, target.name or "")}
    else:
        from ymer.factory.deploy.secrets import public_key_for

        out |= {
            "host": target.ssh_host,
            "port": target.ssh_port,
            "user": target.ssh_user,
            "public_port": target.public_port,
            "public_url": target.public_url,
            "url": ssh_url(target) if target.ssh_host else None,
            "host_key": target.ssh_host_key,
            "has_key": target.ssh_key_encrypted is not None,
            "public_key": public_key_for(target, settings),
        }
    return out
