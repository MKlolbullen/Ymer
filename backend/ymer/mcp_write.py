"""Governed write tools for Ymer's MCP gateway (roadmap YM-06-04).

A token made with write access lets an AI client ask for changes to a Factory project.
Asking is all it can do:

- ``propose_task_update``: change a task's status or detail. Held until a person applies
  it; refused at apply time if the task changed in between.
- ``apply_patch_to_attempt``: a set of file changes, held as an attempt outside the
  project's working files, with what each path held when it was asked. Applying it is a
  three-way merge into the working files (``ymer.factory.merge``); overlapping edits are
  a conflict and nothing is written.
- ``run_check``: queue the project's checks (lint, build, test, smoke) on the working
  files. This runs at once, because checks only read the files and run in the sandbox;
  when checks are already running, the running ones are answered instead.
- ``request_approval``: ask a person to approve a release or a deploy. Approving only
  records the person's answer: no tool can release, publish or deploy, and the person
  still does that with the usual Release and Deploy buttons and every gate behind them.
- ``get_request``: how a request stands, for the client to poll.

Every write tool takes an ``idempotency_key``. The same key returns the same request,
so a retried call is safe; the same key with other arguments is refused. Every call
loads the token owner's workspace scope again, and changing tools need the editor role
on the project, as in the UI. Requests are reviewed in Ymer (``ymer.api.mcp``), never
with a token.
"""

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Forbidden, NotFound

from ymer.models import (
    FactoryFile,
    FactoryProject,
    FactoryRun,
    FactoryStage,
    McpRequest,
    Page,
    Role,
    User,
)
from ymer.models.factory import ACTIVE_RUN_STATUSES

MAX_PATCH_FILES = 50
MAX_PATCH_CHARS = 800_000  # all new contents of one patch together
MAX_DETAIL = 4_000
MAX_REASON = 2_000
KEY_PATTERN = r"^[A-Za-z0-9._:-]{8,64}$"
APPROVAL_ACTIONS = ("release", "deploy")
ITERABLE = (FactoryStage.PLANNED.value, FactoryStage.BUILT.value, FactoryStage.RELEASED.value)


def _now() -> datetime:
    return datetime.now(UTC)


def _failed(message: str) -> Exception:
    from ymer.mcp import ToolFailed

    return ToolFailed(message)


def _writable(caller: Any, project_id: Any) -> tuple[Page, FactoryProject]:
    """A project the caller may change: a write token, and the editor role on it."""
    from ymer.mcp import NOT_FOUND, _project

    if caller.token.scope != "write":
        raise _failed(
            "This token can only read. Make a token with write access in Ymer to ask for changes."
        )
    page, project = _project(caller, project_id)
    try:
        caller.scope.get_page(page.id, Role.EDITOR)
    except Forbidden as exc:
        raise _failed("You can read this project but not change it.") from exc
    except NotFound as exc:
        raise _failed(NOT_FOUND) from exc
    return page, project


def _args_hash(name: str, args: dict) -> str:
    return hashlib.sha256(
        json.dumps({"tool": name, "args": args}, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _existing(caller: Any, key: str) -> McpRequest | None:
    return caller.scope.session.scalar(
        select(McpRequest).where(
            McpRequest.workspace_id == caller.token.workspace_id,
            McpRequest.user_id == caller.user.id,
            McpRequest.idempotency_key == key,
        )
    )


def _replay(caller: Any, name: str, args: dict) -> McpRequest | None:
    """The request this key already made, or None. A key used for another call (other
    tool, project or arguments) is refused, so a mistake cannot pass for a retry."""
    row = _existing(caller, args["idempotency_key"])
    if row is None:
        return None
    if row.args_hash != _args_hash(name, args):
        raise _failed(
            "This idempotency_key was already used for a different call. Use a new key "
            "for a new request."
        )
    return row


def _record(
    caller: Any,
    project: FactoryProject,
    name: str,
    args: dict,
    *,
    kind: str,
    summary: str,
    payload: dict,
    status: str = "pending",
    result: dict | None = None,
) -> tuple[McpRequest, bool]:
    """Save a request; returns it and whether it is new. Two calls racing with one key
    meet at the unique index, and the loser answers with the winner's row."""
    session = caller.scope.session
    row = McpRequest(
        id=uuid.uuid4(),
        workspace_id=caller.token.workspace_id,
        factory_id=project.page_id,
        token_id=caller.token.id,
        user_id=caller.user.id,
        kind=kind,
        status=status,
        idempotency_key=args["idempotency_key"],
        args_hash=_args_hash(name, args),
        summary=summary[:500],
        payload=payload,
        result=result,
        created_at=_now(),
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        existing = _replay(caller, name, args)
        if existing is None:
            raise
        return existing, False
    _audit(caller.user, row, "mcp.request_create")
    return row, True


def _audit(actor: User, row: McpRequest, action: str) -> None:
    from ymer import audit

    audit.record(
        action,
        actor=actor,
        workspace_id=row.workspace_id,
        target=("mcp_request", row.id),
        details={"kind": row.kind, "status": row.status, "factory": str(row.factory_id)},
    )


def request_json(row: McpRequest, *, replayed: bool = False) -> dict:
    out = {
        "request_id": str(row.id),
        "project_id": str(row.factory_id),
        "kind": row.kind,
        "status": row.status,
        "summary": row.summary,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "review_note": row.review_note,
        "result": row.result,
    }
    if replayed:
        out["replayed"] = True  # this key was used before: nothing new was asked
    return out


def _mcp_json(row: McpRequest, *, replayed: bool = False) -> dict:
    """A request as an MCP client sees it: people's text (task titles in the summary, the
    reviewer's note) passes the same secret filter as every other gateway answer."""
    from ymer.mcp import _clean

    out = request_json(row, replayed=replayed)
    out["summary"] = _clean(out["summary"])
    out["review_note"] = _clean(out["review_note"]) if out["review_note"] else None
    return out


# --- tasks ------------------------------------------------------------------------------


def _task_props(session: Any, tasks_page_id: uuid.UUID) -> dict:
    from ymer.databases import properties_of

    return {p.name: p for p in properties_of(session, tasks_page_id)}


def _find_task(caller: Any, project: FactoryProject, task_id: str) -> dict:
    from ymer.mcp import _tasks

    tasks = _tasks(caller, project)
    if tasks is None:
        raise _failed("This project has no task list yet, or you cannot see it.")
    task = next((t for t in tasks if t["row_id"] == task_id), None)
    if task is None:
        raise _failed("Task not found. Use an id from list_tasks.")
    return task


def propose_task_update(caller: Any, args: dict) -> dict:
    _page, project = _writable(caller, args["project_id"])
    replay = _replay(caller, "propose_task_update", args)
    if replay is not None:
        return _mcp_json(replay, replayed=True)
    task = _find_task(caller, project, str(args["task_id"]))
    status = args.get("status")
    detail = args.get("detail")
    if status is None and detail is None:
        raise _failed("Give a new status, a new detail, or both.")
    if status is not None:
        prop = _task_props(caller.scope.session, project.tasks_page_id).get("Status")
        options = [o["name"] for o in (prop.config.get("options", []) if prop else [])]
        if status not in options:
            raise _failed(f"Unknown status {status!r}. Use one of: {', '.join(options)}.")
    changes = []
    if status is not None:
        changes.append(f"status {task['status']} -> {status}")
    if detail is not None:
        changes.append("new detail")
    row, new = _record(
        caller,
        project,
        "propose_task_update",
        args,
        kind="task_update",
        summary=f"Task {task['title']!r}: {', '.join(changes)}",
        payload={
            "task_id": task["row_id"],
            "title": task["title"],
            "status_before": task["status"],
            "detail_before": task["detail"],
            "status": status,
            "detail": detail,
            "reason": args.get("reason") or "",
        },
    )
    return _mcp_json(row, replayed=not new)


def apply_task_update(session: Any, project: FactoryProject, row: McpRequest) -> dict:
    """Apply a task update; raises ValueError when the task moved on since it was asked."""
    from ymer.ai.indexing import mark_dirty
    from ymer.databases import search_text_for
    from ymer.factory.build import read_tasks, set_task_status
    from ymer.factory.ci import _set_task_detail
    from ymer.models import DatabaseRow

    p = row.payload
    if project.tasks_page_id is None:
        raise ValueError("The project has no task list any more.")
    # Hold the row while checking and changing it, so a person's edit in between is
    # never written over.
    target = session.scalar(
        select(DatabaseRow)
        .where(
            DatabaseRow.id == uuid.UUID(p["task_id"]),
            DatabaseRow.database_id == project.tasks_page_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None:
        raise ValueError("The task is gone.")
    props = _task_props(session, project.tasks_page_id)
    if p.get("status") is not None:
        status_prop = props.get("Status")
        options = status_prop.config.get("options", []) if status_prop else []
        if not any(o["name"] == p["status"] for o in options):
            raise ValueError(f"The task list no longer has the status {p['status']!r}.")
    if p.get("detail") is not None and "Detail" not in props:
        raise ValueError("The task list no longer has a Detail column.")
    task = next(
        (t for t in read_tasks(session, project.tasks_page_id) if t["row_id"] == p["task_id"]),
        None,
    )
    if task is None:
        raise ValueError("The task is gone.")
    if task["status"] != p["status_before"] or task["detail"] != p["detail_before"]:
        raise ValueError("The task changed since this was asked; reject it and ask again.")
    if p.get("status") is not None:
        set_task_status(session, project.tasks_page_id, p["task_id"], p["status"])
    if p.get("detail") is not None:
        _set_task_detail(session, project.tasks_page_id, p["task_id"], p["detail"])
    target.search_text = search_text_for(list(props.values()), target.values)
    mark_dirty(session, [project.tasks_page_id])
    session.flush()
    return {"task_id": p["task_id"]}


# --- patches ----------------------------------------------------------------------------


def _check_patch(files: dict) -> dict[str, str | None]:
    from ymer.factory.sandbox.docker import safe_path

    if not files:
        raise _failed("files is empty: give at least one path.")
    if len(files) > MAX_PATCH_FILES:
        raise _failed(f"A patch can change at most {MAX_PATCH_FILES} files.")
    patch: dict[str, str | None] = {}
    total = 0
    for path, content in files.items():
        try:
            clean = str(safe_path(path))
        except ValueError as exc:
            raise _failed(f"Not a safe relative path: {path!r}.") from exc
        if len(clean) > 300:
            raise _failed(f"Path too long: {path[:80]!r}.")
        if content is not None and not isinstance(content, str):
            raise _failed(f"{path!r}: give the new content as text, or null to delete it.")
        if content is not None and "\x00" in content:
            raise _failed(f"{path!r}: only text files can be changed.")
        total += len(content or "")
        patch[clean] = content
    if total > MAX_PATCH_CHARS:
        raise _failed(f"The patch is too large ({total} characters, at most {MAX_PATCH_CHARS}).")
    return patch


def apply_patch_to_attempt(caller: Any, args: dict) -> dict:
    from ymer.factory.merge import tree_digest
    from ymer.factory.releases import current_files

    _page, project = _writable(caller, args["project_id"])
    replay = _replay(caller, "apply_patch_to_attempt", args)
    if replay is not None:
        return _mcp_json(replay, replayed=True)
    if project.stage not in ITERABLE:
        raise _failed("Approve the architecture and build the app before changing its files.")
    patch = _check_patch(args["files"])
    current = current_files(caller.scope.session, project.page_id)
    before = {path: current.get(path) for path in patch}
    changed = sorted(p for p, c in patch.items() if before[p] != c)
    if not changed:
        raise _failed("The patch changes nothing: every file already reads like that.")
    row, new = _record(
        caller,
        project,
        "apply_patch_to_attempt",
        args,
        kind="patch",
        summary=(args.get("summary") or "").strip()[:300]
        or f"Change {len(changed)} file{'s' if len(changed) != 1 else ''}",
        payload={
            "files": patch,
            "before": before,
            "base_digest": tree_digest(current),
            "summary": args.get("summary") or "",
        },
        result={"paths": changed},
    )
    return _mcp_json(row, replayed=not new)


def apply_patch(session: Any, project: FactoryProject, row: McpRequest) -> dict:
    """Merge an attempt's patch into the working files. Returns the changed and the
    conflicting paths; nothing is written when any path conflicts."""
    from ymer.factory.merge import merge
    from ymer.factory.releases import current_files

    patch = row.payload["files"]
    before = row.payload["before"]
    ours = current_files(session, project.page_id)
    base = dict(ours)
    for path, held in before.items():
        if held is None:
            base.pop(path, None)
        else:
            base[path] = held
    result = merge(base, ours, patch)
    if result.conflicts:
        return {"conflicts": result.conflicts, "changed": []}
    for path, content in result.changed.items():
        file = session.get(FactoryFile, (project.page_id, path))
        if content is None:
            if file is not None:
                session.delete(file)
        elif file is None:
            session.add(FactoryFile(factory_id=project.page_id, path=path, content=content))
        else:
            file.content, file.run_id = content, None
    session.flush()
    return {"conflicts": [], "changed": sorted(result.changed), "merged": result.combined}


# --- checks -----------------------------------------------------------------------------


def _active_run(session: Any, project: FactoryProject) -> FactoryRun | None:
    return session.scalars(
        select(FactoryRun)
        .where(
            FactoryRun.factory_id == project.page_id,
            FactoryRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    ).first()


def run_check(caller: Any, args: dict) -> dict:
    from flask import current_app

    from ymer.factory.ci import ACTIVE_CI, latest_ci, queue_ci
    from ymer.factory.releases import current_files
    from ymer.factory.runner import sandbox_for
    from ymer.models.factory import CiTrigger

    _page, project = _writable(caller, args["project_id"])
    replay = _replay(caller, "run_check", args)
    if replay is not None:
        return _mcp_json(replay, replayed=True)
    session = caller.scope.session
    # One decision at a time per project: a second call (another token, the same key)
    # waits here, then finds the first one's request instead of queueing more checks.
    session.execute(
        select(FactoryProject.page_id)
        .where(FactoryProject.page_id == project.page_id)
        .with_for_update()
    )
    replay = _replay(caller, "run_check", args)
    if replay is not None:
        return _mcp_json(replay, replayed=True)
    if project.stage not in ITERABLE:
        raise _failed("Approve the architecture and build the app before checking it.")
    if _active_run(session, project) is not None:
        raise _failed("A build is running. Its checks run when it has finished.")
    if not current_files(session, project.page_id):
        raise _failed("There are no files to check yet. Build the app first.")
    if sandbox_for(current_app) is None:
        raise _failed("Checks are turned off on this server.")
    latest = latest_ci(session, project.page_id)
    if latest is not None and latest.status in ACTIVE_CI:
        result = {"checks": latest.number, "already_running": True}
    else:
        ci = queue_ci(session, project, trigger=CiTrigger.MCP, user_id=caller.user.id)
        result = {"checks": ci.number, "already_running": False}
        caller.after_commit.append(("checks", ci.id))
    row, new = _record(
        caller,
        project,
        "run_check",
        args,
        kind="check",
        summary=f"Run checks #{result['checks']}",
        payload={},
        status="done",
        result=result,
    )
    return _mcp_json(row, replayed=not new)


# --- approvals --------------------------------------------------------------------------


def request_approval(caller: Any, args: dict) -> dict:
    _page, project = _writable(caller, args["project_id"])
    replay = _replay(caller, "request_approval", args)
    if replay is not None:
        return _mcp_json(replay, replayed=True)
    action = args["action"]
    number = args.get("release_number")
    if action == "deploy" and number is None:
        raise _failed("Say which release to deploy (release_number).")
    if action == "release" and number is not None:
        raise _failed("release_number is only for deploy approvals.")
    what = f"deploy release v{number}" if action == "deploy" else "release the working files"
    row, new = _record(
        caller,
        project,
        "request_approval",
        args,
        kind="approval",
        summary=f"Approve: {what}",
        payload={"action": action, "release_number": number, "reason": args["reason"]},
    )
    return _mcp_json(row, replayed=not new)


def get_request(caller: Any, args: dict) -> dict:
    from ymer.mcp import _project

    try:
        request_id = uuid.UUID(str(args["request_id"]))
    except ValueError as exc:
        raise _failed("Request not found.") from exc
    row = caller.scope.session.get(McpRequest, request_id)
    if (
        row is None
        or row.workspace_id != caller.token.workspace_id
        or row.user_id != caller.user.id
    ):
        raise _failed("Request not found.")
    _project(caller, row.factory_id)  # still readable through this token
    return _mcp_json(row)


# --- schemas ----------------------------------------------------------------------------

_KEY = {
    "type": "string",
    "pattern": KEY_PATTERN,
    "description": "A key you choose (8-64 of A-Z a-z 0-9 . _ : -), new for each request. "
    "Sending the same call again with the same key returns the first answer.",
}
_PROJECT_ID = {"type": "string", "description": "A project id from list_projects."}
_REASON = {"type": "string", "maxLength": MAX_REASON, "description": "Why, for the reviewer."}
_WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}

WRITE_TOOLS: dict[str, tuple[Any, dict]] = {
    "propose_task_update": (
        propose_task_update,
        {
            "description": "Ask to change a task's status or detail. A person applies or "
            "rejects it in Ymer; poll get_request for the answer.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": _PROJECT_ID,
                    "task_id": {"type": "string", "description": "A task id from list_tasks."},
                    "status": {"type": "string", "maxLength": 100},
                    "detail": {"type": "string", "maxLength": MAX_DETAIL},
                    "reason": _REASON,
                    "idempotency_key": _KEY,
                },
                "required": ["project_id", "task_id", "idempotency_key"],
                "additionalProperties": False,
            },
            "annotations": {**_WRITE, "idempotentHint": True},
        },
    ),
    "apply_patch_to_attempt": (
        apply_patch_to_attempt,
        {
            "description": "Hand in file changes as an attempt, kept apart from the "
            "project's working files. A person reviews it; applying merges it in, and "
            "edits that overlap newer changes are refused as conflicts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": _PROJECT_ID,
                    "files": {
                        "type": "object",
                        "maxProperties": MAX_PATCH_FILES,
                        "additionalProperties": {"type": ["string", "null"]},
                        "description": "Relative path -> the file's whole new text, or "
                        "null to delete it.",
                    },
                    "summary": {"type": "string", "maxLength": 300},
                    "idempotency_key": _KEY,
                },
                "required": ["project_id", "files", "idempotency_key"],
                "additionalProperties": False,
            },
            "annotations": {**_WRITE, "idempotentHint": True},
        },
    ),
    "run_check": (
        run_check,
        {
            "description": "Run the project's checks (lint, build, test, smoke) on its "
            "working files in Ymer's sandbox. Answers the running checks when some are "
            "already running.",
            "inputSchema": {
                "type": "object",
                "properties": {"project_id": _PROJECT_ID, "idempotency_key": _KEY},
                "required": ["project_id", "idempotency_key"],
                "additionalProperties": False,
            },
            "annotations": {**_WRITE, "idempotentHint": True},
        },
    ),
    "request_approval": (
        request_approval,
        {
            "description": "Ask a person to approve releasing the working files or "
            "deploying a release. No tool releases or deploys: after a yes, the person "
            "does it in Ymer.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": _PROJECT_ID,
                    "action": {"type": "string", "enum": list(APPROVAL_ACTIONS)},
                    "release_number": {"type": "integer", "minimum": 1},
                    "reason": {**_REASON, "minLength": 1},
                    "idempotency_key": _KEY,
                },
                "required": ["project_id", "action", "reason", "idempotency_key"],
                "additionalProperties": False,
            },
            "annotations": {**_WRITE, "idempotentHint": True},
        },
    ),
}

READ_TOOLS: dict[str, tuple[Any, dict]] = {
    "get_request": (
        get_request,
        {
            "description": "How a request you made stands: pending, applied, rejected, "
            "failed or done, with the reviewer's note.",
            "inputSchema": {
                "type": "object",
                "properties": {"request_id": {"type": "string"}},
                "required": ["request_id"],
                "additionalProperties": False,
            },
        },
    ),
}


# --- argument checking ------------------------------------------------------------------

_TYPES = {
    "string": str,
    "object": dict,
    "boolean": bool,
    "array": list,
    "null": type(None),
}


def _type_ok(value: Any, kind: str) -> bool:
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    return isinstance(value, _TYPES[kind])


def check_args(schema: dict, args: dict) -> str | None:
    """The first way ``args`` breaks ``schema`` (the JSON Schema subset the tools use),
    or None. Unknown and missing properties are checked by the caller."""
    try:
        json.dumps(args, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError):
        return "arguments must be valid UTF-8 text"
    for key, value in args.items():
        spec = schema["properties"].get(key, {})
        kinds = spec.get("type")
        if kinds is None:
            continue
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if not any(_type_ok(value, k) for k in kinds):
            return f"{key} must be {' or '.join(kinds)}"
        if isinstance(value, str):
            if len(value) > spec.get("maxLength", 1_000_000):
                return f"{key} is too long (at most {spec['maxLength']} characters)"
            if len(value) < spec.get("minLength", 0):
                return f"{key} is too short"
            if "pattern" in spec and not re.fullmatch(spec["pattern"].strip("^$"), value):
                return f"{key} does not match {spec['pattern']}"
        if "enum" in spec and value not in spec["enum"]:
            return f"{key} must be one of {spec['enum']}"
        if isinstance(value, int) and "minimum" in spec and value < spec["minimum"]:
            return f"{key} must be at least {spec['minimum']}"
        if isinstance(value, dict) and len(value) > spec.get("maxProperties", 1_000_000):
            return f"{key} has too many entries (at most {spec['maxProperties']})"
        inner = spec.get("additionalProperties")
        if isinstance(value, dict) and isinstance(inner, dict) and "type" in inner:
            kinds = inner["type"] if isinstance(inner["type"], list) else [inner["type"]]
            for name, item in value.items():
                if not any(_type_ok(item, k) for k in kinds):
                    return f"{key}[{name!r}] must be {' or '.join(kinds)}"
    return None
