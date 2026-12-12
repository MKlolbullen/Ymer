"""Execute release guards and model job eligibility without GitHub or publishing."""
import json
import os
import re
import subprocess
import tarfile
import tempfile
import textwrap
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


class JobExpression:
    """Fail-closed evaluator for the small expression grammar used by job ifs.

    This is not a general GitHub/YAML interpreter. No Python eval, action steps,
    matrix expansion, coercive numeric comparisons, or arbitrary functions run.
    Unsupported syntax must fail instead of silently making a gate pass.
    """

    TOKEN = re.compile(r"\s*('(?:[^']|'')*'|&&|\|\||==|!=|[!()]|[A-Za-z_][A-Za-z0-9_.-]*)")
    STATUS = {"success", "failure", "cancelled", "always"}

    def __init__(self, expression):
        expression = expression.strip()
        if expression.startswith("${{") and expression.endswith("}}"):
            expression = expression[3:-2].strip()
        self.tokens = []
        position = 0
        while position < len(expression):
            match = self.TOKEN.match(expression, position)
            if not match:
                raise ValueError(f"Unsupported job expression: {expression[position:]!r}")
            self.tokens.append(match[1])
            position = match.end()
        self.position = 0
        self.status_functions = set()
        self.paths = set()
        self.tree = self.parse_or()
        if self.position != len(self.tokens):
            raise ValueError(f"Unconsumed job expression: {self.tokens[self.position:]}")

    def take(self, token):
        if self.position < len(self.tokens) and self.tokens[self.position] == token:
            self.position += 1
            return True
        return False

    def parse_or(self):
        tree = self.parse_and()
        while self.take("||"):
            tree = ("or", tree, self.parse_and())
        return tree

    def parse_and(self):
        tree = self.parse_compare()
        while self.take("&&"):
            tree = ("and", tree, self.parse_compare())
        return tree

    def parse_compare(self):
        tree = self.parse_unary()
        for operator in ("==", "!="):
            if self.take(operator):
                return (operator, tree, self.parse_unary())
        return tree

    def parse_unary(self):
        if self.take("!"):
            return ("not", self.parse_unary())
        if self.take("("):
            tree = self.parse_or()
            if not self.take(")"):
                raise ValueError("Unclosed job expression")
            return tree
        if self.position == len(self.tokens):
            raise ValueError("Incomplete job expression")
        token = self.tokens[self.position]
        self.position += 1
        if token.startswith("'"):
            return ("literal", token[1:-1].replace("''", "'"))
        if token in {"true", "false"}:
            return ("literal", token == "true")
        if token in self.STATUS:
            if not self.take("(") or not self.take(")"):
                raise ValueError(f"Expected zero-argument status function: {token}")
            self.status_functions.add(token)
            return ("status", token)
        if not re.fullmatch(r"(?:github|inputs|vars|needs)\.[A-Za-z0-9_.-]+", token):
            raise ValueError(f"Unsupported expression token: {token}")
        self.paths.add(token)
        return ("path", token)

    def evaluate(self, context, statuses):
        def visit(node):
            operator = node[0]
            if operator == "literal":
                return node[1]
            if operator == "path":
                value = context
                for part in node[1].split("."):
                    value = value.get(part, "") if isinstance(value, dict) else ""
                return value
            if operator == "status":
                return statuses[node[1]]
            if operator == "not":
                return not visit(node[1])
            if operator == "and":
                return visit(node[1]) and visit(node[2])
            if operator == "or":
                return visit(node[1]) or visit(node[2])
            left, right = visit(node[1]), visit(node[2])
            # All fixture comparisons are like-typed strings or booleans; GitHub
            # string equality is case-insensitive. Deliberately reject coercion.
            if type(left) is not type(right):
                raise ValueError(f"Unsupported comparison coercion: {left!r}, {right!r}")
            equal = left.lower() == right.lower() if isinstance(left, str) else left == right
            return equal if operator == "==" else not equal
        return bool(visit(self.tree))


def workflow_jobs():
    """Read only job-level needs/if scalars at their actual indentation."""
    lines = WORKFLOW.read_text().splitlines()
    start = lines.index("jobs:") + 1
    jobs = {}
    current = None
    for index in range(start, len(lines)):
        line = lines[index]
        match = re.fullmatch(r"  ([a-z][a-z0-9-]*):", line)
        if match:
            current = match[1]
            if current in jobs:
                raise ValueError(f"Duplicate job: {current}")
            jobs[current] = {"needs": (), "if": JobExpression("true")}
        match = re.fullmatch(r"    (needs|if):\s*(.*)", line)
        if not match:
            continue
        if current is None:
            raise ValueError("Job field without a job")
        key, value = match.groups()
        if value in {">-", ">", "|-", "|"}:
            continuation = []
            for following in lines[index + 1:]:
                if following.strip() and not following.startswith("      "):
                    break
                if following.strip() and not following.lstrip().startswith("#"):
                    continuation.append(following.strip())
            value = " ".join(continuation)
        if key == "if":
            jobs[current][key] = JobExpression(value)
        else:
            if not re.fullmatch(r"[a-z][a-z0-9-]*|\[[a-z0-9, -]+\]", value):
                raise ValueError(f"Unsupported needs fixture: {value}")
            jobs[current][key] = tuple(part.strip() for part in value.strip("[]").split(","))
    for name, job in jobs.items():
        for dependency in job["needs"]:
            if dependency not in jobs:
                raise ValueError(f"Unknown need for {name}: {dependency}")
        for path in job["if"].paths:
            if path.startswith("needs.") and path.split(".")[1] not in job["needs"]:
                raise ValueError(f"{name} refers to a job outside its direct needs: {path}")
    return jobs


class ReleaseDAG:
    """Job-level scheduling model, not a build execution.

    Implicit success() includes transitive ancestors, so a skipped optional
    prepare-release/iOS job still skips a consumer with successful direct needs.
    An explicit status function suppresses that implicit check. Only direct needs
    enter the expression context, matching GitHub's needs context.
    """

    def __init__(self, jobs, context, outputs, cancelled=False):
        self.jobs, self.context, self.outputs = jobs, context, outputs
        self.cancelled = cancelled

    def ancestors(self, name, visiting=()):
        if name in visiting:
            raise ValueError(f"Cyclic workflow needs: {visiting + (name,)}")
        result = set(self.jobs[name]["needs"])
        for dependency in self.jobs[name]["needs"]:
            result.update(self.ancestors(dependency, visiting + (name,)))
        return result

    def eligible(self, name, results):
        job = self.jobs[name]
        ancestors = self.ancestors(name)
        statuses = {
            "success": not self.cancelled and all(results[need] == "success" for need in ancestors),
            "failure": any(results[need] == "failure" for need in ancestors),
            "cancelled": self.cancelled,
            "always": True,
        }
        expression = job["if"]
        if not expression.status_functions and not statuses["success"]:
            return False
        needs = {need: {"result": results[need],
                        "outputs": self.outputs.get(need, {}) if results[need] == "success" else {}}
                 for need in job["needs"]}
        return expression.evaluate({**self.context, "needs": needs}, statuses)

    def run(self, forced=None):
        forced = forced or {}
        results = {}
        def finish(name):
            if name not in results:
                for dependency in self.jobs[name]["needs"]:
                    finish(dependency)
                results[name] = forced.get(name, "success") if self.eligible(name, results) else "skipped"
        for name in self.jobs:
            self.ancestors(name)  # Fail on cycles before the recursive simulation.
            finish(name)
        return results


def release_fixture(event="pull_request", mode="draft", internal=False, tag=False,
                    ios=False, skip_emulator=False, build_here="false", cancelled=False):
    release_tag = "v1.0.0-rc.3" if tag else ""
    context = {
        "github": {"event_name": event, "ref_type": "tag" if tag else "branch",
                   "ref_name": release_tag if tag else "main",
                   "ref": "refs/tags/" + release_tag if tag else "refs/heads/main"},
        "inputs": {"mode": mode, "internal": internal, "ios": ios, "tag": release_tag},
        "vars": {"YMER_IOS_BUILD": "", "YMER_SKIP_ANDROID_EMULATOR": "true" if skip_emulator else ""},
    }
    outputs = {"prepare-release": {"build_here": build_here, "release_tag": release_tag},
               "version": {"release_tag": release_tag, "version": "1.0.0-rc.3", "source_sha": "fixture"}}
    return ReleaseDAG(workflow_jobs(), context, outputs, cancelled)


class WorkflowEligibilityTests(unittest.TestCase):
    CORE = {"test", "build", "server-packages", "desktop", "android", "evidence-contract",
            "smoke", "windows-setup", "android-smoke", "images"}
    OFFICIAL = {"supply-chain", "windows-sign", "attest", "promote", "release"}
    REQUIRED = {
        "test": {"version"}, "build": {"version"}, "server-packages": {"version"},
        "desktop": {"version"}, "android": {"version"}, "ios": {"version"},
        "evidence-contract": {"version"}, "supply-chain": {"version"},
        "smoke": {"version", "server-packages"}, "windows-setup": {"version", "server-packages"},
        "android-smoke": {"version", "android"}, "images": {"version", "supply-chain"},
        "windows-sign": {"version", "supply-chain", "windows-setup", "desktop"},
        "evidence": {"version", "supply-chain", "test", "build", "server-packages", "images",
                     "smoke", "windows-setup", "desktop", "windows-sign", "android", "evidence-contract"},
        "attest": {"version", "evidence"}, "promote": {"version", "evidence", "attest"},
        # Android/Windows signing are output-only direct needs here: evidence
        # already requires them. Full-DAG failure tests cover those producers.
        "release": {"version", "evidence", "attest", "promote"},
        "publish-internal": {"version", "test", "smoke", "windows-setup", "desktop", "android"},
    }

    def test_skipped_prepare_allows_core_builds_and_evidence(self):
        scenarios = [dict(event="pull_request"), dict(event="push", tag=True),
                     dict(event="workflow_dispatch", mode="build"),
                     dict(event="workflow_dispatch", internal=True)]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                results = release_fixture(**scenario).run()
                self.assertEqual(results["prepare-release"], "skipped")
                self.assertEqual(results["version"], "success")
                for name in self.CORE | {"evidence"}:
                    self.assertEqual(results[name], "success", name)
                self.assertEqual(results["ios"], "skipped")
                for name in self.OFFICIAL:
                    self.assertEqual(results[name], "success" if scenario.get("tag") else "skipped", name)
                self.assertEqual(results["publish-internal"],
                                 "success" if scenario.get("internal") else "skipped")

    def test_draft_launcher_builds_nothing_and_tag_dispatch_builds_here(self):
        launcher = release_fixture(event="workflow_dispatch").run()
        self.assertEqual(launcher["prepare-release"], "success")
        for name, result in launcher.items():
            if name != "prepare-release":
                self.assertEqual(result, "skipped", name)
        tagged = release_fixture(event="workflow_dispatch", tag=True, build_here="true").run()
        self.assertEqual(tagged["prepare-release"], "success")
        for name in self.CORE | self.OFFICIAL | {"version", "evidence"}:
            self.assertEqual(tagged[name], "success", name)
        for state in ("failure", "cancelled"):
            with self.subTest(prepare=state):
                results = release_fixture(event="workflow_dispatch", tag=True,
                                          build_here="true").run({"prepare-release": state})
                self.assertTrue(all(result == "skipped" for name, result in results.items()
                                    if name != "prepare-release"))

    def test_failed_or_cancelled_version_blocks_every_consumer(self):
        for state in ("failure", "cancelled", "skipped"):
            with self.subTest(version=state):
                results = release_fixture(event="push", tag=True, ios=True).run({"version": state})
                self.assertEqual(results["version"], state)
                for name in results.keys() - {"prepare-release", "version"}:
                    self.assertEqual(results[name], "skipped", name)

    def test_explicit_status_checks_override_optional_ancestor_skip(self):
        dag = release_fixture(event="push", tag=True)
        for name, job in dag.jobs.items():
            if "prepare-release" in dag.ancestors(name) or "ios" in dag.ancestors(name):
                with self.subTest(job=name):
                    self.assertTrue(job["if"].status_functions,
                                    f"{name} still relies on implicit success() through optional ancestors")
        # Demonstrate the regression model using actual needs: successful version
        # alone must not make a condition without a status function eligible.
        dag.jobs["test"] = {**dag.jobs["test"], "if": JobExpression("needs.version.result == 'success'")}
        results = dag.run()
        self.assertEqual(results["version"], "success")
        self.assertEqual(results["test"], "skipped")
        self.assertEqual(results["evidence"], "skipped")

    def test_required_producer_results_are_checked_not_just_cancellation(self):
        # Isolate each gate: all other direct needs succeeded, even if that
        # combination cannot occur in a full run. This detects omitted explicit
        # result checks that a downstream failure would otherwise conceal.
        for name, required in self.REQUIRED.items():
            if name == "publish-internal":
                dag = release_fixture(event="workflow_dispatch", internal=True)
            else:
                dag = release_fixture(event="push", tag=True, ios=True)
            baseline = {job: "success" for job in dag.jobs}
            baseline["prepare-release"] = "skipped"
            self.assertTrue(required <= set(dag.jobs[name]["needs"]), name)
            self.assertTrue(dag.eligible(name, baseline), name)
            for producer in required:
                for state in ("failure", "cancelled", "skipped"):
                    with self.subTest(job=name, producer=producer, state=state):
                        self.assertFalse(dag.eligible(name, {**baseline, producer: state}),
                                         f"{name} permits {producer}={state}")

    def test_optional_platform_gates_and_aggregate_evidence(self):
        for scenario in (dict(event="pull_request"), dict(event="push", tag=True),
                         dict(event="workflow_dispatch", internal=True)):
            with self.subTest(scenario=scenario):
                results = release_fixture(**scenario, skip_emulator=True).run()
                self.assertEqual(results["ios"], "skipped")
                self.assertEqual(results["android-smoke"], "skipped")
                self.assertEqual(results["evidence"], "success")
                if scenario.get("internal"):
                    self.assertEqual(results["publish-internal"], "success")
        for enabled in ("input", "variable"):
            dag = release_fixture(ios=enabled == "input")
            if enabled == "variable":
                dag.context["vars"]["YMER_IOS_BUILD"] = "true"
            self.assertEqual(dag.run()["ios"], "success")
        for optional in ("ios", "android-smoke"):
            for state in ("failure", "cancelled"):
                with self.subTest(optional=optional, state=state):
                    results = release_fixture(event="push", tag=True, ios=True).run({optional: state})
                    self.assertEqual(results["evidence"], "skipped")
                    self.assertEqual(results["release"], "skipped")
        for state in ("failure", "cancelled"):
            with self.subTest(internal_android_smoke=state):
                results = release_fixture(event="workflow_dispatch", internal=True).run(
                    {"android-smoke": state})
                self.assertEqual(results["publish-internal"], "skipped")

    def test_direct_tag_requires_supply_chain_and_release_gates(self):
        for producer in ("supply-chain", "evidence", "attest", "promote", "android", "windows-sign"):
            for state in ("failure", "cancelled", "skipped"):
                with self.subTest(producer=producer, state=state):
                    results = release_fixture(event="push", tag=True).run({producer: state})
                    self.assertEqual(results[producer], state)
                    self.assertEqual(results["release"], "skipped")
                    if producer == "supply-chain":
                        self.assertEqual(results["images"], "skipped")
                        self.assertEqual(results["windows-sign"], "skipped")
                        self.assertEqual(results["evidence"], "skipped")

    def test_workflow_cancellation_blocks_all_jobs(self):
        for scenario in (dict(event="push", tag=True, ios=True),
                         dict(event="workflow_dispatch", internal=True, ios=True)):
            dag = release_fixture(**scenario, cancelled=True)
            results = {name: "success" for name in dag.jobs}
            results["prepare-release"] = "skipped"
            for name in dag.jobs:
                with self.subTest(scenario=scenario, job=name):
                    self.assertFalse(dag.eligible(name, results), name)

    def test_expression_helper_rejects_unsupported_syntax(self):
        for expression in ("contains(inputs.mode, 'build')", "needs.version.result + 'success'",
                           "needs.version.result == 'success' trailing", "success(", "true ||"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                JobExpression(expression)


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


class SmokePullTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.helper = WORKFLOW.parents[2] / "scripts/retry-pull.sh"
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
                    "CALLS": str(self.calls), "GITHUB_WORKSPACE": str(self.root),
                    "VERSION": "1.2.3"}
        self.stub(self.bin / "sleep", 'printf "sleep %s\\n" "$*" >> "$CALLS"\n')

    def stub(self, path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def install_helper(self):
        (self.root / "scripts").mkdir()
        (self.root / "scripts/retry-pull.sh").symlink_to(self.helper)

    def test_retry_preserves_arguments_and_final_failure(self):
        command = self.bin / "pull"
        self.stub(command, 'printf "pull <%s> <%s>\\n" "$1" "$2" >> "$CALLS"\n'
                  'count=$(grep -c "^pull " "$CALLS")\n'
                  '[ "$count" -gt "$FAILURES" ] || exit 37\n')
        for failures, expected, attempts in ((0, 0, 1), (2, 0, 3), (3, 37, 3)):
            with self.subTest(failures=failures):
                self.calls.write_text("")
                run = subprocess.run(["bash", str(self.helper), str(command), "one two", "*"],
                                     env={**self.env, "FAILURES": str(failures)},
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, run.stderr)
                lines = self.calls.read_text().splitlines()
                self.assertEqual([line for line in lines if line.startswith("pull ")],
                                 ["pull <one two> <*>"] * attempts)
                self.assertEqual([line for line in lines if line.startswith("sleep ")],
                                 ["sleep 15", "sleep 30"][:attempts - 1])

    def test_desktop_retries_pulls_but_not_installer_failure(self):
        self.install_helper()
        self.stub(self.bin / "docker", 'printf "docker %s\\n" "$*" >> "$CALLS"\n'
                  'count=$(grep -c "^docker " "$CALLS")\n'
                  '[ "$count" -gt "$FAILURES" ] || exit 37\n')
        (self.root / "packaging").mkdir()
        self.stub(self.root / "packaging/desktop-smoke.sh",
                  'printf "smoke %s\\n" "$*" >> "$CALLS"\nexit 42\n')
        env = {**self.env, "DEBIAN_IMAGE": "ubuntu@sha256:fixture",
               "FEDORA_IMAGE": "fedora@sha256:fixture"}
        for failures in (1, 3):
            with self.subTest(failures=failures):
                self.calls.write_text("")
                run = subprocess.run(["bash", "-e", "-c", step_script("Install and start the Linux packages")],
                                     cwd=self.root, env={**env, "FAILURES": str(failures)},
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 42 if failures == 1 else 37, run.stderr)
                expected = ["docker pull ubuntu@sha256:fixture", "sleep 15",
                            "docker pull ubuntu@sha256:fixture"]
                if failures == 1:
                    expected += ["docker pull fedora@sha256:fixture",
                                 "smoke dist/Ymer-Desktop-1.2.3_amd64.deb ubuntu@sha256:fixture"]
                else:
                    expected += ["sleep 30", "docker pull ubuntu@sha256:fixture"]
                self.assertEqual(self.calls.read_text().splitlines(), expected)

    def test_bundle_retries_dependency_pulls_but_not_start_failure(self):
        self.install_helper()
        bundle = self.root / "fixture/ymer-server-1.2.3"
        bundle.mkdir(parents=True)
        self.stub(bundle / "ymerctl", 'printf "ymerctl %s\\n" "$*" >> "$CALLS"\n'
                  'if [ "$1" = init ]; then\n'
                  '  [ -n "${YMER_ENV_FILE:-}" ] && [ ! -e ymer.env ] || exit 43\n'
                  '  touch "$YMER_ENV_FILE"\n'
                  'fi\n'
                  'if [ "$1" = compose ]; then\n'
                  '  [ -f "${YMER_ENV_FILE:-}" ] && [ ! -e ymer.env ] || exit 43\n'
                  '  count=$(grep -c "^ymerctl compose " "$CALLS")\n'
                  '  [ "$count" -gt "$FAILURES" ] || exit 37\n'
                  'fi\n'
                  'if [ "$1" = start ]; then\n'
                  '  [ -z "${YMER_ENV_FILE:-}" ] && [ ! -e ymer.env ] || exit 43\n'
                  '  touch ymer.env\n'
                  '  [ "${START_FAIL:-0}" = 0 ] || exit 42\n'
                  'fi\n')
        (self.root / "dist").mkdir()
        with tarfile.open(self.root / "dist/ymer-server-1.2.3.tar.gz", "w:gz") as archive:
            archive.add(bundle, arcname=bundle.name)
        for failures, start_fail in ((1, 0), (1, 1), (3, 0)):
            with self.subTest(failures=failures, start_fail=start_fail):
                self.calls.write_text("")
                cwd = self.root / f"case-{failures}-{start_fail}"
                cwd.mkdir()
                (cwd / "dist").symlink_to(self.root / "dist", target_is_directory=True)
                run = subprocess.run(["bash", "-e", "-c", step_script("Start bundle with default registration")],
                                     cwd=cwd, env={**self.env, "FAILURES": str(failures),
                                                   "START_FAIL": str(start_fail)},
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 37 if failures == 3 else 42 if start_fail else 0,
                                 run.stderr)
                expected = ["ymerctl init", "ymerctl compose pull postgres redis minio", "sleep 15",
                            "ymerctl compose pull postgres redis minio"]
                expected += (["ymerctl start"] if failures == 1 else
                             ["sleep 30", "ymerctl compose pull postgres redis minio"])
                if failures == 1 and not start_fail:
                    expected += ["ymerctl status"]
                self.assertEqual(self.calls.read_text().splitlines(), expected)
                self.assertEqual((cwd / "run/ymer-server-1.2.3/ymer.env").exists(), failures == 1)


class UploadedAssetsTests(unittest.TestCase):
    def test_actual_upload_validation(self):
        script = step_script("Create the draft release, or add the files to an existing one")
        start = script.index("import json, os\n")
        end = script.index("\nPYASSETS", start)
        python = script[start:end]
        for mutation in (None, "missing", "empty", "size", "duplicate", "published", "prerelease"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                dist = root / "evidence" / "dist"
                dist.mkdir(parents=True)
                (dist / "fixture.apk").write_bytes(b"signed fixture")
                asset = {"name": "fixture.apk", "size": len(b"signed fixture")}
                data = {"assets": [asset], "isDraft": True, "isPrerelease": True,
                        "url": "https://example.test/draft"}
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
                elif mutation == "prerelease":
                    data["isPrerelease"] = False
                (root / "uploaded.json").write_text(json.dumps(data))
                run = subprocess.run(["python3", "-c", python], cwd=root, capture_output=True, text=True,
                                     env={**os.environ, "GITHUB_STEP_SUMMARY": str(root / "summary"),
                                          "PRERELEASE": "true", "PYTHONOPTIMIZE": ""})
                self.assertEqual(run.returncode == 0, mutation is None, run.stderr)

    def test_existing_draft_gets_installing_notes_and_prerelease_flag(self):
        # A draft saved on the Releases page (or left by an earlier attempt) keeps
        # its text, gains the Installing section and takes the flag from the version.
        signing = step_script("Say how the installers are signed")
        publish = step_script("Create the draft release, or add the files to an existing one")
        gh = textwrap.dedent("""\
            #!/usr/bin/env python3
            import json, os, sys
            args = sys.argv[1:]
            with open(os.environ["CAPTURE"], "a") as capture:
                capture.write(json.dumps(args) + "\\n")
            if args[:2] == ["release", "view"] and "--jq" in args:
                print("Notes the owner wrote on the Releases page.")
            elif args[:2] == ["release", "view"]:
                dist = "evidence/dist/"
                assets = [{"name": n, "size": os.path.getsize(dist + n)}
                          for n in sorted(os.listdir(dist))]
                print(json.dumps({"isDraft": True, "url": "https://example.test/draft",
                                  "isPrerelease": os.environ["PRERELEASE"] == "true",
                                  "assets": assets}))
            """)
        for prerelease in ("true", "false"):
            with self.subTest(prerelease=prerelease), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "bin").mkdir()
                (root / "bin" / "gh").write_text(gh)
                (root / "bin" / "gh").chmod(0o755)
                guard = root / "scripts" / "security" / "release_evidence.py"
                guard.parent.mkdir(parents=True)
                guard.write_text('print("draft")\n')
                (root / "evidence" / "dist").mkdir(parents=True)
                (root / "evidence" / "dist" / "SHA256SUMS").write_text("fixture\n")
                (root / "notes.md").write_text("")
                env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                       "CAPTURE": str(root / "argv"), "GITHUB_STEP_SUMMARY": str(root / "summary"),
                       "GITHUB_REPOSITORY": "owner/repo", "RELEASE_TAG": "v1.0.4-rc.1",
                       "VERSION": "1.0.4-rc.1", "PRERELEASE": prerelease,
                       "WINDOWS_SIGNED": "false", "ANDROID_SIGNING": "test"}
                for script in (signing, publish):
                    run = subprocess.run(["bash", "-e", "-c", script], cwd=root, env=env,
                                         capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                calls = [json.loads(line) for line in (root / "argv").read_text().splitlines()]
                edits = [call for call in calls if call[:2] == ["release", "edit"]]
                self.assertEqual(edits, [["release", "edit", "v1.0.4-rc.1",
                                          "--notes-file", "body.md", f"--prerelease={prerelease}"]])
                self.assertFalse(any(call[:2] == ["release", "create"] for call in calls))
                body = (root / "body.md").read_text()
                self.assertTrue(body.startswith("Notes the owner wrote on the Releases page."))
                self.assertIn("## Installing", body)
                self.assertIn("**Run anyway**", body)
                # macOS 15 removed right-click > Open for apps that are not notarized.
                self.assertIn("**Open Anyway**", body)
                self.assertIn('xattr -dr com.apple.quarantine "/Applications/Ymer Desktop.app"',
                              body)

    def run_release_notes(self, root, existing=None, changelog_notes=""):
        """Run the two notes steps against a stub gh; returns the gh calls."""
        signing = step_script("Say how the installers are signed")
        publish = step_script("Create the draft release, or add the files to an existing one")
        gh = textwrap.dedent("""\
            #!/usr/bin/env python3
            import json, os, sys
            args = sys.argv[1:]
            with open(os.environ["CAPTURE"], "a") as capture:
                capture.write(json.dumps(args) + "\\n")
            if args[:2] == ["release", "view"] and "--jq" in args:
                sys.stdout.write(open("existing-body-fixture.md").read())
            elif args[:2] == ["release", "view"]:
                dist = "evidence/dist/"
                assets = [{"name": n, "size": os.path.getsize(dist + n)}
                          for n in sorted(os.listdir(dist))]
                print(json.dumps({"isDraft": True, "url": "https://example.test/draft",
                                  "isPrerelease": False, "assets": assets}))
            """)
        (root / "bin").mkdir()
        (root / "bin" / "gh").write_text(gh)
        (root / "bin" / "gh").chmod(0o755)
        guard = root / "scripts" / "security" / "release_evidence.py"
        guard.parent.mkdir(parents=True)
        guard.write_text(f'print("{"missing" if existing is None else "draft"}")\n')
        (root / "evidence" / "dist").mkdir(parents=True)
        (root / "evidence" / "dist" / "SHA256SUMS").write_text("fixture\n")
        (root / "notes.md").write_text(changelog_notes)
        (root / "existing-body-fixture.md").write_text(existing or "")
        (root / "argv").write_text("")
        env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
               "CAPTURE": str(root / "argv"), "GITHUB_STEP_SUMMARY": str(root / "summary"),
               "GITHUB_REPOSITORY": "owner/repo", "RELEASE_TAG": "v1.0.4", "VERSION": "1.0.4",
               "PRERELEASE": "false", "WINDOWS_SIGNED": "true", "ANDROID_SIGNING": "release"}
        for script in (signing, publish):
            run = subprocess.run(["bash", "-e", "-c", script], cwd=root, env=env,
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
        return [json.loads(line) for line in (root / "argv").read_text().splitlines()]

    def test_new_draft_marks_its_installing_section_so_a_retry_can_replace_it(self):
        start, end = "<!-- ymer-installing -->", "<!-- /ymer-installing -->"
        for notes in ("### Fixed\n\n- A bug.\n", ""):
            with self.subTest(notes=notes), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                calls = self.run_release_notes(root, changelog_notes=notes)
                create = next(call for call in calls if call[:2] == ["release", "create"])
                if notes:
                    self.assertIn("--notes-file", create)
                    body = (root / "body.md").read_text()
                    self.assertTrue(body.startswith("### Fixed"))
                else:
                    self.assertIn("--generate-notes", create)
                    body = create[create.index("--notes") + 1]
                self.assertEqual((body.count(start), body.count(end)), (1, 1))
                block = body.split(start, 1)[1].split(end, 1)[0]
                self.assertTrue(block.startswith("\n## Installing\n"))
                self.assertIn("sha256sum --check --ignore-missing SHA256SUMS", block)
                self.assertEqual(body.count("## Installing"), 1)

    def test_create_then_retry_leaves_one_installing_section(self):
        # The real sequence: this job creates the draft, then runs again on it.
        generated = "\n\n## What's Changed\n* A change\n"
        for notes in ("### Fixed\n\n- A bug.\n", ""):
            with self.subTest(notes=notes), tempfile.TemporaryDirectory() as temp:
                first, second = Path(temp, "first"), Path(temp, "second")
                first.mkdir()
                second.mkdir()
                calls = self.run_release_notes(first, changelog_notes=notes)
                create = next(call for call in calls if call[:2] == ["release", "create"])
                # GitHub puts its generated notes after the text given with --notes.
                created = ((first / "body.md").read_text() if notes
                           else create[create.index("--notes") + 1] + generated)
                self.run_release_notes(second, existing=created, changelog_notes=notes)
                body = (second / "body.md").read_text()
                self.assertEqual(body.count("## Installing"), 1, body)
                self.assertEqual(body.count("<!-- ymer-installing -->"), 1)
                self.assertIn("A bug." if notes else "A change", body)
                self.assertEqual(body.count("A bug."), 1 if notes else 0)

    def test_draft_without_a_description_gets_the_changelog_notes(self):
        notes = "### Fixed\n\n- A bug.\n"
        # Only white space, or nothing but this job's own Installing section.
        own = "<!-- ymer-installing -->\n## Installing\n\n- Old.\n<!-- /ymer-installing -->\n"
        for existing in ("\n", own):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                self.run_release_notes(root, existing=existing, changelog_notes=notes)
                body = (root / "body.md").read_text()
                self.assertTrue(body.startswith(notes), body)
                self.assertEqual(body.count("## Installing"), 1)
                self.assertNotIn("- Old.", body)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_release_notes(root, existing="My own notes.\n", changelog_notes=notes)
            body = (root / "body.md").read_text()
            self.assertTrue(body.startswith("My own notes."))
            self.assertNotIn("A bug.", body)

    def test_retry_replaces_the_installing_section_this_job_wrote(self):
        # WINDOWS_SIGNED is true in these runs: the stale "not code-signed" line must go.
        stale = ("## Installing\n\n- **Windows:** the installers are not code-signed.\n"
                 "- Check any download with `sha256sum --check SHA256SUMS` and "
                 "`gh attestation verify <file> --repo owner/repo`.\n")
        marked = "<!-- ymer-installing -->\n" + stale + "<!-- /ymer-installing -->\n"
        cases = {
            # --generate-notes puts the block first; a CHANGELOG body has it last.
            "unmarked first": stale + "\n## What's Changed\n* A change\n",
            "unmarked last": "### Fixed\n\n- A bug.\n\n" + stale,
            "marked": "### Fixed\n\n- A bug.\n\n" + marked,
        }
        for name, existing in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                calls = self.run_release_notes(root, existing=existing)
                self.assertFalse(any(call[:2] == ["release", "create"] for call in calls))
                body = (root / "body.md").read_text()
                self.assertEqual(body.count("## Installing"), 1, body)
                self.assertNotIn("not code-signed", body)
                self.assertIn("--ignore-missing", body)
                self.assertTrue("A change" in body or "A bug." in body)
                self.assertEqual(body.count("<!-- ymer-installing -->"), 1)

    def test_retry_keeps_an_installing_section_the_owner_wrote(self):
        own = "## Installing\n\nRun the setup file.\n\n## Notes\n\nText.\n"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_release_notes(root, existing=own)
            body = (root / "body.md").read_text()
            self.assertTrue(body.startswith(own.rstrip()))
            self.assertEqual(body.count("## Installing"), 2)


if __name__ == "__main__":
    unittest.main()
