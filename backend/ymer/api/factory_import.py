"""Importing a repository into a factory (roadmap YM-05-03).

Routes, under ``/api/workspaces/<ws>/factories/<factory page id>``:

- ``GET  /imports``        the imports, newest first, with their provenance
- ``POST /imports/plan``   {remote, ref, token?, resolutions?}: read the repository at
                           ``ref`` (a branch, or a full commit sha) and show how it would
                           meet the factory's working files. Nothing changes.
- ``POST /imports``        {remote, ref, token?, resolutions?, expected_sha?}: import it.
                           ``expected_sha`` pins the commit the person planned on; when a
                           branch moved since, nothing is imported.

The repository's files become the working files the next build starts from. When the
repository came from one of this factory's releases (its product manifest says so),
the import is a three-way merge against that release: changes people made in the
repository and changes Ymer made since that release both survive, and edits that
overlap are conflicts to resolve per file ("factory" or "repo"). Ymer's own files
(``.ymer-ci/``, ``.ymer/``) and packaging nobody changed are not taken in.

Every import is recorded with where it came from: the remote, the ref asked for, the
commit it resolved to, the digest of the files read, the release it was based on, and
what was kept, skipped (binary or too large) and resolved. Tokens are used once and
never stored. Importing needs editor access, and no build may be running.
"""

import uuid
from typing import Literal

from flask import Blueprint, current_app, jsonify
from pydantic import BaseModel, Field
from sqlalchemy import select
from werkzeug.exceptions import Conflict, UnprocessableEntity

from ymer import audit, ratelimit
from ymer.api.factory import _active_run, _factory, git_hosts
from ymer.api.factory_deliver import delivered_base
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.factory.artifacts import release_files
from ymer.factory.git import GitError, Tree, check_ref, check_remote, fetch_tree
from ymer.factory.merge import tree_digest
from ymer.factory.releases import current_files
from ymer.factory.upgrade import Plan, importable, plan_import
from ymer.models import FactoryFile, FactoryImport, FactoryProject, Page, Role, User

import_bp = Blueprint(
    "factory_import",
    __name__,
    url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>",
)

MAX_PATH = 300


class ImportBody(BaseModel):
    remote: str = Field(min_length=1, max_length=500)
    ref: str = Field(default="main", min_length=1, max_length=200)
    token: str = Field(default="", max_length=1000)
    resolutions: dict[str, Literal["factory", "repo"]] = Field(default_factory=dict)
    expected_sha: str | None = Field(default=None, max_length=64)


def _target(body: ImportBody) -> tuple[str, str]:
    settings = settings_for(current_app)
    try:
        remote = check_remote(body.remote, git_hosts(settings), settings.factory_git_allow_local)
        ref = check_ref(body.ref)
    except ValueError as exc:
        raise UnprocessableEntity(str(exc)) from exc
    return remote, ref


def _read(body: ImportBody, remote: str, ref: str) -> Tree:
    settings = settings_for(current_app)
    ratelimit.hit(
        "git-import",
        str(current_user().id),
        settings.rate_limit_git_push,
        3600,
        "Too many repository reads in the last hour. Try again later.",
    )
    return fetch_tree(
        remote=remote,
        ref=ref,
        token=body.token,
        timeout=settings.factory_git_timeout,
        ca_bundle=settings.factory_git_ca_bundle,
    )


def _plan(page: Page, project: FactoryProject, tree: Tree, body: ImportBody) -> Plan:
    base, base_rel, adapted = delivered_base(page, project, tree.files, remote=None, branch=None)
    release_base = release_files(base_rel, db_session) if base_rel else None
    incoming = importable(tree.files, base, release_base)
    incoming = {p: c for p, c in incoming.items() if len(p) <= MAX_PATH}
    return plan_import(
        base=release_base,
        base_release=base_rel.number if base_rel else None,
        working=current_files(db_session, project.page_id),
        incoming=incoming,
        head_sha=tree.sha,
        resolutions=body.resolutions,
        adapted_from=adapted,
    )


def _person(user_id: uuid.UUID | None) -> dict | None:
    user = db_session.get(User, user_id) if user_id else None
    return {"id": str(user.id), "display_name": user.display_name} if user else None


def import_json(row: FactoryImport) -> dict:
    return {
        "id": str(row.id),
        "remote": row.remote,
        "ref": row.ref,
        "commit_sha": row.commit_sha,
        "tree_digest": row.tree_digest,
        "status": row.status,
        "base_release": row.base_release,
        "details": row.details,
        "error": row.error,
        "imported_by": _person(row.imported_by_id),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@import_bp.get("/imports")
@login_required
def list_imports(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    rows = db_session.scalars(
        select(FactoryImport)
        .where(FactoryImport.factory_id == project.page_id)
        .order_by(FactoryImport.created_at.desc())
        .limit(30)
    ).all()
    return jsonify(imports=[import_json(r) for r in rows])


@import_bp.post("/imports/plan")
@login_required
def import_plan(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = parse_body(ImportBody)
    remote, ref = _target(body)
    try:
        tree = _read(body, remote, ref)
    except GitError as exc:
        return jsonify(message=str(exc)), 502
    plan = _plan(page, project, tree, body)
    return jsonify(plan={**plan.json(), "skipped": tree.skipped, "commit_sha": tree.sha})


@import_bp.post("/imports")
@login_required
def import_repository(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = parse_body(ImportBody)
    remote, ref = _target(body)
    if _active_run(project) is not None:
        raise Conflict("A build is running. Import once it has finished.")
    user = current_user()
    row = FactoryImport(
        factory_id=project.page_id,
        remote=remote,
        ref=ref,
        status="failed",
        imported_by_id=user.id,
        details={},
    )
    try:
        tree = _read(body, remote, ref)
    except GitError as exc:
        row.error = str(exc)
        db_session.add(row)
        db_session.commit()
        return jsonify(message=str(exc), imported=import_json(row)), 502
    row.commit_sha, row.tree_digest = tree.sha, f"sha256:{tree_digest(tree.files)}"
    plan = _plan(page, project, tree, body)
    if body.expected_sha and tree.sha != body.expected_sha:
        return jsonify(
            message="The repository changed since the plan. Check the new plan.",
            plan={**plan.json(), "skipped": tree.skipped, "commit_sha": tree.sha},
        ), 409
    if plan.blocked:
        return jsonify(
            message=f"{len(plan.conflicts)} file(s) changed both in the repository and in the "
            "factory. Pick which side to keep for each.",
            plan={**plan.json(), "skipped": tree.skipped, "commit_sha": tree.sha},
        ), 409
    working = current_files(db_session, project.page_id)
    for path, content in plan.files.items():
        if working.get(path) == content:
            continue
        existing = db_session.get(FactoryFile, (project.page_id, path))
        if existing is None:
            db_session.add(FactoryFile(factory_id=project.page_id, path=path, content=content))
        else:
            existing.content, existing.run_id = content, None
    for path in working:
        if path not in plan.files:
            existing = db_session.get(FactoryFile, (project.page_id, path))
            if existing is not None:
                db_session.delete(existing)
    changed = bool(plan.added or plan.changed or plan.removed)
    row.status = "imported" if changed else "unchanged"
    row.base_release = plan.base_release
    row.details = {**plan.summary(), "skipped": tree.skipped}
    db_session.add(row)
    audit.record(
        "factory.import",
        actor=user,
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "remote": remote,
            "ref": ref,
            "commit": tree.sha,
            "status": row.status,
            "base_release": plan.base_release,
        },
    )
    db_session.flush()
    out = import_json(row)
    db_session.commit()
    return jsonify(imported=out, plan=plan.json()), 200
