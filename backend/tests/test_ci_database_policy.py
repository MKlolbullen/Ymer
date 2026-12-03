"""Regression tests for the CI database requirement."""

import pytest

from tests.conftest import _require_or_skip_database


def test_missing_database_skips_locally(monkeypatch):
    monkeypatch.delenv("YMER_REQUIRE_TEST_DB", raising=False)
    with pytest.raises(pytest.skip.Exception, match="Postgres not reachable"):
        _require_or_skip_database(False)


def test_missing_database_fails_in_strict_mode(monkeypatch):
    monkeypatch.setenv("YMER_REQUIRE_TEST_DB", "1")
    with pytest.raises(pytest.fail.Exception, match="Postgres not reachable"):
        _require_or_skip_database(False)


def test_available_database_passes_in_strict_mode(monkeypatch):
    monkeypatch.setenv("YMER_REQUIRE_TEST_DB", "1")
    _require_or_skip_database(True)
