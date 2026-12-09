"""Execute release workflow shell blocks without calling GitHub or publishing."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"


def step_script(name):
    lines = WORKFLOW.read_text().splitlines()
    marker = "- name: " + name
    start = next(i for i, line in enumerate(lines) if line.strip() == marker)
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) <= 6), len(lines))
    run = next(i for i in range(start, end) if lines[i].strip() == "run: |")
    indent = len(lines[run]) - len(lines[run].lstrip()) + 2
    return "\n".join(line[indent:] for line in lines[run + 1:end]) + "\n"


class WorkflowGuardTests(unittest.TestCase):
    def test_precheckout_ref_guard(self):
        script = step_script("Require the default branch or an existing version-tag ref")
        for ref, allowed in (("refs/heads/main", True), ("refs/tags/v1.0.0-rc.3", True),
                             ("refs/heads/feature", False), ("refs/pull/12/merge", False),
                             ("refs/tags/internal-1", False)):
            with self.subTest(ref=ref):
                run = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True,
                                     env={**os.environ, "GITHUB_REF": ref, "DEFAULT_BRANCH": "main"})
                self.assertEqual(run.returncode == 0, allowed)

    def test_build_only_rejects_tag(self):
        script = step_script("Validate build-only inputs")
        for tag, allowed in (("", True), ("v1.0.0-rc.3", False)):
            with self.subTest(tag=tag):
                run = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True,
                                     env={**os.environ, "REQUESTED_TAG": tag})
                self.assertEqual(run.returncode == 0, allowed)

    def test_launcher_dispatches_tagged_run_with_no_publish(self):
        script = step_script("Start the complete release on the exact prepared tag")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stub = root / "gh"
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CAPTURE"\n')
            stub.chmod(0o755)
            capture, summary = root / "argv", root / "summary"
            run = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True,
                                 env={**os.environ, "PATH": str(root) + ":" + os.environ["PATH"],
                                      "CAPTURE": str(capture), "GITHUB_STEP_SUMMARY": str(summary),
                                      "GITHUB_REPOSITORY": "owner/repo", "GH_TOKEN": "fixture",
                                      "PREPARED_TAG": "v1.0.0-rc.3", "BUILD_IOS": "false"})
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(capture.read_text().splitlines(), [
                "workflow", "run", "release.yml", "--repo", "owner/repo", "--ref", "v1.0.0-rc.3",
                "-f", "mode=draft", "-f", "tag=v1.0.0-rc.3", "-f", "internal=false", "-f", "ios=false"])
            self.assertIn("separate workflow", summary.read_text())

    def test_release_event_gates_and_immutable_checkout(self):
        # Guard the YAML routing too; actionlint validates the expression syntax in CI.
        text = WORKFLOW.read_text()
        self.assertIn("default: draft", text)
        self.assertIn("inputs.mode != 'build' && !inputs.internal", text)
        self.assertIn("steps.prepare.outputs.build_here == 'false'", text)
        self.assertIn("needs.prepare-release.outputs.build_here == 'true'", text)
        self.assertNotIn("SOURCE_REF:", text)
        self.assertIn("ref: ${{ github.sha }}", text)
        self.assertIn('if [ "$GITHUB_REF" != "refs/tags/$RELEASE_TAG" ]; then', text)


class UploadedAssetsTests(unittest.TestCase):
    def test_actual_upload_validation(self):
        script = step_script("Create the draft release, or add the files to an existing one")
        start = script.index("import json, os\n")
        end = script.index("\nPYASSETS", start)
        python = script[start:end]
        for mutation in (None, "missing", "empty", "size", "duplicate", "published"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                dist = root / "evidence" / "dist"
                dist.mkdir(parents=True)
                (dist / "fixture.apk").write_bytes(b"signed fixture")
                asset = {"name": "fixture.apk", "size": len(b"signed fixture")}
                data = {"assets": [asset], "isDraft": True, "url": "https://example.test/draft"}
                if mutation == "missing":
                    data["assets"] = []
                elif mutation == "empty":
                    asset["size"] = 0
                elif mutation == "size":
                    asset["size"] += 1
                elif mutation == "duplicate":
                    data["assets"].append(asset.copy())
                elif mutation == "published":
                    data["isDraft"] = False
                (root / "uploaded.json").write_text(json.dumps(data))
                run = subprocess.run(["python3", "-c", python], cwd=root, capture_output=True, text=True,
                                     env={**os.environ, "GITHUB_STEP_SUMMARY": str(root / "summary"),
                                          "PYTHONOPTIMIZE": ""})
                self.assertEqual(run.returncode == 0, mutation is None, run.stderr)


if __name__ == "__main__":
    unittest.main()
