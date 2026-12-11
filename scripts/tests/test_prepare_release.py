"""Mock-only tests for immutable release tag preparation."""
import io
import json
import os
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.security import prepare_release as release

SOURCE = "1" * 40
OTHER = "2" * 40
TAG = "v0.1.0"
ENV = {"GITHUB_SHA": SOURCE, "GH_TOKEN": "fixture-secret-token"}
INPUTS = ("owner/repo", "0.1.0", "", SOURCE, "refs/heads/main", "main")
REF_ENDPOINT = f"repos/owner/repo/git/ref/tags/{TAG}"
MISSING = (404, {"message": "Not Found", "status": "404"})


def ref_record(sha=SOURCE, kind="commit", tag=TAG):
    return {"ref": f"refs/tags/{tag}", "object": {"type": kind, "sha": sha}}


def annotated_record(sha, target=SOURCE, kind="commit"):
    return {"sha": sha, "object": {"type": kind, "sha": target}}


def api_response(status, data, returncode=None, stderr=""):
    return subprocess.CompletedProcess(
        [], (0 if status == 200 else 1) if returncode is None else returncode,
        stdout=f"HTTP/2.0 {status} Status\r\nContent-Type: application/json\r\n\r\n{json.dumps(data)}\n",
        stderr=stderr,
    )


def cli_args(tag=None):
    args = ["--repo", "owner/repo", "--version", "0.1.0", "--source-sha", SOURCE,
            "--ref", "refs/heads/main", "--default-branch", "main"]
    return args if tag is None else [*args, "--tag", tag]


class PrepareReleaseTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        guard = patch.object(release, "guard_release", return_value="missing")
        self.guard = guard.start()
        self.addCleanup(guard.stop)
        api = patch.object(release, "github_release_request", return_value=(200, ref_record()))
        self.api = api.start()
        self.addCleanup(api.stop)
        run = patch.object(release.subprocess, "run")
        self.run = run.start()
        self.addCleanup(run.stop)

    def test_matching_lightweight_tag_is_reused_without_mutation(self):
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.guard.assert_called_once_with("owner/repo", TAG)
        self.api.assert_called_once_with(REF_ENDPOINT)
        self.run.assert_not_called()

    def test_release_guard_precedes_every_tag_request_and_mutation(self):
        events = []
        self.guard.side_effect = lambda *args: events.append("guard") or "missing"
        self.api.side_effect = lambda endpoint: (
            events.append("read") or (MISSING if events.count("read") == 1 else (200, ref_record())))
        self.run.side_effect = lambda *args, **kwargs: events.append("create")
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.assertEqual(events, ["guard", "read", "create", "read"])

    def test_missing_tag_created_once_with_exact_string_fields_then_verified(self):
        self.api.side_effect = [MISSING, (200, ref_record())]
        self.run.return_value = subprocess.CompletedProcess([], 0, stdout="ignored", stderr="ignored")
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.assertEqual(self.api.call_count, 2)
        self.assertTrue(all(call.args == (REF_ENDPOINT,) for call in self.api.call_args_list))
        self.run.assert_called_once()
        command = self.run.call_args.args[0]
        self.assertEqual(command[:2], ["gh", "api"])
        self.assertEqual(command[command.index("--hostname") + 1], "github.com")
        self.assertEqual(command[command.index("--method") + 1], "POST")
        self.assertIn("repos/owner/repo/git/refs", command)
        self.assertEqual(command[-4:], ["--raw-field", f"ref=refs/tags/{TAG}",
                                       "--raw-field", f"sha={SOURCE}"])
        self.assertNotIn("--force", command)
        self.assertNotIn(ENV["GH_TOKEN"], command)
        self.assertEqual(self.run.call_args.kwargs, {
            "check": False, "capture_output": True, "text": True, "timeout": 60, "shell": False})

    def test_missing_tag_accepts_only_a_valid_not_found_body(self):
        for body in (None, [], {}, {"message": "Bad credentials"},
                     {"message": "Not Found", "status": "401"},
                     {"message": "Not Found", "status": 404}):
            with self.subTest(body=body):
                self.api.return_value = (404, body)
                with self.assertRaisesRegex(ValueError, "tag-not-found"):
                    release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_not_found_status_may_be_omitted(self):
        self.api.side_effect = [(404, {"message": "Not Found"}), (200, ref_record())]
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.run.assert_called_once()

    def test_existing_tag_mismatch_never_mutates(self):
        self.api.return_value = (200, ref_record(OTHER))
        with self.assertRaisesRegex(ValueError, "different source SHA"):
            release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_existing_tag_mismatch_says_what_to_do(self):
        self.api.return_value = (200, ref_record(OTHER))
        with self.assertRaisesRegex(
                ValueError, "v0.1.0 is already on 222222222222, not on 111111111111.*"
                            r"version\.py set <next>.*CHANGELOG"):
            release.prepare_release(*INPUTS)

    def test_final_release_needs_changelog_notes_before_the_tag_is_created(self):
        notes = "# Changelog\n\n## [Unreleased]\n\n- next\n\n## [0.1.0] - 2026-01-01\n\n- shipped\n"
        missing = "# Changelog\n\n## [Unreleased]\n\n- next\n\n## [0.0.9]\n\n- old\n"
        empty = "# Changelog\n\n## [0.1.0]\n\n## [0.0.9]\n\n- old\n"
        for text in (missing, empty):
            with self.subTest(text=text):
                self.api.side_effect = None
                self.api.return_value = MISSING
                with self.assertRaisesRegex(ValueError, r"no '## \[0\.1\.0\]' section"):
                    release.prepare_release(*INPUTS, changelog=text)
        self.run.assert_not_called()
        self.api.side_effect = [MISSING, (200, ref_record())]
        self.assertEqual(release.prepare_release(*INPUTS, changelog=notes), TAG)
        self.run.assert_called_once()

    def test_prerelease_and_existing_tag_do_not_need_changelog_notes(self):
        inputs = ("owner/repo", "0.1.0-rc.1", "", SOURCE, "refs/heads/main", "main")
        self.api.side_effect = [MISSING, (200, ref_record(tag="v0.1.0-rc.1"))]
        self.assertEqual(release.prepare_release(*inputs, changelog="# Changelog\n"), "v0.1.0-rc.1")
        # A tag already on this commit is a retry: the draft keeps the notes it has.
        self.api.side_effect = None
        self.api.return_value = (200, ref_record())
        self.assertEqual(release.prepare_release(*INPUTS, changelog="# Changelog\n"), TAG)

    def test_changelog_file_is_read_by_the_command(self):
        self.api.return_value = MISSING
        stderr = io.StringIO()
        with patch.object(sys, "stderr", stderr):
            self.assertEqual(release.main([*cli_args(), "--changelog", "/nonexistent/CHANGELOG.md"]), 1)
        self.assertIn("cannot read", stderr.getvalue())
        self.run.assert_not_called()

    def test_malformed_or_ambiguous_existing_refs_never_mutate(self):
        records = [None, [], {}, ref_record(tag="v0.2.0"),
                   {"ref": f"refs/tags/{TAG}", "object": []},
                   ref_record(kind="tree"), ref_record(kind="blob"), ref_record(kind=None),
                   ref_record(sha=None), ref_record(sha="A" * 40), ref_record(sha="1" * 39)]
        for record in records:
            with self.subTest(record=record):
                self.api.return_value = (200, record)
                with self.assertRaises(ValueError):
                    release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_annotated_tag_peels_to_matching_commit(self):
        self.api.side_effect = [(200, ref_record(OTHER, "tag")), (200, annotated_record(OTHER))]
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.assertEqual(self.api.call_args_list[1].args, (f"repos/owner/repo/git/tags/{OTHER}",))
        self.run.assert_not_called()

    def test_nested_annotated_tags_accept_up_to_the_bound(self):
        shas = [f"{n:040x}" for n in range(2, release.MAX_TAG_HOPS + 2)]
        self.api.side_effect = [(200, ref_record(shas[0], "tag"))] + [
            (200, annotated_record(sha, shas[i + 1], "tag")) if i + 1 < len(shas)
            else (200, annotated_record(sha)) for i, sha in enumerate(shas)]
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.assertEqual(self.api.call_count, release.MAX_TAG_HOPS + 1)
        self.run.assert_not_called()

    def test_annotated_tag_cycle_and_peel_limit_fail_closed(self):
        self.api.side_effect = [(200, ref_record(OTHER, "tag")),
                                (200, annotated_record(OTHER, OTHER, "tag"))]
        with self.assertRaisesRegex(ValueError, "cycle or peel limit"):
            release.prepare_release(*INPUTS)
        shas = [f"{n:040x}" for n in range(2, release.MAX_TAG_HOPS + 3)]
        self.api.side_effect = [(200, ref_record(shas[0], "tag"))] + [
            (200, annotated_record(shas[i], shas[i + 1], "tag"))
            for i in range(release.MAX_TAG_HOPS)]
        with self.assertRaisesRegex(ValueError, "cycle or peel limit"):
            release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_annotated_tag_wrong_sha_missing_or_malformed_target_never_mutates(self):
        responses = [MISSING, (200, None), (200, annotated_record(SOURCE)),
                     (200, annotated_record(OTHER, OTHER)),
                     (200, annotated_record(OTHER, kind="tree")),
                     (200, annotated_record(OTHER, target="invalid"))]
        for response in responses:
            with self.subTest(response=response):
                self.api.side_effect = [(200, ref_record(OTHER, "tag")), response]
                with self.assertRaises(ValueError):
                    release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_tag_version_conflict_fails_before_any_remote_access(self):
        args = list(INPUTS)
        args[2] = "v0.2.0"
        with self.assertRaisesRegex(ValueError, "does not match version"):
            release.prepare_release(*args)
        self.guard.assert_not_called()
        self.api.assert_not_called()
        self.run.assert_not_called()

    def test_strict_project_semver_shape(self):
        invalid = ("", "v0.1.0", "0.1", "0.1.0-dev.1", "0.1.0-beta", "0.1.0-beta.01",
                   "00.1.0", "0.01.0", "0.1.00", "0.1.0+build", "0.1.0\n", "０.1.0")
        for version in invalid:
            with self.subTest(version=version):
                args = list(INPUTS)
                args[1] = version
                with self.assertRaisesRegex(ValueError, "strict SemVer"):
                    release.prepare_release(*args)
        self.guard.assert_not_called()
        self.api.assert_not_called()
        self.run.assert_not_called()
        for version in ("0.0.0", "1.2.3", "1.2.3-alpha.0", "1.2.3-beta.12", "1.2.3-rc.1"):
            with self.subTest(version=version):
                self.assertEqual(release.validate_inputs("owner/repo", version, "", SOURCE,
                                                       "refs/heads/main", "main"), f"v{version}")

    def test_invalid_repository_default_branch_source_and_tag_fail_before_access(self):
        mutations = [(0, value) for value in ("", "owner/repo/extra", "../repo", "--owner/repo",
                                              "owner/repo?query", "owner/repo\n", None)]
        mutations += [(5, value) for value in ("", "-main", "/main", "main/", "main.", ".main",
                                               "main.lock", "main//next", "main/../next", "main@{1}",
                                               "main next", "main\\next", "main[1]", "main\n", "@", None)]
        mutations += [(3, value) for value in ("", "1" * 39, "1" * 41, "A" * 40, SOURCE + "\n", None)]
        mutations.append((2, None))
        for index, value in mutations:
            with self.subTest(index=index, value=value):
                args = list(INPUTS)
                args[index] = value
                with self.assertRaises(ValueError):
                    release.prepare_release(*args)
        self.guard.assert_not_called()
        self.api.assert_not_called()
        self.run.assert_not_called()

    def test_source_must_equal_github_sha_even_if_otherwise_valid(self):
        for github_sha in (None, OTHER, "A" * 40):
            with self.subTest(github_sha=github_sha):
                os.environ.pop("GITHUB_SHA", None)
                if github_sha is not None:
                    os.environ["GITHUB_SHA"] = github_sha
                with self.assertRaisesRegex(ValueError, "workflow commit"):
                    release.prepare_release(*INPUTS)
        self.guard.assert_not_called()
        self.api.assert_not_called()
        self.run.assert_not_called()

    def test_selected_ref_is_only_default_branch_or_exact_tag(self):
        for ref in ("main", TAG, "refs/heads/other", "refs/tags/v0.2.0", "refs/pull/1/merge",
                    "refs/tags/v0.1.0/extra", "refs/heads/main\n", None):
            with self.subTest(ref=ref):
                args = list(INPUTS)
                args[4] = ref
                with self.assertRaisesRegex(ValueError, "selected ref"):
                    release.prepare_release(*args)
        self.guard.assert_not_called()
        self.run.assert_not_called()
        for ref, branch in ((f"refs/tags/{TAG}", "main"), ("refs/heads/release/main", "release/main")):
            with self.subTest(ref=ref):
                args = list(INPUTS)
                args[4:6] = [ref, branch]
                self.assertEqual(release.prepare_release(*args), TAG)

    def test_token_is_required_and_github_token_is_supported(self):
        os.environ.pop("GH_TOKEN")
        with self.assertRaisesRegex(ValueError, "GH_TOKEN or GITHUB_TOKEN"):
            release.prepare_release(*INPUTS)
        self.guard.assert_not_called()
        self.api.assert_not_called()
        self.run.assert_not_called()
        os.environ["GITHUB_TOKEN"] = "fixture-github-token"
        self.api.side_effect = [MISSING, (200, ref_record())]
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.assertNotIn("fixture-github-token", self.run.call_args.args[0])

    def test_published_release_guard_failure_stops_all_tag_operations(self):
        self.guard.side_effect = ValueError("published release is immutable")
        with self.assertRaisesRegex(ValueError, "published release"):
            release.prepare_release(*INPUTS)
        self.api.assert_not_called()
        self.run.assert_not_called()

    def test_tag_api_auth_or_transport_failure_never_creates(self):
        self.api.side_effect = ValueError("GitHub API request failed (HTTP 403, exit 1)")
        with self.assertRaisesRegex(ValueError, "HTTP 403"):
            release.prepare_release(*INPUTS)
        self.run.assert_not_called()

    def test_create_failure_race_accepts_only_exact_matching_reread(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr="already exists")
        self.api.side_effect = [MISSING, (200, ref_record())]
        self.assertEqual(release.prepare_release(*INPUTS), TAG)
        self.run.assert_called_once()

    def test_create_transport_errors_may_recover_only_from_matching_reread(self):
        for error in (OSError("secret output"), subprocess.TimeoutExpired(["gh"], 60),
                      UnicodeError("secret output")):
            with self.subTest(error=type(error).__name__):
                self.run.reset_mock()
                self.run.side_effect = error
                self.api.side_effect = [MISSING, (200, ref_record())]
                self.assertEqual(release.prepare_release(*INPUTS), TAG)
                self.run.assert_called_once()

    def test_create_success_or_failure_cannot_hide_missing_wrong_or_unreadable_tag(self):
        for returncode in (0, 1):
            for reread in (MISSING, (200, ref_record(OTHER)), (200, {}), ValueError("HTTP 403")):
                with self.subTest(returncode=returncode, reread=reread):
                    self.run.reset_mock()
                    self.run.return_value = subprocess.CompletedProcess([], returncode)
                    self.api.side_effect = [MISSING, reread]
                    with self.assertRaises(ValueError):
                        release.prepare_release(*INPUTS)
                    self.run.assert_called_once()
                    self.assertEqual(self.run.call_args.args[0][self.run.call_args.args[0].index("--method") + 1],
                                     "POST")

    def test_cli_prints_only_tag_for_omitted_blank_or_explicit_tag(self):
        for tag in (None, "", TAG):
            with self.subTest(tag=tag), patch("sys.stdout", new_callable=io.StringIO) as output, \
                    patch("sys.stderr", new_callable=io.StringIO) as errors:
                self.assertEqual(release.main(cli_args(tag)), 0)
                self.assertEqual(output.getvalue(), TAG + "\n")
                self.assertEqual(errors.getvalue(), "")

    def test_cli_create_failure_diagnostics_do_not_leak_subprocess_output_or_tokens(self):
        self.api.side_effect = [MISSING, MISSING]
        self.run.return_value = subprocess.CompletedProcess(
            [], 1, stdout=ENV["GH_TOKEN"], stderr=ENV["GH_TOKEN"])
        with patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch("sys.stderr", new_callable=io.StringIO) as errors:
            self.assertEqual(release.main(cli_args()), 1)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("could not create a matching release tag", errors.getvalue())
            self.assertNotIn(ENV["GH_TOKEN"], errors.getvalue())

    def test_script_path_imports_sibling_helper_without_package_context(self):
        script = Path(release.__file__)
        with patch.object(sys, "path", [str(script.parent), *sys.path]):
            namespace = runpy.run_path(str(script), run_name="prepare_release_script")
        self.assertTrue(callable(namespace["main"]))
        self.assertEqual(namespace["guard_release"].__module__, "release_evidence")
        self.run.assert_not_called()


class GitHubApiIntegrationTests(unittest.TestCase):
    """Exercise the real shared GET/guard code with synthetic gh responses only."""
    def setUp(self):
        env = patch.dict(os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_actual_guard_rejects_published_release_before_reading_tag(self):
        published = {"tag_name": TAG, "draft": False, "prerelease": True}
        with patch("subprocess.run", return_value=api_response(200, published)) as run:
            with self.assertRaisesRegex(ValueError, "published release.*immutable"):
                release.prepare_release(*INPUTS)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], f"repos/owner/repo/releases/tags/{TAG}")

    def test_actual_missing_release_guard_and_tag_create_use_one_run(self):
        responses = [api_response(*MISSING), api_response(200, []), api_response(*MISSING),
                     subprocess.CompletedProcess([], 0, stdout="{}", stderr=""),
                     api_response(200, ref_record())]
        with patch("subprocess.run", side_effect=responses) as run:
            self.assertEqual(release.prepare_release(*INPUTS), TAG)
            methods = [call.args[0][call.args[0].index("--method") + 1] for call in run.call_args_list]
            self.assertEqual(methods, ["GET", "GET", "GET", "POST", "GET"])

    def test_real_get_parser_ref_auth_and_false_404_errors_never_mutate(self):
        draft = api_response(200, {"tag_name": TAG, "draft": True})
        failures = [api_response(code, {"message": "failure"}) for code in (401, 403, 429, 500)]
        failures += [subprocess.CompletedProcess([], 1, stdout="", stderr="network error (HTTP 404)"),
                     api_response(404, {"message": "Bad credentials"}),
                     api_response(200, ref_record(), returncode=1),
                     api_response(404, {"message": "Not Found"}, returncode=0)]
        for failure in failures:
            with self.subTest(failure=failure), patch("subprocess.run", side_effect=[draft, failure]) as run:
                with self.assertRaises(ValueError):
                    release.prepare_release(*INPUTS)
                self.assertEqual(run.call_count, 2)
                self.assertTrue(all("POST" not in call.args[0] for call in run.call_args_list))

    def test_real_guard_auth_failure_precedes_all_tag_operations(self):
        with patch("subprocess.run", return_value=api_response(403, {"message": "failure"})) as run:
            with self.assertRaisesRegex(ValueError, "HTTP 403"):
                release.prepare_release(*INPUTS)
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
