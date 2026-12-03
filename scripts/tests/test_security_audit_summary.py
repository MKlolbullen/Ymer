"""Tests for fail-closed, redacted audit summaries."""
import contextlib
import io
import unittest

from scripts.security_audit_summary import summarize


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


if __name__ == "__main__":
    unittest.main()
