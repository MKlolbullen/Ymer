"""The Factory evaluation: a fixed set of sample ideas, built end to end and scored.

Each idea in ``ideas/`` is a short, synthetic customer spec (no real customer data) with
the stack a good architect would pick for it. :func:`run_eval` takes every idea through
the same API a person uses: a spec page, a factory page, the brief, the architecture, the
build and its checks. It records how far each idea got and why it stopped, so a change to
the Factory (a prompt, a model, a stack, the agent loop) can be measured against a stored
baseline instead of judged by eye.

What counts as a success: the build passed every task and the checks (lint, build, test,
smoke) passed on its files, so the release gate would let the app be released. Questions
the brief asks are dismissed, as a person in a hurry would, so the run never waits.

The run uses whatever AI provider and sandbox the app is configured with. With the fake
provider and the fake sandbox it is deterministic and free, which is what PR CI runs;
with a real model and Docker (or Modal) it measures the real success rate, latency and
token use. Everything it creates lives in a throwaway workspace that is deleted at the
end unless ``keep`` is set.
"""

from __future__ import annotations

import hashlib
import secrets
import statistics
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from flask import Flask

IDEAS_DIR = Path(__file__).parent / "ideas"
REPORT_VERSION = 1

# Where an idea can stop, in pipeline order. "passed" means it went all the way.
STAGES = ("setup", "brief", "architecture", "plan", "build", "checks", "passed")


# --- the ideas ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Idea:
    id: str
    title: str
    stack: str  # the stack a good architect would pick
    text: str  # the spec, as Markdown (front matter removed)
    file: str


def parse_idea(text: str, file: str = "<text>") -> Idea:
    """An idea file: ``---`` front matter with ``id`` and ``stack``, then Markdown whose
    first ``# `` heading is the title."""
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---\n"):
        head, sep, body = text[4:].partition("\n---\n")
        if not sep:
            raise ValueError(f"{file}: front matter is not closed with ---")
        for line in head.splitlines():
            if line.strip():
                key, _, value = line.partition(":")
                meta[key.strip()] = value.strip()
    for key in ("id", "stack"):
        if not meta.get(key):
            raise ValueError(f"{file}: front matter needs {key}:")
    title = next(
        (line[2:].strip() for line in body.splitlines() if line.startswith("# ")), meta["id"]
    )
    return Idea(
        id=meta["id"], title=title, stack=meta["stack"], text=body.strip() + "\n", file=file
    )


def load_ideas(directory: Path | None = None, only: list[str] | None = None) -> list[Idea]:
    directory = directory or IDEAS_DIR
    ideas = [parse_idea(p.read_text("utf-8"), p.name) for p in sorted(directory.glob("*.md"))]
    ids = [i.id for i in ideas]
    if len(set(ids)) != len(ids):
        raise ValueError("Two ideas share an id.")
    if only:
        unknown = sorted(set(only) - set(ids))
        if unknown:
            raise ValueError(f"No idea with id {', '.join(unknown)}.")
        ideas = [i for i in ideas if i.id in only]
    return ideas


def ideas_digest(ideas: list[Idea]) -> str:
    """Identifies the exact idea set, so reports on different sets are not compared."""
    h = hashlib.sha256()
    for idea in sorted(ideas, key=lambda i: i.id):
        for part in (idea.id, idea.stack, idea.text):
            h.update(part.encode())
            h.update(b"\0")
    return h.hexdigest()


# --- one idea's result ------------------------------------------------------------------


@dataclass
class IdeaResult:
    id: str
    title: str
    expected_stack: str
    stack: str | None = None
    # The furthest stage reached: "passed" or the stage that failed.
    outcome: str = "setup"
    reason: str | None = None
    questions: int = 0
    tasks_total: int = 0
    tasks_done: int = 0
    builds: int = 0  # the first build plus any auto-fix builds
    build_status: str | None = None
    checks_status: str | None = None
    failed_steps: list[str] = field(default_factory=list)
    simulated: bool = False
    tokens: int = 0
    agent_steps: int = 0
    seconds: dict[str, float] = field(default_factory=dict)
    # Skills the build agent loaded and connector calls it made, over all its builds.
    skills_used: list[str] = field(default_factory=list)
    connector_calls: int = 0

    @property
    def passed(self) -> bool:
        return self.outcome == "passed"

    def to_json(self) -> dict:
        data = asdict(self)
        data["passed"] = self.passed
        data["stack_match"] = self.stack == self.expected_stack if self.stack else None
        data["seconds"]["total"] = round(sum(self.seconds.values()), 3)
        return data


class _Stop(Exception):
    def __init__(self, stage: str, reason: str) -> None:
        super().__init__(reason)
        self.stage, self.reason = stage, reason


def _message(resp) -> str:
    data = resp.get_json(silent=True) or {}
    return str(data.get("message") or data.get("error") or f"HTTP {resp.status_code}")[:500]


class _Client:
    """The Flask test client with the eval user's headers and a timer per stage."""

    def __init__(self, app: Flask, user_id: uuid.UUID, result: IdeaResult) -> None:
        self.app, self.user_id, self.result = app, user_id, result
        self.http = app.test_client()
        self.stage = "setup"

    def headers(self) -> dict[str, str]:
        # A fresh token per call: a real build can outlast an access token.
        from ymer.auth import issue_token_pair
        from ymer.db import db_session
        from ymer.models import User

        with self.app.app_context():
            user = db_session.get(User, self.user_id)
            token = issue_token_pair(user.id, user.token_version)["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def call(self, stage: str, method: str, url: str, ok: tuple[int, ...], **kw) -> dict:
        self.stage = stage  # so a crash inside the request is put down to this stage
        started = time.monotonic()
        resp = self.http.open(url, method=method, headers=self.headers(), **kw)
        took = time.monotonic() - started
        self.result.seconds[stage] = round(self.result.seconds.get(stage, 0.0) + took, 3)
        if resp.status_code not in ok:
            raise _Stop(stage, _message(resp))
        return resp.get_json(silent=True) or {}


def _run_idea(
    app: Flask,
    idea: Idea,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    auto_fix: bool,
    models: dict[str, str] | None = None,
    skills: list[str] | None = None,
) -> IdeaResult:
    from ymer.app import settings_for
    from ymer.db import db_session
    from ymer.factory.runner import _claim_run, _lease, run_now
    from ymer.importing.markdown import markdown_to_state, prepare

    result = IdeaResult(id=idea.id, title=idea.title, expected_stack=idea.stack)
    c = _Client(app, user_id, result)
    base = f"/api/workspaces/{workspace_id}"
    try:
        # The customer's notes, as a document page.
        spec = c.call(
            "setup", "POST", f"{base}/pages", (201,), json={"type": "document", "title": idea.title}
        )["page"]
        state = markdown_to_state(prepare(idea.text).text).state
        secret = {"X-Ymer-Collab-Secret": settings_for(app).collab_secret}
        resp = c.http.put(f"/internal/collab/documents/{spec['id']}", data=state, headers=secret)
        if resp.status_code != 204:
            raise _Stop("setup", f"Could not store the spec: {_message(resp)}")
        factory = c.call(
            "setup",
            "POST",
            f"{base}/pages",
            (201,),
            json={"type": "factory", "title": f"{idea.title} (eval)"},
        )["page"]
        url = f"{base}/factories/{factory['id']}"
        c.call("setup", "PUT", f"{url}/sources", (200,), json={"page_ids": [spec["id"]]})
        if models:
            c.call("setup", "PUT", f"{url}/ai-models", (200,), json=models)
        if skills is not None:
            c.call("setup", "PUT", f"{url}/agent-tools", (200,), json={"skills": skills})

        # F1: the brief. Every question is dismissed, as someone in a hurry would.
        data = c.call("brief", "POST", f"{url}/brief", (200, 201))["factory"]
        result.questions = len([q for q in data.get("questions", []) if q["status"] == "open"])
        for q in data.get("questions", []):
            if q["status"] == "open":
                c.call(
                    "brief",
                    "PATCH",
                    f"{url}/questions/{q['id']}",
                    (200,),
                    json={"status": "dismissed"},
                )
        c.call("brief", "POST", f"{url}/approve", (200,))

        # F2: the architecture, with the stack left to the Factory.
        data = c.call("architecture", "POST", f"{url}/architecture", (201,), json={})["factory"]
        result.stack = data.get("stack")
        result.tasks_total = (data.get("tasks") or {}).get("count") or 0
        c.call("plan", "POST", f"{url}/approve-plan", (200,))
        if auto_fix:
            c.call("plan", "PUT", f"{url}/checks/settings", (200,), json={"auto_fix": True})

        # F3: the build, here in this thread, then its checks and any fix builds.
        run = c.call("build", "POST", f"{url}/runs", (202,))["run"]
        started = time.monotonic()
        with app.app_context():
            claimed = _claim_run(db_session, uuid.UUID(run["id"]), _lease(app))
            db_session.remove()
        if not claimed:
            raise _Stop("build", "Another worker took the build; stop factory workers first.")
        c.stage = "build"
        run_now(app, uuid.UUID(run["id"]))
        # run_now also ran the checks; their time is counted per step below.
        build_and_checks = time.monotonic() - started

        runs = c.call("build", "GET", f"{url}/runs", (200,))["runs"]
        result.builds = len(runs)
        result.tokens = sum(r["tokens"] for r in runs)
        result.agent_steps = sum(r["steps"] for r in runs)
        for r in runs:
            agent = r.get("agent") or {}
            result.skills_used += [
                s for s in agent.get("skills_used", []) if s not in result.skills_used
            ]
            result.connector_calls += agent.get("connector_calls", 0)
        last = runs[0]  # newest first
        result.build_status = last["status"]
        result.tasks_done = last["tasks_done"]
        result.tasks_total = last["tasks_total"] or result.tasks_total

        checks = c.call("checks", "GET", f"{url}/checks", (200,))["checks"]["latest"]
        if checks is not None:
            result.checks_status = checks["status"]
            result.simulated = bool(checks["simulated"])
            result.failed_steps = [s["key"] for s in checks["steps"] if s["status"] == "failed"]
            for s in checks["steps"]:
                result.seconds[f"check_{s['key']}"] = float(s.get("seconds") or 0)
            build_and_checks -= sum(float(s.get("seconds") or 0) for s in checks["steps"])
        result.seconds["build"] = round(
            result.seconds.get("build", 0.0) + max(0.0, build_and_checks), 3
        )
        if last["status"] != "passed":
            raise _Stop("build", last.get("error") or last.get("summary") or last["status"])
        if checks is None:
            raise _Stop("checks", "The checks did not run after the build.")
        if checks["status"] != "passed":
            raise _Stop("checks", checks.get("summary") or f"Checks {checks['status']}.")
        result.outcome = "passed"
    except _Stop as stop:
        result.outcome, result.reason = stop.stage, stop.reason
    except Exception as exc:  # a crash is a result too, not the end of the eval
        result.reason = f"{type(exc).__name__}: {exc}"[:500]
        result.outcome = c.stage
    return result


# --- the whole run ----------------------------------------------------------------------


def _git_commit() -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return round(ordered[k], 3)


def summarize(results: list[dict], usd_per_mtok: float | None = None) -> dict:
    n = len(results)
    passed = [r for r in results if r["passed"]]
    totals = [r["seconds"]["total"] for r in results]
    tokens = sum(r["tokens"] for r in results)
    by_stack: dict[str, dict[str, int]] = {}
    for r in results:
        s = by_stack.setdefault(r["expected_stack"], {"ideas": 0, "passed": 0})
        s["ideas"] += 1
        s["passed"] += int(r["passed"])
    failed_at: dict[str, int] = {}
    for r in results:
        if not r["passed"]:
            failed_at[r["outcome"]] = failed_at.get(r["outcome"], 0) + 1
    picked = [r for r in results if r["stack"]]
    return {
        "ideas": n,
        "passed": len(passed),
        "success_rate": round(len(passed) / n, 3) if n else None,
        "failed_at": failed_at,
        "by_stack": by_stack,
        "stack_accuracy": (
            round(sum(r["stack_match"] for r in picked) / len(picked), 3) if picked else None
        ),
        "seconds_median": round(statistics.median(totals), 3) if totals else None,
        "seconds_p90": _percentile(totals, 90),
        "tokens": tokens,
        "tokens_per_success": round(tokens / len(passed)) if passed else None,
        "usd_estimate": round(tokens / 1_000_000 * usd_per_mtok, 4)
        if usd_per_mtok is not None
        else None,
        "simulated_checks": sum(r["simulated"] for r in results),
    }


def run_eval(
    app: Flask,
    ideas: list[Idea],
    *,
    auto_fix: bool = False,
    keep: bool = False,
    usd_per_mtok: float | None = None,
    progress: Callable[[dict], None] | None = None,
    models: dict[str, str] | None = None,
    skills: list[str] | None = None,
) -> dict:
    """Run every idea and return the report (see :func:`summarize` for the totals).

    ``models`` picks catalog models per role (``{"plan": id, "build": id}``, see
    ``ymer.ai.catalog``), so the same ideas can be run on several providers and the
    reports compared with :func:`comparison_markdown`. ``skills`` limits the skills the
    builds get (``[]`` for none); None leaves the server's defaults."""
    from ymer.app import settings_for
    from ymer.auth import hash_password
    from ymer.db import db_session
    from ymer.models import AuditEvent, Role, User, Workspace, WorkspaceMember

    settings = settings_for(app)
    started_at = datetime.now(UTC)
    tag = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(
            email=f"factory-eval-{tag}@eval.invalid",
            password_hash=hash_password(secrets.token_urlsafe(32)),
            display_name="Factory eval",
        )
        db_session.add(user)
        db_session.flush()
        # No monthly token limit: every idea gets the same per-build caps, so the ideas
        # built first cannot use up the budget of the ones built last.
        workspace = Workspace(
            name=f"Factory eval {tag}", created_by_id=user.id, factory_monthly_tokens=0
        )
        workspace.members.append(WorkspaceMember(user_id=user.id, role=Role.OWNER))
        db_session.add(workspace)
        db_session.commit()
        user_id, workspace_id = user.id, workspace.id
        db_session.remove()

    results: list[dict] = []
    try:
        for idea in ideas:
            one = _run_idea(app, idea, workspace_id, user_id, auto_fix, models, skills).to_json()
            results.append(one)
            if progress:
                progress(one)
    finally:
        if not keep:
            with app.app_context():
                # The audit log keeps no link to the workspace, so its rows go by hand.
                db_session.query(AuditEvent).filter(
                    AuditEvent.workspace_id == workspace_id
                ).delete()
                db_session.commit()
                for model, key in ((Workspace, workspace_id), (User, user_id)):
                    row = db_session.get(model, key)
                    if row is not None:
                        db_session.delete(row)
                        db_session.commit()
                db_session.remove()

    return {
        "version": REPORT_VERSION,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": _git_commit(),
        "ideas_digest": ideas_digest(ideas),
        "config": {
            **_model_config(settings, models or {}),
            "sandbox": settings.factory_sandbox,
            "auto_fix": auto_fix,
            "max_auto_fixes": settings.factory_ci_max_auto_fixes if auto_fix else 0,
            "skills": skills
            if skills is not None
            else ("default" if settings.factory_skills else []),
        },
        "workspace_kept": str(workspace_id) if keep else None,
        "summary": summarize(results, usd_per_mtok),
        "results": results,
    }


def _model_config(settings, models: dict[str, str]) -> dict:
    """Which provider and model planned and built: the catalog entry, or the default."""
    from ymer.ai.catalog import DEFAULT_ID, find

    default = {
        "provider": settings.ai_provider,
        "model": settings.ai_model if settings.ai_provider != "fake" else "fake",
    }

    def describe(role: str) -> dict:
        choice = models.get(role)
        entry = find(settings, choice) if choice and choice != DEFAULT_ID else None
        if entry is None:
            return {"id": DEFAULT_ID, **default}
        return {"id": entry.id, "provider": entry.provider, "model": entry.model}

    build, plan = describe("build"), describe("plan")
    return {
        # Kept for older reports and tools: the build model, which uses most tokens.
        "ai_provider": build["provider"],
        "ai_model": build["model"],
        "models": {"plan": plan, "build": build},
    }


# --- comparing and reporting ------------------------------------------------------------


def model_label(report: dict) -> str:
    cfg = report["config"]
    models = cfg.get("models")
    if not models:
        return f"{cfg['ai_provider']} / {cfg['ai_model']}"
    build = f"{models['build']['provider']} / {models['build']['model']}"
    plan = f"{models['plan']['provider']} / {models['plan']['model']}"
    return build if plan == build else f"{build} (planned by {plan})"


def comparison_markdown(reports: list[dict]) -> str:
    """Reports of the same ideas on different models, side by side.

    Each idea is a single try, so a difference of one or two ideas out of ten is within
    run-to-run noise; the table says how many ideas each rate rests on."""
    digests = {r.get("ideas_digest") for r in reports}
    lines = ["# Factory eval: models compared", ""]
    if len(digests) > 1:
        lines += ["Warning: these reports ran different idea sets, so they do not compare.", ""]
    lines += [
        "| Model | Sandbox | Success | Stack picked | Median s | Build tokens | "
        "Tokens per success | Cost | When |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in reports:
        s = r["summary"]
        cost = f"${s['usd_estimate']}" if s.get("usd_estimate") is not None else "-"
        per = f"{s['tokens_per_success']:,}" if s.get("tokens_per_success") else "-"
        lines.append(
            f"| {model_label(r)} | {r['config']['sandbox']} | "
            f"{s['passed']}/{s['ideas']} ({_pct(s['success_rate'])}) | "
            f"{_pct(s['stack_accuracy'])} | {s['seconds_median']} | {s['tokens']:,} | "
            f"{per} | {cost} | {r['started_at'][:10]} |"
        )
    ids = [res["id"] for res in reports[0]["results"]] if reports else []
    if ids and len(digests) == 1:
        lines += [
            "",
            "| Idea | " + " | ".join(model_label(r) for r in reports) + " |",
            "|---|" + "---|" * len(reports),
        ]
        for idea in ids:
            cells = []
            for r in reports:
                res = next((x for x in r["results"] if x["id"] == idea), None)
                cells.append(
                    "-"
                    if res is None
                    else ("passed" if res["passed"] else f"failed at {res['outcome']}")
                )
            lines.append(f"| {idea} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def newly_failing(report: dict, baseline: dict) -> list[str]:
    """Ideas that passed in ``baseline`` and fail in ``report``, with why."""
    old = {r["id"]: r for r in baseline["results"]}
    return [
        f"{r['id']} passed in the baseline and now stops at {r['outcome']}: "
        f"{r['reason'] or 'no reason given'}"
        for r in report["results"]
        if old.get(r["id"], {}).get("passed") and not r["passed"]
    ]


def compare(report: dict, baseline: dict, *, tolerance: float = 0.0) -> list[str]:
    """Regressions of ``report`` against ``baseline``. Empty means no regression.

    With no ``tolerance`` (the default, right for the deterministic fake run) any idea
    that passed before and fails now is a regression. With a tolerance (for real models,
    whose results vary run to run) only a success rate more than ``tolerance`` below the
    baseline's is; ideas that flipped are still listed by :func:`markdown_report`.
    Reports on a different idea set are not compared."""
    problems: list[str] = []
    if report.get("ideas_digest") != baseline.get("ideas_digest"):
        return [
            "The idea set changed since the baseline, so the two cannot be compared. "
            "Record a new baseline."
        ]
    now, before = report["summary"]["success_rate"], baseline["summary"]["success_rate"]
    if now is not None and before is not None and now + tolerance < before:
        problems.append(f"Success rate fell from {before:.0%} to {now:.0%}.")
    if not tolerance:
        problems += newly_failing(report, baseline)
    return problems


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def markdown_report(report: dict, baseline: dict | None = None, *, tolerance: float = 0.0) -> str:
    s, cfg = report["summary"], report["config"]
    lines = [
        "# Factory eval",
        "",
        f"- When: {report['started_at']} (commit {(report.get('commit') or 'unknown')[:12]})",
        f"- Model: {model_label(report)}; sandbox: {cfg['sandbox']}; "
        f"auto-fix: {'on' if cfg['auto_fix'] else 'off'}",
        f"- Ideas: {s['ideas']} (set {report['ideas_digest'][:12]})",
        "",
        f"**Success rate: {s['passed']}/{s['ideas']} ({_pct(s['success_rate'])})**",
        "",
        f"- Stack picked as expected: {_pct(s['stack_accuracy'])}",
        f"- Time per idea: median {s['seconds_median']}s, p90 {s['seconds_p90']}s",
        f"- Build tokens: {s['tokens']:,} in all"
        + (f", {s['tokens_per_success']:,} per success" if s["tokens_per_success"] else "")
        + (f", about ${s['usd_estimate']}" if s["usd_estimate"] is not None else ""),
    ]
    if s["simulated_checks"]:
        lines.append(
            f"- {s['simulated_checks']} idea(s) ran in the demo sandbox: checks were "
            "syntax-checked, not run."
        )
    if s["failed_at"]:
        lines.append(
            "- Failures by stage: "
            + ", ".join(f"{k} {v}" for k, v in sorted(s["failed_at"].items()))
        )
    if baseline is not None:
        b = baseline["summary"]
        lines += [
            "",
            f"Baseline: {b['passed']}/{b['ideas']} ({_pct(b['success_rate'])}) "
            f"from {baseline['started_at']}.",
        ]
        problems = compare(report, baseline, tolerance=tolerance)
        lines += [f"- Regression: {p}" for p in problems] or ["- No regressions."]
        if report.get("ideas_digest") == baseline.get("ideas_digest"):
            lines += [
                f"- Within tolerance: {p}"
                for p in newly_failing(report, baseline)
                if p not in problems
            ]
    lines += [
        "",
        "| Idea | Expected stack | Picked | Result | Tasks | Builds | Tokens | Seconds | Why |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        why = (r["reason"] or "").replace("|", "/").replace("\n", " ")[:120]
        lines.append(
            f"| {r['id']} | {r['expected_stack']} | {r['stack'] or '-'} | "
            f"{'passed' if r['passed'] else 'failed at ' + r['outcome']} | "
            f"{r['tasks_done']}/{r['tasks_total']} | {r['builds']} | {r['tokens']:,} | "
            f"{r['seconds']['total']} | {why} |"
        )
    return "\n".join(lines) + "\n"
