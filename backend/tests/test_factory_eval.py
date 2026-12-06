"""The Factory eval: the sample ideas, the scoring, and a full run against the baseline."""

import json
from pathlib import Path

import pytest

from ymer.db import db_session
from ymer.factory import runner
from ymer.factory.evals import (
    compare,
    ideas_digest,
    load_ideas,
    markdown_report,
    parse_idea,
    run_eval,
    summarize,
)
from ymer.factory.sandbox import ExecResult
from ymer.factory.sandbox.fake import FakeSandbox
from ymer.factory.stacks import STACKS
from ymer.models import AuditEvent, User, Workspace

BASELINE = Path(__file__).resolve().parent.parent / "evals" / "baselines" / "fake.json"

# --- the ideas ----------------------------------------------------------------------------


def test_every_stack_has_at_least_two_ideas():
    ideas = load_ideas()
    assert len(ideas) >= 10
    for stack in STACKS:
        assert sum(i.stack == stack for i in ideas) >= 2, stack
    for idea in ideas:
        assert idea.stack in STACKS
        assert idea.title and "## Features" in idea.text
        assert not idea.text.startswith("---")


def test_parse_idea_needs_front_matter():
    idea = parse_idea("---\nid: x\nstack: node-cli\n---\n# Title\n\nBody\n")
    assert (idea.id, idea.stack, idea.title) == ("x", "node-cli", "Title")
    with pytest.raises(ValueError, match="needs stack"):
        parse_idea("---\nid: x\n---\n# T\n")
    with pytest.raises(ValueError, match="not closed"):
        parse_idea("---\nid: x\nstack: y\n# T\n")


def test_load_ideas_filters_and_rejects_unknown_ids():
    assert [i.id for i in load_ideas(only=["changelog"])] == ["changelog"]
    with pytest.raises(ValueError, match="nope"):
        load_ideas(only=["nope"])


def test_the_digest_sees_any_change_to_the_set():
    ideas = load_ideas()
    same = ideas_digest(list(reversed(ideas)))
    assert ideas_digest(ideas) == same
    changed = [*ideas[:-1], parse_idea(f"---\nid: {ideas[-1].id}\nstack: static-web\n---\n# X\n")]
    assert ideas_digest(changed) != same
    assert ideas_digest(ideas[:-1]) != same


# --- scoring --------------------------------------------------------------------------------


def _result(id, passed=True, outcome=None, stack="static-web", tokens=100, seconds=1.0):
    return {
        "id": id,
        "title": id,
        "expected_stack": "static-web",
        "stack": stack,
        "stack_match": stack == "static-web" if stack else None,
        "outcome": "passed" if passed else outcome,
        "reason": None if passed else "it broke",
        "passed": passed,
        "tokens": tokens,
        "simulated": False,
        "seconds": {"total": seconds},
        "tasks_done": 1,
        "tasks_total": 1,
        "builds": 1,
    }


def _report(results, digest="d"):
    return {
        "ideas_digest": digest,
        "started_at": "2026-12-06T00:00:00+00:00",
        "commit": None,
        "config": {"ai_provider": "fake", "ai_model": "fake", "sandbox": "fake", "auto_fix": False},
        "summary": summarize(results),
        "results": results,
    }


def test_summary_counts_failures_by_stage_and_stack_choice():
    s = summarize(
        [
            _result("a"),
            _result("b", passed=False, outcome="checks", stack="python-cli"),
            _result("c", passed=False, outcome="brief", stack=None, tokens=0, seconds=3.0),
        ],
        usd_per_mtok=10.0,
    )
    assert (s["ideas"], s["passed"], s["success_rate"]) == (3, 1, 0.333)
    assert s["failed_at"] == {"checks": 1, "brief": 1}
    assert s["stack_accuracy"] == 0.5  # c never got as far as picking a stack
    assert s["tokens"] == 200 and s["tokens_per_success"] == 200
    assert s["usd_estimate"] == 0.002
    assert s["seconds_median"] == 1.0 and s["seconds_p90"] == 3.0


def test_compare_finds_regressions():
    base = _report([_result("a"), _result("b"), _result("c", passed=False, outcome="build")])
    assert compare(base, base) == []
    # c now passing and nothing else moving is an improvement, not a regression.
    better = _report([_result("a"), _result("b"), _result("c")])
    assert compare(better, base) == []
    worse = _report([_result("a"), _result("b", passed=False, outcome="checks"), _result("c")])
    problems = compare(worse, base)
    assert any(p.startswith("b passed in the baseline") for p in problems)
    worse_rate = _report(
        [
            _result("a"),
            _result("b", passed=False, outcome="checks"),
            _result("c", passed=False, outcome="build"),
        ]
    )
    assert any("Success rate fell" in p for p in compare(worse_rate, base))
    # A tolerance is for noisy real models: a single idea flipping is then not a failure.
    assert compare(worse_rate, base, tolerance=0.34) == []
    assert "Within tolerance: b passed" in markdown_report(worse_rate, base, tolerance=0.34)
    other = _report(base["results"], digest="other")
    assert "idea set changed" in compare(other, base)[0]
    text = markdown_report(worse, base)
    assert "Regression: b passed in the baseline" in text and "| b | static-web" in text


# --- a full run ---------------------------------------------------------------------------


def _same_outcomes(report: dict) -> list[tuple]:
    return [
        (r["id"], r["outcome"], r["stack"], r["tasks_done"], r["tasks_total"], r["tokens"])
        for r in report["results"]
    ]


@pytest.mark.db
def test_the_fake_eval_matches_the_baseline(app, db):
    report = run_eval(app, load_ideas())
    baseline = json.loads(BASELINE.read_text("utf-8"))
    assert report["ideas_digest"] == baseline["ideas_digest"], (
        "The ideas changed: record a new baseline (see DEVELOPMENT.md, Factory eval)."
    )
    assert compare(report, baseline) == []
    # The fake model and sandbox are deterministic, so everything but timing repeats.
    assert _same_outcomes(report) == _same_outcomes(baseline)
    assert report["summary"]["success_rate"] == 1.0
    assert report["summary"]["simulated_checks"] == len(report["results"])
    # Nothing is left behind.
    assert db_session.query(Workspace).filter(Workspace.name.like("Factory eval %")).count() == 0
    assert db_session.query(User).filter(User.email.like("factory-eval-%")).count() == 0
    assert db_session.query(AuditEvent).filter(AuditEvent.action == "factory.build").count() == 0


@pytest.mark.db
def test_failed_checks_are_recorded_as_failures(app, db, monkeypatch):
    real = FakeSandbox.run

    def failing_tests(self, files, command, *, image, timeout):
        if ".ymer-ci/test.sh" in command:
            return ExecResult(1, "1 failed: test_total_is_right")
        return real(self, files, command, image=image, timeout=timeout)

    monkeypatch.setattr(FakeSandbox, "run", failing_tests)
    report = run_eval(app, load_ideas(only=["folder-tidy"]))
    (r,) = report["results"]
    assert not r["passed"] and r["outcome"] == "checks"
    assert r["build_status"] == "passed" and r["checks_status"] == "failed"
    assert r["failed_steps"] == ["test"] and r["builds"] == 1
    assert report["summary"]["failed_at"] == {"checks": 1}


@pytest.mark.db
def test_auto_fix_builds_are_counted(app, db, monkeypatch):
    real = FakeSandbox.run

    def failing_tests(self, files, command, *, image, timeout):
        if ".ymer-ci/test.sh" in command:
            return ExecResult(1, "1 failed")
        return real(self, files, command, image=image, timeout=timeout)

    monkeypatch.setattr(FakeSandbox, "run", failing_tests)
    report = run_eval(app, load_ideas(only=["changelog"]), auto_fix=True)
    (r,) = report["results"]
    assert r["outcome"] == "checks"
    max_fixes = report["config"]["max_auto_fixes"]
    assert r["builds"] == 1 + max_fixes


@pytest.mark.db
def test_a_crash_is_a_result_not_the_end(app, db, monkeypatch):
    def crash(_app, _run_id):
        raise RuntimeError("worker died")

    monkeypatch.setattr(runner, "run_now", crash)
    report = run_eval(app, load_ideas(only=["bill-splitter", "changelog"]))
    assert [r["outcome"] for r in report["results"]] == ["build", "build"]
    assert all("worker died" in r["reason"] for r in report["results"])
    assert report["summary"]["success_rate"] == 0.0
