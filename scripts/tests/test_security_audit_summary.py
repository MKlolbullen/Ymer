"""Tests for fail-closed, redacted audit summaries."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from scripts.security_audit_summary import baseline, summarize, write_baseline


class AuditSummaryTests(unittest.TestCase):
    def test_secret_values_never_printed(self):
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(
                summarize("secrets", [{"Secret": "SYNTHETIC_TEST_VALUE", "File": "private.txt"}], 23, "history"),
                1,
            )
        self.assertIn("1 potential secret", output.getvalue())
        self.assertNotIn("SYNTHETIC_TEST_VALUE", output.getvalue())
        self.assertNotIn("private.txt", output.getvalue())
        self.assertNotIn("SYNTHETIC_TEST_VALUE", errors.getvalue())
        self.assertNotIn("private.txt", errors.getvalue())

    def test_lint_omits_raw_messages_and_snippets(self):
        data = [{
            "filepath": ".github/workflows/ci.yml",
            "line": 8, "column": 2, "kind": "expression",
            "message": "SYNTHETIC_PRIVATE_MESSAGE", "snippet": "SYNTHETIC_PRIVATE_SNIPPET",
        }]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(summarize("lint", data, 1), 1)
        self.assertIn("ci.yml:8:2 [expression]", output.getvalue())
        self.assertNotIn("SYNTHETIC_PRIVATE", output.getvalue())

    def test_inconsistent_secret_exit_rejected(self):
        with self.assertRaises(ValueError):
            summarize("secrets", [{"Secret": "test"}], 0)

    def test_python_finding_fails(self):
        data = {"dependencies": [{"name": "example", "version": "1.0", "vulns": [{"id": "CVE-2025-0001"}]}]}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(summarize("python", data, 1), 1)

    def test_python_missing_report_rejected(self):
        with self.assertRaises(ValueError):
            summarize("python", {"dependencies": []}, 0)

    def test_clean_npm_and_failed_tool(self):
        data = {"vulnerabilities": {}, "metadata": {"vulnerabilities": {"total": 0}}}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(summarize("npm", data, 0), 0)
            with self.assertRaises(ValueError):
                summarize("npm", data, 1)

    def test_rust_warning_is_visible_but_not_automatically_denied(self):
        data = {"vulnerabilities": {"count": 0, "list": []}, "warnings": {"unmaintained": [{}]}}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(summarize("rust", data, 0), 0)
        self.assertIn("unmaintained warnings: 1", output.getvalue())

    def test_rust_wrapped_warnings_count(self):
        data = {
            "vulnerabilities": {"count": 0, "list": []},
            "warnings": {"unmaintained": {"count": 1, "list": [{}]}},
        }
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(summarize("rust", data, 0), 0)
        self.assertIn("unmaintained warnings: 1", output.getvalue())

    def test_rust_wrapped_warning_mismatch_rejected(self):
        data = {
            "vulnerabilities": {"count": 0, "list": []},
            "warnings": {"unsound": {"count": 2, "list": []}},
        }
        with self.assertRaises(ValueError):
            summarize("rust", data, 0)

    def test_secret_baseline_accepts_only_exact_fingerprints(self):
        commit = "a" * 40
        entry = f"{commit}:backend/tests/conftest.py:generic-api-key:25"
        self.assertEqual(baseline(f"# reviewed\n\n{entry}\n"), [entry])
        for bad in (
            "backend/tests/conftest.py:generic-api-key:25",  # no commit
            f"{commit[:12]}:backend/tests/conftest.py:generic-api-key:25",  # short commit
            f"{commit}:backend/**:generic-api-key:25",  # pattern
            f"{commit}:../outside:generic-api-key:25",
            f"{commit}:backend/tests/conftest.py:generic-api-key",  # no line
            "paths = ['.*']",
            f"{entry}\n{entry}",  # duplicate
        ):
            with self.assertRaises(ValueError, msg=bad):
                baseline(bad)

    def test_committed_secret_baseline_is_valid_and_small(self):
        path = Path(__file__).resolve().parents[1] / "security" / "secret-baseline.txt"
        entries = baseline(path.read_text(encoding="utf-8"))
        self.assertTrue(0 < len(entries) <= 10)

    def test_missing_baseline_means_no_exceptions(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "ignore"
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(write_baseline(Path(temp) / "absent.txt", target), 0)
            self.assertEqual(target.read_text(), "")
            self.assertIn("0 reviewed", output.getvalue())


if __name__ == "__main__":
    unittest.main()
