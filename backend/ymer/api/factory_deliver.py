"""The Factory, stage F4: review a build, release it, and deliver it.

Routes, under ``/api/workspaces/<ws>/factories/<factory page id>``:

- ``GET    /releases``                      the releases, newest first
- ``POST   /releases``                      {notes?}: approve the latest passed build as a release
                                            (its checks must have passed, see ``factory_ci.py``)
- ``GET    /releases/<n>/download``         the release as a zip, with packaging files
- ``POST   /releases/<n>/preview``          a short-lived link to open a web app's release
- ``GET    /releases/<n>/handoff``          the handoff checklist and product manifest
- ``POST   /releases/<n>/push/plan``        {remote, branch, token?, resolutions?}: how the
                                            release would meet the branch, without pushing
- ``POST   /releases/<n>/push``             {remote, branch, token?, resolutions?,
                                            expected_head?}: push it to a git repository,
                                            keeping changes people made there
                                            (``ymer.factory.upgrade``); 409 with the plan
                                            while a conflict is unresolved

and ``GET /api/factory-preview/<token>/<path>``, which serves a previewed release's files
to anyone holding the link while it lasts (an iframe cannot send the login header). The
files are served under a ``sandbox`` content security policy, so the app runs in an
opaque origin and cannot read Ymer's storage or call its API as the viewer.

Reading needs viewer access to the factory; releasing and pushing need editor.
"""

import mimetypes
import uuid
from typing import Literal

from flask import Blueprint, Response, current_app, jsonify, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, Field
from sqlalchemy import select
from werkzeug.exceptions import Conflict, NotFound, ServiceUnavailable, UnprocessableEntity

from ymer import audit, ratelimit
from ymer.api.factory import _active_run, _factory, factory_json, git_hosts
from ymer.api.live_preview import entry_url, team_token
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.factory.artifacts import ArtifactError, release_files
from ymer.factory.ci import release_blocker
from ymer.factory.git import GitError, Tree, check_branch, check_remote, push_files
from ymer.factory.handoff import (
    MANIFEST_PATH,
    ManifestError,
    checklist,
    find_credentials,
    parse_manifest,
    read_delivered,
)
from ymer.factory.package import package_files, slug, zip_bytes
from ymer.factory.packs import PackError, pack_for
from ymer.factory.previews import (
    latest_preview,
    preview_json,
    preview_kind,
    request_preview,
)
from ymer.factory.previews import stop as stop_live
from ymer.factory.releases import (
    create_release,
    current_files,
    latest_release,
    push_json,
    release_json,
    release_requests,
)
from ymer.factory.upgrade import Plan, plan_push
from ymer.factory.workflows import PROVIDERS, providers_for
from ymer.models import (
    ACTIVE_PREVIEW_STATUSES,
    CustomerProject,
    CustomerStatus,
    FactoryPreview,
    FactoryProject,
    FactoryPush,
    FactoryRelease,
    FactoryRun,
    FactoryStage,
    Page,
    PreviewStatus,
    Role,
    RunStatus,
    User,
)
from ymer.permissions import WorkspaceScope

deliver_bp = Blueprint(
    "factory_deliver",
    __name__,
    url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>",
)
preview_bp = Blueprint("factory_preview", __name__, url_prefix="/factory-preview")

PREVIEW_SALT = "ymer.factory-preview"
# The previewed app runs as an opaque origin: it may run scripts and submit forms to
# itself, but cannot reach Ymer's storage, cookies or API, open pop-ups, or navigate the
# page around it. It may load its own files and inline styles and scripts only.
PREVIEW_CSP = (
    "sandbox allow-scripts allow-forms allow-modals; "
    "default-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'none'; frame-ancestors 'self'; "
    "base-uri 'none'; form-action 'none'"
)


def _release(project: FactoryProject, number: int) -> FactoryRelease:
    release = db_session.scalars(
        select(FactoryRelease).where(
            FactoryRelease.factory_id == project.page_id, FactoryRelease.number == number
        )
    ).first()
    if release is None:
        raise NotFound("No such release.")
    return release


def _files(release: FactoryRelease) -> dict[str, str]:
    try:
        return release_files(release, db_session)
    except ArtifactError as exc:
        raise ServiceUnavailable(str(exc)) from exc


def _architecture(release: FactoryRelease) -> str:
    """The architecture page's text as the release's build saw it."""
    run = db_session.get(FactoryRun, release.run_id) if release.run_id else None
    return str((run.context or {}).get("architecture") or "") if run else ""


def _package(
    page: Page,
    release: FactoryRelease,
    ci: tuple[str, ...] = PROVIDERS,
    *,
    handoff: bool = True,
) -> dict[str, str]:
    """A release as delivered: its files, packaging and handoff files (unchecked)."""
    try:
        pack = pack_for(release.stack_pack, release.stack)
    except PackError as exc:
        raise Conflict(str(exc)) from exc
    return package_files(
        _files(release),
        app=page.title,
        number=release.number,
        stack=pack,
        notes=release.notes,
        when=release.created_at,
        requests=[f"#{c.number} {c.title}" for c in release_requests(db_session, release)],
        ci=ci,
        factory_id=str(release.factory_id) if handoff else None,
        architecture=_architecture(release),
        handoff=handoff,
    )


def _delivered_files(
    page: Page, release: FactoryRelease, ci: tuple[str, ...] = PROVIDERS
) -> dict[str, str]:
    """What a download or push hands out. Never anything that looks like a credential:
    the customer's archive must hold no keys or tokens (YM-05-06)."""
    files = _package(page, release, ci)
    found = find_credentials(files)
    if found:
        shown = ", ".join(f"{f['path']} ({f['reason']})" for f in found[:5])
        raise Conflict(
            f"Release {release.number} is not delivered because some files look like they "
            f"hold credentials: {shown}. Move secrets into environment variables, then build "
            "and release again."
        )
    return files


@deliver_bp.get("/releases")
@login_required
def list_releases(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    releases = db_session.scalars(
        select(FactoryRelease)
        .where(FactoryRelease.factory_id == project.page_id)
        .order_by(FactoryRelease.number.desc())
        .limit(50)
    ).all()
    return jsonify(releases=[release_json(db_session, r) for r in releases])


def _builders(project: FactoryProject, previous: FactoryRelease | None) -> set[uuid.UUID]:
    """Who started the builds whose work a new release would ship (since the last one)."""
    query = select(FactoryRun.started_by_id).where(
        FactoryRun.factory_id == project.page_id,
        FactoryRun.status == RunStatus.PASSED.value,
        FactoryRun.started_by_id.is_not(None),
    )
    if previous is not None:
        query = query.where(FactoryRun.created_at > previous.created_at)
    return set(db_session.scalars(query))


class ReleaseBody(BaseModel):
    notes: str = Field(default="", max_length=5000)


@deliver_bp.post("/releases")
@login_required
def release(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = parse_body(ReleaseBody)
    # One release at a time per factory: a second request waits here, then finds nothing
    # new to release, so a double click or two editors never make two releases.
    db_session.execute(
        select(FactoryProject.page_id)
        .where(FactoryProject.page_id == project.page_id)
        .with_for_update()
    )
    if _active_run(project) is not None:
        raise Conflict("A build is running. Release once it has finished.")
    run = db_session.scalars(
        select(FactoryRun)
        .where(FactoryRun.factory_id == project.page_id)
        .order_by(FactoryRun.created_at.desc())
        .limit(1)
    ).first()
    if run is None or run.status != RunStatus.PASSED.value:
        raise Conflict("Only a build whose tests passed can be released. Build it first.")
    files = current_files(db_session, project.page_id)
    if not files:
        raise Conflict("The build has not written any files yet.")
    previous = latest_release(db_session, project.page_id)
    if previous is not None and _files(previous) == files:
        raise Conflict(f"Nothing changed since release {previous.number}.")
    settings = settings_for(current_app)
    if settings.factory_ci_gate:
        blocker = release_blocker(db_session, project, files, review=settings.factory_review)
        if blocker is not None:
            raise Conflict(blocker)
    builders = _builders(project, previous)
    if settings.factory_release_separate_approver and current_user().id in builders:
        raise Conflict(
            "You started a build whose work is in this release, so another editor must "
            "approve it (four-eyes releases are on for this server)."
        )
    try:
        created = create_release(
            db_session,
            project,
            run_id=run.id,
            notes=body.notes,
            user_id=current_user().id,
            store=settings.factory_release_store,
        )
    except ArtifactError as exc:
        db_session.rollback()
        raise ServiceUnavailable(f"{exc} Nothing was released; try again.") from exc
    if project.stage in (FactoryStage.BUILT.value, FactoryStage.PLANNED.value):
        project.stage = FactoryStage.RELEASED.value
    db_session.flush()
    audit.record(
        "factory.release",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "release": created.number,
            "run_id": str(run.id),
            "builders": sorted(str(b) for b in builders),
        },
    )
    data = factory_json(scope, page, project)
    out = release_json(db_session, created)
    db_session.commit()
    return jsonify(release=out, factory=data), 201


@deliver_bp.get("/releases/<int:number>/download")
@login_required
def download(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.VIEWER)
    rel = _release(project, number)
    folder = f"{slug(page.title)}-release-{rel.number}"
    data = zip_bytes(_delivered_files(page, rel), folder)
    return Response(
        data,
        mimetype="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{folder}.zip"',
            "Cache-Control": "private, no-store",
        },
    )


# --- preview ----------------------------------------------------------------------------


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings_for(current_app).secret_key, salt=PREVIEW_SALT)


@deliver_bp.post("/releases/<int:number>/preview")
@login_required
def preview_link(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    """Open a release in the browser. A static web app gets a short-lived link to its
    files (``kind: static``); a server app gets a live preview, started if it is not
    running yet (``kind: live``, then poll ``GET /preview``)."""
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    rel = _release(project, number)
    settings = settings_for(current_app)
    kind = preview_kind(rel, settings)
    if kind == "live":
        preview, queued = request_preview(db_session, rel, settings, user_id=current_user().id)
        if queued:
            ratelimit.hit(
                "factory-preview",
                str(current_user().id),
                30,
                3600,
                "Many previews were started in the last hour. Try again later.",
            )
            audit.record(
                "factory.preview",
                actor=current_user(),
                workspace_id=workspace_id,
                target=("page", page_id),
                details={"release": rel.number},
            )
        db_session.commit()
        if queued:
            _start_preview(preview.id)
        return jsonify(kind="live", preview=_team_preview_json(preview, workspace_id))
    if kind != "static":
        raise UnprocessableEntity(
            "This release cannot be previewed in the browser here. Download it to run it."
        )
    token = _serializer().dumps(
        {"r": str(rel.id), "u": str(current_user().id), "w": str(workspace_id)}
    )
    minutes = settings.factory_preview_minutes
    url = url_for("api.factory_preview.serve", token=token, path="index.html")
    return jsonify(kind="static", url=url, expires_in=minutes * 60)


def _start_preview(preview_id: uuid.UUID) -> None:
    if settings_for(current_app).factory_run_inline:
        from ymer.factory.runner import start_preview_inline

        start_preview_inline(current_app._get_current_object(), preview_id)


def _reap() -> None:
    """Without a worker (development), stop idle previews when someone looks."""
    if settings_for(current_app).factory_run_inline:
        from ymer.factory.runner import reap_previews

        reap_previews(current_app._get_current_object())


def _team_preview_json(preview: FactoryPreview, workspace_id: uuid.UUID) -> dict:
    settings = settings_for(current_app)
    url = None
    if preview.status == PreviewStatus.RUNNING.value:
        token = team_token(settings, preview.factory_id, current_user().id, workspace_id)
        url = entry_url(settings, preview.factory_id, token, _preview_path(preview))
    return preview_json(db_session, preview, url)


def _preview_path(preview: FactoryPreview) -> str:
    rel = db_session.get(FactoryRelease, preview.release_id)
    try:
        spec = pack_for(rel.stack_pack, rel.stack).container or {}
    except PackError:
        spec = {}
    return spec.get("path", "/")


@deliver_bp.get("/preview")
@login_required
def get_preview(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """The factory's live preview (starting, running, or the last one that ended)."""
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    _reap()
    preview = latest_preview(db_session, project.page_id)
    return jsonify(preview=_team_preview_json(preview, workspace_id) if preview else None)


@deliver_bp.delete("/preview")
@login_required
def stop_preview(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.EDITOR)
    from ymer.factory.runner import apphost_for

    host = apphost_for(current_app._get_current_object())
    for row in db_session.scalars(
        select(FactoryPreview).where(
            FactoryPreview.factory_id == project.page_id,
            FactoryPreview.status.in_(ACTIVE_PREVIEW_STATUSES),
        )
    ).all():
        stop_live(db_session, row, host, "stopped")
    db_session.commit()
    preview = latest_preview(db_session, project.page_id)
    return jsonify(preview=_team_preview_json(preview, workspace_id) if preview else None)


def _preview_release(token: str) -> FactoryRelease:
    """The release a preview link points at, if the link is valid and its creator can
    still open the factory."""
    minutes = settings_for(current_app).factory_preview_minutes
    try:
        data = _serializer().loads(token, max_age=minutes * 60)
        if "c" in data:
            return _customer_preview_release(uuid.UUID(data["r"]), uuid.UUID(data["c"]), data["h"])
        release_id, user_id, workspace_id = (uuid.UUID(data[k]) for k in ("r", "u", "w"))
    except SignatureExpired as exc:
        raise NotFound("This preview link has expired. Open the preview again.") from exc
    except (BadSignature, KeyError, TypeError, ValueError) as exc:
        raise NotFound("No such preview.") from exc
    rel = db_session.get(FactoryRelease, release_id)
    user = db_session.get(User, user_id)
    if rel is None or user is None:
        raise NotFound("No such preview.")
    scope = WorkspaceScope.load(db_session, user, workspace_id)
    scope.get_page(rel.factory_id, Role.VIEWER)  # 404 when they lost access
    return rel


def customer_preview_link(rel: FactoryRelease, customer: CustomerProject) -> tuple[str, int]:
    """A preview link for a customer in the portal. It works while the customer's private
    link stays the one it was made with (a new or revoked link ends it)."""
    if preview_kind(rel, settings_for(current_app)) != "static":
        raise UnprocessableEntity(
            "This release cannot be previewed in the browser. Download it to run it."
        )
    token = _serializer().dumps(
        {"r": str(rel.id), "c": str(customer.id), "h": (customer.access_hash or "")[:16]}
    )
    minutes = settings_for(current_app).factory_preview_minutes
    return url_for("api.factory_preview.serve", token=token, path="index.html"), minutes * 60


def _customer_preview_release(
    release_id: uuid.UUID, customer_id: uuid.UUID, link: str
) -> FactoryRelease:
    rel = db_session.get(FactoryRelease, release_id)
    customer = db_session.get(CustomerProject, customer_id)
    if (
        rel is None
        or customer is None
        or customer.access_hash is None
        or customer.access_hash[:16] != link
        or customer.factory_id != rel.factory_id
        or customer.status not in (CustomerStatus.ACTIVE.value, CustomerStatus.CLOSED.value)
    ):
        raise NotFound("No such preview.")
    return rel


@preview_bp.get("/<token>/<path:path>")
def serve(token: str, path: str):
    rel = _preview_release(token)
    files = _files(rel)
    content = files.get(path)
    if content is None and (path.endswith("/") or "." not in path.rsplit("/", 1)[-1]):
        content = files.get(path.rstrip("/") + "/index.html")
        path = path.rstrip("/") + "/index.html"
    if content is None:
        raise NotFound("No such file in this release.")
    mimetype = mimetypes.guess_type(path)[0] or "text/plain"
    if path.endswith((".mjs", ".js")):
        mimetype = "text/javascript"
    response = Response(content, mimetype=mimetype)
    response.headers["Content-Security-Policy"] = PREVIEW_CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "private, no-store"
    # The sandboxed page has an opaque origin, so its own module scripts and styles are
    # cross-origin requests to us. The link itself is the credential, so any origin may
    # read these files; the browser sends no Ymer login with them.
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


# --- handoff -------------------------------------------------------------------------------


@deliver_bp.get("/releases/<int:number>/handoff")
@login_required
def handoff(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    """What a new owner gets with this release, checked: manifest, environment, docs,
    notices, lock files, and no credentials (YM-05-01, 02, 06)."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.VIEWER)
    rel = _release(project, number)
    files = _package(page, rel)
    try:
        manifest = parse_manifest(files[MANIFEST_PATH])
    except (KeyError, ManifestError):
        manifest = None
    items = checklist(files)
    return jsonify(
        checklist=items,
        ready=all(i["ok"] for i in items if i["key"] != "lockfiles"),
        manifest=manifest,
        artifact={
            "stored": bool(rel.artifact_key),
            "digest": rel.artifact_digest,
            "size": rel.artifact_size,
        },
    )


# --- git ----------------------------------------------------------------------------------


class PushBody(BaseModel):
    remote: str = Field(min_length=1, max_length=500)
    branch: str = Field(default="main", min_length=1, max_length=200)
    token: str = Field(default="", max_length=1000)
    # Per conflicted path, the side to keep: "repo" (the branch) or "ymer" (the release).
    resolutions: dict[str, Literal["repo", "ymer"]] = Field(default_factory=dict)
    # The branch head the person saw in the plan; the push stops if it moved since.
    expected_head: str | None = Field(default=None, max_length=64)


class PlanBlocked(Exception):
    def __init__(self, plan: Plan, message: str) -> None:
        super().__init__(message)
        self.plan = plan


def _last_push_release(project: FactoryProject, remote: str, branch: str) -> int | None:
    return db_session.scalar(
        select(FactoryRelease.number)
        .join(FactoryPush, FactoryPush.release_id == FactoryRelease.id)
        .where(
            FactoryRelease.factory_id == project.page_id,
            FactoryPush.remote == remote,
            FactoryPush.branch == branch,
            FactoryPush.status.in_(("pushed", "unchanged")),
        )
        .order_by(FactoryPush.created_at.desc())
        .limit(1)
    )


def delivered_base(
    page: Page,
    project: FactoryProject,
    files: dict[str, str],
    *,
    remote: str | None,
    branch: str | None,
    ci: tuple[str, ...] = PROVIDERS,
) -> tuple[dict[str, str] | None, FactoryRelease | None, str | None]:
    """What Ymer delivered last to a repository whose files are ``files``: (the files as
    delivered, that release, the compatibility adapter used). The repository's product
    manifest names the release; without one, the last push to that branch does."""
    try:
        manifest = read_delivered(files)
    except ManifestError:
        manifest = None
    number, adapted = None, None
    if manifest is not None:
        adapted = manifest.get("adapted_from")
        if adapted or manifest["project"]["id"] == str(project.page_id):
            number = manifest["release"]["number"]
    if number is None and remote and branch:
        number = _last_push_release(project, remote, branch)
    if number is None:
        return None, None, adapted
    rel = db_session.scalars(
        select(FactoryRelease).where(
            FactoryRelease.factory_id == project.page_id, FactoryRelease.number == number
        )
    ).first()
    if rel is None:
        return None, None, adapted
    if adapted:  # delivered before YM-05: no handoff files, no manifest
        return _package(page, rel, ci, handoff=False), rel, adapted
    return _package(page, rel, ci), rel, adapted


def _plan(
    page: Page,
    project: FactoryProject,
    rel: FactoryRelease,
    head: Tree | None,
    *,
    remote: str,
    branch: str,
    resolutions: dict[str, str],
) -> Plan:
    ci = providers_for(remote)
    target = _delivered_files(page, rel, ci)
    if head is None:
        return plan_push(base=None, base_release=None, head=None, head_sha=None, target=target)
    base, base_rel, adapted = delivered_base(
        page, project, head.files, remote=remote, branch=branch, ci=ci
    )
    return plan_push(
        base=base,
        base_release=base_rel.number if base_rel else None,
        head=head.files,
        head_sha=head.sha,
        target=target,
        resolutions=resolutions,
        adapted_from=adapted,
    )


def _git_target(body: PushBody) -> tuple[str, str]:
    settings = settings_for(current_app)
    try:
        remote = check_remote(body.remote, git_hosts(settings), settings.factory_git_allow_local)
        branch = check_branch(body.branch)
    except ValueError as exc:
        raise UnprocessableEntity(str(exc)) from exc
    return remote, branch


def _plan_json(plan: Plan, rel: FactoryRelease) -> dict:
    return {**plan.json(), "release": rel.number}


@deliver_bp.post("/releases/<int:number>/push/plan")
@login_required
def push_plan(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    """Fetch the branch and show how the release would land on it: human changes kept,
    files updated, migrations, and conflicts to resolve. Nothing is pushed."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    rel = _release(project, number)
    body = parse_body(PushBody)
    remote, branch = _git_target(body)
    settings = settings_for(current_app)
    ratelimit.hit(
        "git-push",
        str(current_user().id),
        settings.rate_limit_git_push,
        3600,
        "Too many pushes in the last hour. Try again later.",
    )
    planned: list[Plan] = []

    def decide(head: Tree | None) -> dict[str, str]:
        planned.append(
            _plan(
                page, project, rel, head, remote=remote, branch=branch, resolutions=body.resolutions
            )
        )
        raise PlanBlocked(planned[0], "planned only")

    try:
        push_files(
            decide,
            remote=remote,
            branch=branch,
            token=body.token,
            message="",
            author=("Ymer Factory", "factory@ymer.invalid"),
            timeout=settings.factory_git_timeout,
            ca_bundle=settings.factory_git_ca_bundle,
        )
    except PlanBlocked as done:
        return jsonify(plan=_plan_json(done.plan, rel))
    except GitError as exc:
        return jsonify(message=str(exc)), 502
    raise Conflict("The plan could not be made.")  # pragma: no cover


@deliver_bp.post("/releases/<int:number>/push")
@login_required
def push(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    rel = _release(project, number)
    body = parse_body(PushBody)
    remote, branch = _git_target(body)
    settings = settings_for(current_app)
    user = current_user()
    ratelimit.hit(
        "git-push",
        str(user.id),
        settings.rate_limit_git_push,
        3600,
        "Too many pushes in the last hour. Try again later.",
    )
    # Package once up front: a release holding credentials is refused before any fetch.
    _delivered_files(page, rel, providers_for(remote))
    record = FactoryPush(
        release_id=rel.id, remote=remote, branch=branch, status="failed", pushed_by_id=user.id
    )
    planned: list[Plan] = []

    def decide(head: Tree | None) -> dict[str, str]:
        if body.expected_head and (head.sha if head else None) != body.expected_head:
            plan = _plan(
                page, project, rel, head, remote=remote, branch=branch, resolutions=body.resolutions
            )
            raise PlanBlocked(plan, "The branch changed since the plan. Check the new plan.")
        plan = _plan(
            page, project, rel, head, remote=remote, branch=branch, resolutions=body.resolutions
        )
        planned.append(plan)
        if plan.blocked:
            raise PlanBlocked(
                plan,
                f"{len(plan.conflicts)} file(s) changed both in the repository and in this "
                "release. Pick which side to keep for each, or merge them in the repository "
                "and plan again.",
            )
        return plan.files

    try:
        result = push_files(
            decide,
            remote=remote,
            branch=branch,
            token=body.token,
            message=f"{page.title or 'App'}: release {rel.number}\n\n"
            f"{rel.notes or 'Built and released with Ymer Factory.'}\n\n"
            f"Released by {user.display_name} in Ymer Factory.",
            author=("Ymer Factory", "factory@ymer.invalid"),
            timeout=settings.factory_git_timeout,
            ca_bundle=settings.factory_git_ca_bundle,
        )
        record.status = "pushed" if result.changed else "unchanged"
        record.commit_sha = result.commit_sha
    except PlanBlocked as blocked:
        db_session.rollback()
        return jsonify(message=str(blocked), plan=_plan_json(blocked.plan, rel)), 409
    except GitError as exc:
        record.error = str(exc)
    if planned:
        record.upgrade = planned[-1].summary()
    db_session.add(record)
    project.git_remote, project.git_branch = remote, branch
    audit.record(
        "factory.push",
        actor=user,
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "release": rel.number,
            "remote": remote,
            "branch": branch,
            "status": record.status,
            "commit": record.commit_sha,
            "kept": len(planned[-1].kept) if planned else 0,
            "resolved": planned[-1].resolved if planned else {},
        },
    )
    db_session.flush()
    out = push_json(db_session, record)
    db_session.commit()
    return jsonify(push=out, release=release_json(db_session, rel)), (
        200 if record.status != "failed" else 502
    )
