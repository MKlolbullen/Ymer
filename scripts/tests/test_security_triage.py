"""Local-only diagnostics must not propagate raw scanner data."""
import json
import stat
import tempfile
import unittest
from pathlib import Path

from scripts.security.triage_secrets import metadata, write_private_report


def fixture():
    return {
        "RuleID": "generic-api-key", "Commit": "a" * 40, "File": "example.txt",
        "StartLine": 10, "EndLine": 10,
        "Secret": "SYNTHETIC_PRIVATE_VALUE", "Match": "SYNTHETIC_MATCH",
        "Fingerprint": "SYNTHETIC_FINGERPRINT", "Author": "SYNTHETIC_AUTHOR",
        "Message": "SYNTHETIC_MESSAGE",
    }


class TriageTests(unittest.TestCase):
    def test_only_location_fields_are_retained(self):
        result = metadata([fixture()], 23)
        self.assertEqual(result, [{
            "rule": "generic-api-key", "commit": "a" * 40, "path": "example.txt",
            "start_line": 10, "end_line": 10,
        }])
        self.assertNotIn("SYNTHETIC", json.dumps(result))

    def test_inconsistent_exit_is_not_a_clean_report(self):
        for data, status in (([fixture()], 0), ([], 23), ([], 2), ({}, 0)):
            with self.subTest(status=status), self.assertRaises(ValueError):
                metadata(data, status)
        self.assertEqual(metadata([], 0), [])

    def test_malformed_location_rejected(self):
        for field, value in (("Commit", "invalid"), ("RuleID", "invalid rule"),
                             ("StartLine", True), ("EndLine", 1), ("File", "")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                metadata([{**fixture(), field: value}], 23)

    def test_private_exclusive_output_and_repo_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            out = root / "report.json"
            write_private_report(out, repo, {"findings": metadata([fixture()], 23)})
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            self.assertNotIn("SYNTHETIC", out.read_text())
            with self.assertRaises(FileExistsError):
                write_private_report(out, repo, {})
            with self.assertRaises(ValueError):
                write_private_report(repo / "report.json", repo, {})
            link = root / "linked-repo"
            link.symlink_to(repo, target_is_directory=True)
            with self.assertRaises(ValueError):
                write_private_report(link / "report.json", repo, {})
            alias = root / "alias.json"
            alias.symlink_to(out)
            with self.assertRaises(FileExistsError):
                write_private_report(alias, repo, {})


if __name__ == "__main__":
    unittest.main()
