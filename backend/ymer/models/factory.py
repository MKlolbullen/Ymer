"""Tables for the Factory: turning a workspace's notes into a working app, in stages.

A factory is a page of type ``factory``. Everything a person reads or edits along the
way is an ordinary page under it (the brief is a document), so these tables only keep
the bookkeeping:

- ``factory_projects``: one row per factory page: its stage, its current brief and, from
  stage F2, its stack and the architecture, system map and task pages.
- ``factory_sources``: the pages the factory works from. Reads always go through the
  reader's own access, so a source someone cannot open is left out for them.
- ``factory_questions``: gaps the AI found in the sources, and the answers people gave.
- ``factory_runs`` / ``factory_run_events``: build runs and their step-by-step log.
- ``factory_files``: the code the build wrote, one row per file (the current tree).
- ``factory_releases``: builds an editor reviewed and approved, as numbered snapshots of
  the files; what gets downloaded, previewed and pushed.
- ``factory_pushes``: each push of a release to a git repository.
- ``factory_changes``: change requests on a built app, from a review or from a changed
  spec; planning one adds tasks, and a passed build and a release close it.
- ``factory_ci_runs``: the app's checks (lint, tests, build, smoke) run on its files after
  every passed build or on request; a release needs them to pass, and a failure turns
  into a fix task.
- ``factory_previews``: live previews of server apps, short-lived and private.
- ``factory_deploy_targets`` / ``factory_deployments``: where a factory's app is
  deployed to, and each deploy of a release there (``ymer.factory.deploy``).
"""

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import TimestampMixin, uuid_pk


class FactoryStage(enum.StrEnum):
    SOURCES = "sources"  # choosing pages; no brief yet
    BRIEF = "brief"  # a brief exists and is open for questions and edits
    APPROVED = "approved"  # an editor approved the brief
    ARCHITECTURE = "architecture"  # an architecture was designed from the approved brief
    PLANNED = "planned"  # an editor approved the architecture and its tasks
    BUILT = "built"  # a build run finished every task with passing tests
    RELEASED = "released"  # an editor approved a build as a release


class QuestionStatus(enum.StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    DISMISSED = "dismissed"


class FactoryProject(TimestampMixin, Base):
    __tablename__ = "factory_projects"

    page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(
        String(20), nullable=False, default=FactoryStage.SOURCES.value
    )
    brief_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    brief_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Stage F2: the architecture, designed from the approved brief.
    stack: Mapped[str | None] = mapped_column(String(40))
    # The exact stack pack the factory was planned with: {key, version, digest}.
    stack_pack: Mapped[dict | None] = mapped_column(JSONB)
    architecture_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    map_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    tasks_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    architecture_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_approved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Stage F4: where releases were last pushed, offered again next time.
    git_remote: Mapped[str | None] = mapped_column(String(500))
    git_branch: Mapped[str | None] = mapped_column(String(200))
    # Checks (CI): the database page that keeps their history, whether a failure starts a
    # fix build by itself, and how many fix builds in a row have run since checks last passed.
    checks_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    ci_auto_fix: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    ci_fix_streak: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # The AI models this factory uses, by catalog id (ymer.ai.catalog), per role:
    # {"plan": ..., "build": ...}. A role left out uses the person's model or the default.
    ai_models: Mapped[dict | None] = mapped_column(JSONB)
    # Skills and MCP connectors its builds may use: {"skills": [names] (absent: the
    # server's defaults), "connectors": [ids]} (ymer.factory.agent_tools).
    agent_tools: Mapped[dict | None] = mapped_column(JSONB)


class FactorySource(Base):
    __tablename__ = "factory_sources"
    __table_args__ = (
        UniqueConstraint("factory_id", "page_id", name="uq_factory_sources_factory_page"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    added_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Stage F5: the source's text when the factory last took it in (the brief was written,
    # or its changes became change requests), to tell when the spec has changed since.
    seen_text: Mapped[str | None] = mapped_column(Text)
    seen_hash: Mapped[str | None] = mapped_column(String(64))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FactoryQuestion(Base):
    __tablename__ = "factory_questions"
    __table_args__ = (Index("ix_factory_questions_factory_id", "factory_id"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    # Why the AI asks: what is missing or unclear in the sources.
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=QuestionStatus.OPEN.value
    )
    answer: Mapped[str | None] = mapped_column(Text)
    answered_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RunStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    STOPPING = "stopping"  # someone asked it to stop; it stops after the current step
    PASSED = "passed"  # every task done, tests pass
    FAILED = "failed"
    STOPPED = "stopped"


ACTIVE_RUN_STATUSES = (RunStatus.QUEUED.value, RunStatus.RUNNING.value, RunStatus.STOPPING.value)


class FactoryRun(Base):
    __tablename__ = "factory_runs"
    __table_args__ = (
        Index("ix_factory_runs_factory_id", "factory_id"),
        Index("ix_factory_runs_status", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=RunStatus.QUEUED.value)
    started_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # What the run works from, captured with the starter's access when it was queued:
    # stack, brief and architecture text, and the tasks.
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tasks_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tasks_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    # Set in Python so runs started within one transaction still sort in order.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The worker's lease (see ymer/factory/lease.py): who holds it, until when (database
    # time), and a fencing token that goes up whenever the run is claimed or taken away.
    lease_owner: Mapped[str | None] = mapped_column(String(120))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 1 for a run someone started; 2+ for a retry queued after a worker stopped responding.
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    retry_of_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="SET NULL")
    )


class FactoryRunEvent(Base):
    __tablename__ = "factory_run_events"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_factory_run_events_run_seq"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # task, tool, tests, note, error, done
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FactoryFile(Base):
    __tablename__ = "factory_files"
    __table_args__ = (PrimaryKeyConstraint("factory_id", "path"),)

    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_projects.page_id", ondelete="CASCADE")
    )
    path: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FactoryRelease(Base):
    """An approved build: a frozen copy of the files, numbered per factory (v1, v2...)."""

    __tablename__ = "factory_releases"
    __table_args__ = (
        UniqueConstraint("factory_id", "number", name="uq_factory_releases_factory_number"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="SET NULL")
    )
    stack: Mapped[str] = mapped_column(String(40), nullable=False)
    # {key, version, digest} of the stack pack the release was built with (None before 0021).
    stack_pack: Mapped[dict | None] = mapped_column(JSONB)
    notes: Mapped[str | None] = mapped_column(Text)
    # {path: content}: the app as built, without the packaging files added on download.
    files: Mapped[dict] = mapped_column(JSONB, nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    # {added: [...], changed: [...], removed: [...]} against the release before it.
    changes: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )


class FactoryPush(Base):
    """A push of a release to a git repository. Tokens are used once and never stored."""

    __tablename__ = "factory_pushes"
    __table_args__ = (Index("ix_factory_pushes_release_id", "release_id"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    release_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_releases.id", ondelete="CASCADE"), nullable=False
    )
    # The repository URL without credentials.
    remote: Mapped[str] = mapped_column(String(500), nullable=False)
    branch: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # pushed, unchanged, failed
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    pushed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )


class ChangeStatus(enum.StrEnum):
    OPEN = "open"  # requested; not planned yet
    PLANNED = "planned"  # tasks were added to the Tasks database for it
    BUILT = "built"  # a build finished its tasks with passing tests
    RELEASED = "released"  # part of a release
    DISMISSED = "dismissed"


class ChangeOrigin(enum.StrEnum):
    REVIEW = "review"  # a person asked for it
    SPEC = "spec"  # found in edits to the source pages
    CI = "ci"  # the checks failed; the request carries what failed and its log
    CUSTOMER = "customer"  # the customer sent a release back from the portal


class FactoryChange(Base):
    """A change request on a built app. Planning turns it into tasks; the next passed build
    builds only those tasks, and the next release includes it."""

    __tablename__ = "factory_changes"
    __table_args__ = (
        UniqueConstraint("factory_id", "number", name="uq_factory_changes_factory_number"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    origin: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ChangeOrigin.REVIEW.value
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=ChangeStatus.OPEN.value)
    # Titles of the tasks planning added for it.
    tasks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_releases.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    planned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CiStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"  # every step passed
    FAILED = "failed"  # a step failed: the app has a problem
    ERROR = "error"  # the checks could not run (sandbox down, files missing)


class CiTrigger(enum.StrEnum):
    BUILD = "build"  # after a passed build
    MANUAL = "manual"  # someone pressed Run checks


class FactoryCiRun(Base):
    """One run of an app's checks over a snapshot of its files.

    ``steps`` holds each step's outcome: ``{key, name, command, status, exit_code,
    seconds, output}`` with status ``passed``, ``failed`` or ``skipped`` (after a failure).
    ``files_hash`` identifies the files checked, so a release can tell whether the files it
    would ship are the ones that passed.
    """

    __tablename__ = "factory_ci_runs"
    __table_args__ = (
        UniqueConstraint("factory_id", "number", name="uq_factory_ci_runs_factory_number"),
        Index("ix_factory_ci_runs_status", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=CiStatus.QUEUED.value)
    trigger: Mapped[str] = mapped_column(String(20), nullable=False)
    # The build it checked, when it ran after one.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="SET NULL")
    )
    stack: Mapped[str] = mapped_column(String(40), nullable=False)
    # The stack pack pin the checks run with, fixed when they are queued (None before 0021).
    stack_pack: Mapped[dict | None] = mapped_column(JSONB)
    sandbox: Mapped[str | None] = mapped_column(String(20))
    files_hash: Mapped[str | None] = mapped_column(String(64))
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # True when the demo sandbox only checked the files and nothing really ran.
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    summary: Mapped[str | None] = mapped_column(Text)
    # The fix request a failure opened (or updated).
    change_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_changes.id", ondelete="SET NULL")
    )
    # The build a failure started by itself (auto-fix).
    fix_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="SET NULL")
    )
    started_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The worker's lease (see ymer/factory/lease.py): who holds it, until when (database
    # time), and a fencing token that goes up whenever the run is claimed or taken away.
    lease_owner: Mapped[str | None] = mapped_column(String(120))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 1 for a run someone started; 2+ for a retry queued after a worker stopped responding.
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    retry_of_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_ci_runs.id", ondelete="SET NULL")
    )


class PreviewStatus(enum.StrEnum):
    QUEUED = "queued"  # asked for; a worker will build and start it
    BUILDING = "building"  # building (or finding) the app's image
    STARTING = "starting"  # the container is up; waiting for the app to answer
    RUNNING = "running"  # answering at the factory's preview address
    FAILED = "failed"
    STOPPED = "stopped"  # stopped by a person, for being idle, or replaced


ACTIVE_PREVIEW_STATUSES = (
    PreviewStatus.QUEUED.value,
    PreviewStatus.BUILDING.value,
    PreviewStatus.STARTING.value,
    PreviewStatus.RUNNING.value,
)


class FactoryPreview(Base):
    """A live preview: one release of a server app, running in its own container and
    served at the factory's preview address (``ymer.factory.previews``).

    A factory has at most one preview being started and one running; a new one replaces
    the running one once it answers. Rows are kept after they stop, as a short history.
    """

    __tablename__ = "factory_previews"
    __table_args__ = (
        Index("ix_factory_previews_factory_id", "factory_id"),
        Index("ix_factory_previews_status", "status"),
        Index("ix_factory_previews_slug", "slug"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_releases.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PreviewStatus.QUEUED.value
    )
    # The factory's preview name: the first label of its preview address. The same for
    # every preview of a factory, so its address (and TLS certificate) stays the same.
    slug: Mapped[str] = mapped_column(String(40), nullable=False)
    # The app host (docker, modal, fake), the image, and what finds the running app again.
    host: Mapped[str | None] = mapped_column(String(20))
    image: Mapped[str | None] = mapped_column(String(200))
    handle: Mapped[str | None] = mapped_column(String(200))
    # Base URL the preview proxy forwards to; None when nothing really runs (fake host).
    upstream: Mapped[str | None] = mapped_column(String(500))
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    error: Mapped[str | None] = mapped_column(Text)
    # The image build and start-up output, cut to its end.
    log: Mapped[str | None] = mapped_column(Text)
    started_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Set when a customer started it from the portal.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customer_projects.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    # When a worker took it, when it first answered, when someone last opened it, when it
    # must stop at the latest, and when it stopped.
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_reason: Mapped[str | None] = mapped_column(String(40))


class DeployKind(enum.StrEnum):
    HOSTED = "hosted"  # Ymer runs it, at <name>.YMER_DEPLOY_DOMAIN
    SSH = "ssh"  # a Linux server with Docker the team owns, reached over SSH


class DeployStatus(enum.StrEnum):
    QUEUED = "queued"  # asked for; a worker will deploy it
    DEPLOYING = "deploying"  # building the image and starting the app
    LIVE = "live"  # the release answering at the factory's address
    FAILED = "failed"  # did not go live; the one before it (if any) stays live
    REPLACED = "replaced"  # a newer deployment went live
    STOPPED = "stopped"  # taken down by a person


ACTIVE_DEPLOY_STATUSES = (
    DeployStatus.QUEUED.value,
    DeployStatus.DEPLOYING.value,
    DeployStatus.LIVE.value,
)


class FactoryDeployTarget(Base):
    """Where a factory's app is deployed to: one per factory, set by an editor.

    ``hosted`` needs only a ``name`` (the first label of its address). ``ssh`` needs the
    server, the user and a private key, which is kept encrypted (``ymer.factory.deploy.
    secrets``) and never sent back; the server's host key is pinned on the first deploy.
    """

    __tablename__ = "factory_deploy_targets"
    __table_args__ = (UniqueConstraint("name", name="uq_factory_deploy_targets_name"),)

    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # Hosted: the address's first label, unique on this server.
    name: Mapped[str | None] = mapped_column(String(63))
    ssh_host: Mapped[str | None] = mapped_column(String(255))
    ssh_port: Mapped[int] = mapped_column(Integer, nullable=False, default=22, server_default="22")
    ssh_user: Mapped[str | None] = mapped_column(String(64))
    # "ssh-ed25519 AAAA...", pinned on the first successful connection.
    ssh_host_key: Mapped[str | None] = mapped_column(Text)
    ssh_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    # SSH: the port the app is published on, on the server, and the address people use
    # (e.g. https://app.example.com behind the server's own proxy). Without an address the
    # app is at http://<host>:<public_port>.
    public_port: Mapped[int] = mapped_column(
        Integer, nullable=False, default=8080, server_default="8080"
    )
    public_url: Mapped[str | None] = mapped_column(String(500))
    # Deploy a release by itself when the customer accepts it in the portal.
    auto_on_accept: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class FactoryDeployment(Base):
    """One deploy of a release to the factory's target (``ymer.factory.deploy``).

    A factory has at most one deployment queued or deploying, and one live; a new one
    replaces the live one only once it answers, so a failed deploy leaves the app as it
    was. Rows are kept as the deploy history.
    """

    __tablename__ = "factory_deployments"
    __table_args__ = (
        Index("ix_factory_deployments_factory_id", "factory_id"),
        Index("ix_factory_deployments_status", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_releases.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=DeployStatus.QUEUED.value
    )
    # Where people open it.
    url: Mapped[str | None] = mapped_column(String(500))
    # Hosted: the hosted name it serves, the app host, the image, what finds the running
    # app again, and the base URL the proxy forwards to (None for a static app, whose
    # files are served from the release, and for the fake host).
    name: Mapped[str | None] = mapped_column(String(63))
    host: Mapped[str | None] = mapped_column(String(20))
    image: Mapped[str | None] = mapped_column(String(200))
    handle: Mapped[str | None] = mapped_column(String(200))
    upstream: Mapped[str | None] = mapped_column(String(500))
    # The port the app listens on inside its container, kept so its published port can
    # be looked up again without the pack that built it.
    app_port: Mapped[int | None] = mapped_column(Integer)
    static: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    error: Mapped[str | None] = mapped_column(Text)
    log: Mapped[str | None] = mapped_column(Text)
    started_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Set when the customer's acceptance in the portal started it.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customer_projects.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(String(120))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remote_generation: Mapped[str | None] = mapped_column(String(36))
    live_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_reason: Mapped[str | None] = mapped_column(String(40))
