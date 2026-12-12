"""One-step deploy of a factory's releases (``ymer.factory.deploy``).

Routes, under ``/api/workspaces/<ws>/factories/<factory page id>``:

- ``GET    /deploy``                  the target, the live deployment, the one going on, and
                                      the history (viewer)
- ``PUT    /deploy/target``           {kind, name?, host?, port?, user?, private_key?,
                                      new_key?, public_port?, public_url?, auto_on_accept?,
                                      forget_host_key?}: where the app is deployed (editor)
- ``POST   /deploy/check``            try the SSH target: connect and ask Docker (editor)
- ``POST   /releases/<n>/deploy``     deploy release n there (editor)
- ``DELETE /deploy``                  take the live app down; its data is kept (editor).
                                      ``?confirm_reconcile=true`` after an uncertain SSH
                                      cutover; with ``&abandon_remote=true`` the server is
                                      given up without contacting it (workspace owner).
                                      Refused while a deploy is running: 409 with
                                      ``reason: "deploy_running"``

The SSH private key is write-only: it is kept encrypted and never sent back, only its
public half (to add to the server's ``authorized_keys``).
"""

from __future__ import annotations

import uuid
from typing import Literal

from flask import Blueprint, current_app, jsonify, request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, NotFound, UnprocessableEntity

from ymer import audit, ratelimit
from ymer.api.factory import _factory
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.factory import deploy
from ymer.factory.deploy import secrets
from ymer.models import (
    DeployKind,
    FactoryDeployTarget,
    FactoryProject,
    FactoryRelease,
    Role,
)

deploy_bp = Blueprint(
    "factory_deploy",
    __name__,
    url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>",
)


def start_deploy(deployment_id: uuid.UUID) -> None:
    """Without a worker (development), deploy in a thread of this process."""
    app = current_app._get_current_object()
    if settings_for(app).factory_run_inline:
        from ymer.factory.runner import start_deploy_inline

        start_deploy_inline(app, deployment_id)


def _targets():
    from ymer.factory.runner import deploy_targets_for

    return deploy_targets_for(current_app._get_current_object())


def _release(project: FactoryProject, number: int) -> FactoryRelease:
    rel = db_session.scalars(
        select(FactoryRelease).where(
            FactoryRelease.factory_id == project.page_id, FactoryRelease.number == number
        )
    ).first()
    if rel is None:
        raise NotFound("No such release.")
    return rel


def _state(page, project: FactoryProject) -> dict:
    settings = settings_for(current_app)
    target = deploy.target_for(db_session, project.page_id)
    live = deploy.live_deployment(db_session, project.page_id)
    going = deploy.in_progress(db_session, project.page_id)
    pattern = deploy.hosted_pattern(settings)
    uncertain = deploy.reconciliation_required(db_session, project.page_id)
    target_info = deploy.target_json(target, settings)
    if uncertain and target_info is not None:
        target_info["problem"] = "Remote state is uncertain. Reconcile the SSH deployment first."
    return {
        "target": target_info,
        "reconciliation_required": uncertain,
        "live": deploy.deployment_json(db_session, live, with_log=False) if live else None,
        "deploying": deploy.deployment_json(db_session, going) if going else None,
        "history": [
            deploy.deployment_json(db_session, row)
            for row in deploy.history(db_session, project.page_id)
        ],
        "hosted": {
            "available": pattern is not None,
            "suffix": pattern[1] if pattern else None,
            "scheme": pattern[0] if pattern else None,
            "suggested_name": deploy.suggest_name(page.title, project.page_id),
        },
    }


@deploy_bp.get("/deploy")
@login_required
def get_deploy(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.VIEWER)
    return jsonify(_state(page, project))


class TargetBody(BaseModel):
    kind: Literal["hosted", "ssh"]
    name: str | None = Field(default=None, max_length=63)
    host: str | None = Field(default=None, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    user: str | None = Field(default=None, max_length=64)
    # Paste a private key, or ask Ymer to make a new one (its public half comes back).
    private_key: str | None = Field(default=None, max_length=secrets.MAX_KEY)
    new_key: bool = False
    public_port: int = Field(default=8080, ge=1, le=65535)
    public_url: str | None = Field(default=None, max_length=500)
    auto_on_accept: bool = False
    # Forget the pinned host key (the server was rebuilt); the next deploy pins again.
    forget_host_key: bool = False


@deploy_bp.put("/deploy/target")
@login_required
def set_target(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = parse_body(TargetBody)
    settings = settings_for(current_app)
    # Locked, like request_deploy does, so no deploy is queued between the check that
    # the app is not deployed and saving the new place.
    target = db_session.scalars(
        select(FactoryDeployTarget)
        .where(FactoryDeployTarget.factory_id == project.page_id)
        .with_for_update()
    ).first()
    uncertain = deploy.reconciliation_required(db_session, project.page_id)
    busy = deploy.live_deployment(db_session, project.page_id) or deploy.in_progress(
        db_session, project.page_id
    )
    try:
        if body.kind == DeployKind.HOSTED.value:
            name = deploy.check_name(body.name or "")
            where = ("hosted", name)
        else:
            host = deploy.check_ssh_host(body.host or "", settings)
            user = deploy.check_ssh_user(body.user or "")
            public_url = deploy.check_public_url(body.public_url)
            where = ("ssh", host, body.port, user, body.public_port)
            if body.private_key:
                secrets.load(body.private_key)
    except ValueError as exc:
        raise UnprocessableEntity(str(exc)) from exc
    before = None
    if target is not None:
        before = (
            ("hosted", target.name)
            if target.kind == DeployKind.HOSTED.value
            else (
                "ssh",
                target.ssh_host,
                target.ssh_port,
                target.ssh_user,
                target.public_port,
            )
        )
    if uncertain:
        # Nothing about where the app runs may change until the cutover is reconciled.
        # How Ymer reaches that same server may (a new key, or forgetting the host key
        # of a server that was rebuilt): without it the reconciliation could never run.
        # Such a repair carries everything else as it is stored, the address people
        # open and deploying on acceptance included.
        repair = bool(body.private_key or body.new_key or body.forget_host_key)
        same = (
            body.kind == DeployKind.SSH.value
            and before == where
            and public_url == target.public_url
            and body.auto_on_accept == target.auto_on_accept
        )
        if not repair or not same:
            raise Conflict("Reconcile the uncertain SSH deployment before changing its target.")
    if before is not None and busy is not None and before != where:
        raise Conflict(
            "The app is deployed (or deploying) where it is now. Take it down first, "
            "then move it (or change its port)."
        )
    if body.kind == DeployKind.HOSTED.value:
        clash = db_session.scalars(
            select(FactoryDeployTarget).where(
                FactoryDeployTarget.name == where[1],
                FactoryDeployTarget.factory_id != project.page_id,
            )
        ).first()
        if clash is not None:
            raise Conflict("Another app already has this address. Pick another name.")
    if target is None:
        target = FactoryDeployTarget(factory_id=project.page_id, kind=body.kind)
        db_session.add(target)
    target.kind = body.kind
    target.auto_on_accept = body.auto_on_accept
    target.updated_by_id = current_user().id
    if body.kind == DeployKind.HOSTED.value:
        target.name = where[1]
    else:
        target.name = None
        if (target.ssh_host, target.ssh_port) != (where[1], where[2]) or body.forget_host_key:
            target.ssh_host_key = None
        target.ssh_host, target.ssh_port, target.ssh_user = where[1], where[2], where[3]
        target.public_port, target.public_url = body.public_port, public_url
        if busy is not None and busy.status == "live" and busy.kind == DeployKind.SSH.value:
            # Only the address people open changed (a move is refused above): the live
            # deployment and the portal link follow it.
            busy.url = deploy.ssh_url(target)
        try:
            if body.private_key:
                target.ssh_key_encrypted = secrets.encrypt(
                    settings, project.page_id, body.private_key.strip() + "\n"
                )
            elif body.new_key or target.ssh_key_encrypted is None:
                target.ssh_key_encrypted = secrets.encrypt(
                    settings, project.page_id, secrets.generate()
                )
        except deploy.DeployError as exc:
            raise UnprocessableEntity(str(exc)) from exc
    audit.record(
        "factory.deploy_target",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "kind": body.kind,
            "name": target.name,
            "host": target.ssh_host if body.kind == "ssh" else None,
            "new_key": bool(body.private_key or body.new_key),
            "auto_on_accept": body.auto_on_accept,
        },
    )
    try:
        db_session.commit()
    except IntegrityError as exc:
        db_session.rollback()
        if "uq_factory_deploy_targets_name" not in str(exc.orig):
            raise
        raise Conflict("Another app already has this address. Pick another name.") from exc
    return jsonify(_state(page, project))


@deploy_bp.post("/deploy/check")
@login_required
def check_target(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """Connect to the SSH target and ask Docker for its version, without deploying."""
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.EDITOR)
    settings = settings_for(current_app)
    target = deploy.target_for(db_session, project.page_id)
    if target is None or target.kind != DeployKind.SSH.value:
        raise Conflict("Only a server reached over SSH can be checked.")
    ratelimit.hit(
        "factory-deploy-check",
        str(current_user().id),
        30,
        3600,
        "Many checks in the last hour. Try again later.",
    )
    from ymer.factory.deploy.ssh import SshTarget, remote_state

    ssh = _targets()(DeployKind.SSH.value)
    if not isinstance(ssh, SshTarget):  # pragma: no cover - only in odd test setups
        raise Conflict("SSH deploys are not available.")
    try:
        remote = ssh.connect(target, settings)
    except deploy.DeployError as exc:
        return jsonify(ok=False, message=str(exc))
    try:
        code, out = remote.run("docker version --format '{{.Server.Version}}'", timeout=60)
        host_key = remote.host_key
        state = "unknown"
        if code == 0:
            try:
                live = deploy.live_deployment(db_session, project.page_id)
                state = remote_state(remote, target, live)
            except deploy.DeployError:
                state = "unknown"
    except deploy.DeployError as exc:
        return jsonify(ok=False, message=str(exc))
    finally:
        remote.close()
    if code != 0:
        return jsonify(
            ok=False,
            message=f"Connected, but Docker did not answer for {target.ssh_user}: "
            f"{out.strip()[:500]}",
            host_key=host_key,
        )
    pinned = target.ssh_host_key
    return jsonify(
        ok=True,
        message=f"Connected. Docker {out.strip()} answers. Remote deployment: {state}.",
        remote_state=state,
        host_key=host_key,
        host_key_matches=pinned is None or pinned.split()[:2] == host_key.split()[:2],
    )


@deploy_bp.post("/releases/<int:number>/deploy")
@login_required
def deploy_release(workspace_id: uuid.UUID, page_id: uuid.UUID, number: int):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    rel = _release(project, number)
    settings = settings_for(current_app)
    target = deploy.target_for(db_session, project.page_id)
    try:
        row, queued = deploy.request_deploy(
            db_session, rel, target, settings, user_id=current_user().id
        )
    except deploy.DeployError as exc:
        raise Conflict(str(exc)) from exc
    if queued:
        ratelimit.hit(
            "factory-deploy",
            str(current_user().id),
            30,
            3600,
            "Many deploys were started in the last hour. Try again later.",
        )
        audit.record(
            "factory.deploy",
            actor=current_user(),
            workspace_id=workspace_id,
            target=("page", page.id),
            details={"release": rel.number, "kind": row.kind},
        )
    db_session.commit()
    if queued:
        start_deploy(row.id)
    return jsonify(_state(page, project)), 202 if queued else 200


class _DeployRunning(Conflict):
    """A take-down refused because a deploy is running: a 409 like every other refusal,
    with a ``reason`` in the answer. Any other failed take-down of an SSH app may mean
    the server is gone, and the page then offers to stop tracking the app there. After
    this one it must not, and it cannot tell them apart by the sentence."""

    reason = "deploy_running"


@deploy_bp.delete("/deploy")
@login_required
def take_down(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    abandon = request.args.get("abandon_remote") == "true"
    if abandon:
        # Closing the record of an app that may still run somewhere is the owner's call.
        scope.require_workspace_role(Role.OWNER)
    try:
        rows = deploy.take_down(
            db_session,
            project.page_id,
            _targets(),
            confirm_reconcile=request.args.get("confirm_reconcile") == "true",
            abandon_remote=abandon,
        )
    except deploy.DeployError as exc:
        db_session.rollback()
        refusal = _DeployRunning if isinstance(exc, deploy.DeployRunning) else Conflict
        raise refusal(str(exc)) from exc
    if rows:
        details: dict = {"deployments": [str(r.id) for r in rows]}
        if abandon:
            details["host"] = deploy.ssh_host_of(deploy.target_for(db_session, project.page_id))
        audit.record(
            "factory.deploy_abandon" if abandon else "factory.undeploy",
            actor=current_user(),
            workspace_id=workspace_id,
            target=("page", page.id),
            details=details,
            commit=True,
        )
    return jsonify(_state(page, project))
