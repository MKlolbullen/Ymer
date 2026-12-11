"""The worker commands (``flask ai-worker``, ``flask factory-worker``): their loops
outlive an error, they stay up when their feature is off, and they report alive while
a long job runs. The duties themselves are stubbed here; they have tests of their own."""

import threading
import time
from collections import Counter

import pytest
from sqlalchemy.exc import OperationalError

from ymer import cli, mail, observability
from ymer.ai import AiServices
from ymer.ai import indexing as indexing_mod
from ymer.factory import runner


class _Stop(Exception):
    """Ends a worker's main loop, which nothing else does."""


def _run(app, monkeypatch, args: list[str], until: threading.Event, wait: float = 10.0):
    """Invoke a worker command. Its main loop ends the first time it would sleep, once
    ``until`` is set (or ``wait`` seconds passed)."""

    def sleep(_seconds):
        until.wait(wait)
        raise _Stop

    monkeypatch.setattr(time, "sleep", sleep)
    return app.test_cli_runner().invoke(args=args)


@pytest.fixture
def beats(monkeypatch):
    """Which workers reported alive, in order (instead of writing to Redis)."""
    seen: list[str] = []
    monkeypatch.setattr(cli, "heartbeat", seen.append)
    monkeypatch.setattr(observability, "heartbeat", seen.append)
    return seen


@pytest.fixture
def duties(monkeypatch, beats):
    """The factory-worker's duties, counted and with nothing to do."""
    calls: Counter[str] = Counter()

    def duty(name):
        def call(*_args, **_kwargs):
            calls[name] += 1
            return False

        return call

    monkeypatch.setattr(runner, "work_once", duty("builds"))
    monkeypatch.setattr(runner, "work_previews_once", duty("previews"))
    monkeypatch.setattr(runner, "work_deploys_once", duty("deploys"))
    monkeypatch.setattr(mail, "deliver_due", duty("mail"))
    return calls


def _all_ended(prefixes: tuple[str, ...]) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not any(t.name.startswith(prefixes) for t in threading.enumerate()):
            return True
        threading.Event().wait(0.01)
    return False


def test_the_preview_loop_goes_on_after_a_database_error(app, monkeypatch, duties):
    again = threading.Event()
    calls = []

    def previews(_app):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))
        again.set()
        return False

    monkeypatch.setattr(runner, "work_previews_once", previews)
    result = _run(app, monkeypatch, ["factory-worker", "--interval", "0.01"], again)
    assert isinstance(result.exception, _Stop), result.output
    assert again.is_set()  # the thread was still there for a second round
    # The loops end with the command, so none is left running into the next test.
    assert _all_ended(("factory-", "ymer-mail"))


def test_factory_worker_keeps_its_other_duties_when_builds_are_off(app, monkeypatch, duties, beats):
    app.extensions["ymer_settings"].factory_sandbox = "off"
    app.extensions.pop("ymer_factory_sandbox", None)
    app.extensions.pop("ymer_factory_apphost", None)
    mailed = threading.Event()

    def deliver(*_args, **_kwargs):
        duties["mail"] += 1
        if duties["previews"] and duties["deploys"]:
            mailed.set()
        return 0

    monkeypatch.setattr(mail, "deliver_due", deliver)
    result = _run(app, monkeypatch, ["factory-worker", "--interval", "0.01"], mailed)
    # It neither exits (the bundle would restart it for ever) nor stops retrying email.
    assert isinstance(result.exception, _Stop), result.output
    assert "sandbox: off" in result.output
    assert mailed.is_set() and duties["builds"]
    assert "factory-worker" in beats
    assert _all_ended(("factory-", "ymer-mail"))
    once = app.test_cli_runner().invoke(args=["factory-worker", "--once"])
    assert once.exit_code == 0, once.output


def test_ai_worker_idles_when_embeddings_are_off(app, monkeypatch, beats):
    app.extensions["ymer_ai"] = AiServices(chat=None, embedder=None)
    now = threading.Event()
    now.set()
    result = _run(app, monkeypatch, ["ai-worker"], now)
    assert isinstance(result.exception, _Stop), result.output  # it waits; it does not exit
    assert "Embeddings are off" in result.output
    assert beats == ["ai-worker"]
    once = app.test_cli_runner().invoke(args=["ai-worker", "--once"])
    assert once.exit_code == 0, once.output


def _until_beats(beats: list[str], worker: str, wanted: int) -> int:
    """Wait, as a long job would, until ``worker`` reported alive ``wanted`` more times."""
    start = beats.count(worker)
    deadline = time.monotonic() + 5
    while beats.count(worker) < start + wanted and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    return beats.count(worker) - start


def test_factory_worker_reports_alive_during_a_long_build(app, monkeypatch, duties, beats):
    monkeypatch.setattr(observability, "HEARTBEAT_SECONDS", 0.02)
    during = []

    def long_build(_app):
        during.append(_until_beats(beats, "factory-worker", 3))
        raise _Stop

    monkeypatch.setattr(runner, "work_once", long_build)
    result = app.test_cli_runner().invoke(args=["factory-worker"])
    assert isinstance(result.exception, _Stop), result.output
    assert during == [3]
    assert _all_ended(("factory-", "ymer-mail"))


def test_ai_worker_reports_alive_during_a_long_batch(app, monkeypatch, beats):
    monkeypatch.setattr(observability, "HEARTBEAT_SECONDS", 0.02)
    during = []

    def long_batch(_session, _embedder):
        during.append(_until_beats(beats, "ai-worker", 3))
        raise _Stop

    monkeypatch.setattr(indexing_mod, "process_queue", long_batch)
    result = app.test_cli_runner().invoke(args=["ai-worker"])
    assert isinstance(result.exception, _Stop), result.output
    assert during == [3]
    assert _all_ended(("ai-worker",))
