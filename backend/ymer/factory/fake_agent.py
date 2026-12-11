"""A scripted stand-in for the build agent, used with ``YMER_AI_PROVIDER=fake``.

It writes a small, real-looking module and a test for each task, runs the tests, and
finishes, so the whole build flow (log, files, task statuses, budgets, stopping) can be
developed and tested without a model. The code it writes is a placeholder: each task
becomes a function that describes the feature, not an implementation of it.
"""

import re
from html import escape
from typing import Any

from ymer.factory.agent import AgentTurn, ToolCall, ToolResult
from ymer.factory.packs import Pack, pack_for
from ymer.factory.runtime.protocol import Capability, SessionSpec, Usage
from ymer.factory.stacks import STACKS

# Stacks the demo agent writes code for itself; other stacks bring their own templates.
BUILT_IN = {"static-web", "python-cli", "node-cli", "python-api", "flask-react"}


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:limit].strip("_")
    return s or "feature"


def _py_module(title: str, detail: str, name: str) -> str:
    doc = f'"""{title}.\n\n{detail}\n"""' if detail else f'"""{title}."""'
    return (
        f"{doc}\n\n\ndef {name}() -> dict:\n"
        f'    """What this part of the app does (placeholder written by the demo agent)."""\n'
        f'    return {{"feature": {title!r}, "ready": True}}\n'
    )


def _py_test(module: str, name: str, title: str) -> str:
    return (
        f"from {module} import {name}\n\n\n"
        f"def test_{name}_is_ready():\n"
        f"    result = {name}()\n"
        f'    assert result["feature"] == {title!r}\n'
        f'    assert result["ready"] is True\n'
    )


def task_files(
    stack: str, title: str, detail: str, setup: bool, app: str, pack: Pack | None = None
) -> dict[str, str]:
    """``pack`` is the run's pinned pack; without it, the newest pack of ``stack``."""
    name = slug(title)
    own = pack if pack is not None and pack.key == stack else STACKS.get(stack)
    # Packs with a design system get it before the first task; link it only then.
    theme = '  <link rel="stylesheet" href="theme.css">\n' if own and own.design else ""
    if stack == "static-web":
        if setup:
            return {
                "index.html": (
                    '<!doctype html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n'
                    '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
                    f"  <title>{escape(app)}</title>\n{theme}"
                    '  <link rel="stylesheet" href="styles.css">\n'
                    '</head>\n<body>\n  <main class="app-main container container-narrow">\n'
                    f'    <h1>{escape(app)}</h1>\n    <div id="app" class="card"></div>\n'
                    "  </main>\n"
                    '  <script type="module" src="src/main.mjs"></script>\n</body>\n</html>\n'
                ),
                "styles.css": "/* The app's own styles, built from the tokens in theme.css. */\n",
                "src/main.mjs": f"document.querySelector('#app').textContent = {app!r};\n",
                "tests/setup.test.mjs": (
                    "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
                    "import { readFile } from 'node:fs/promises';\n\n"
                    "test('the page loads the app module', async () => {\n"
                    "  const html = await readFile(new URL('../index.html', import.meta.url), "
                    "'utf8');\n  assert.match(html, /src\\/main\\.mjs/);\n});\n"
                ),
            }
        fn = re.sub(r"_(\w)", lambda m: m.group(1).upper(), name)
        return {
            f"src/{name}.mjs": (
                f"// {title}.\nexport function {fn}() {{\n"
                f"  return {{ feature: {title!r}, ready: true }};\n}}\n"
            ),
            f"tests/{name}.test.mjs": (
                "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
                f"import {{ {fn} }} from '../src/{name}.mjs';\n\n"
                f"test('{name} is ready', () => {{\n  assert.equal({fn}().ready, true);\n}});\n"
            ),
        }
    if stack == "python-cli":
        if setup:
            return {
                "pyproject.toml": (
                    f'[project]\nname = "{slug(app)}"\nversion = "0.1.0"\n'
                    'requires-python = ">=3.12"\n\n[project.scripts]\n'
                    f'{slug(app).replace("_", "-")} = "app.cli:main"\n\n'
                    '[tool.pytest.ini_options]\npythonpath = ["src"]\n'
                ),
                "src/app/__init__.py": f'"""{app}."""\n',
                "src/app/cli.py": (
                    '"""Command-line entry point."""\n\nimport argparse\n\n\n'
                    "def main(argv: list[str] | None = None) -> int:\n"
                    f"    parser = argparse.ArgumentParser(prog={slug(app)!r})\n"
                    "    parser.parse_args(argv)\n"
                    f"    print({app!r})\n    return 0\n"
                ),
                "tests/test_cli.py": (
                    "from app.cli import main\n\n\ndef test_main_runs(capsys):\n"
                    "    assert main([]) == 0\n    assert capsys.readouterr().out.strip()\n"
                ),
            }
        return {
            f"src/app/{name}.py": _py_module(title, detail, name),
            f"tests/test_{name}.py": _py_test(f"app.{name}", name, title),
        }
    if stack == "node-cli":
        usage = f"Usage: {slug(app).replace('_', '-')} [options]"
        if setup:
            return {
                "package.json": (
                    f'{{\n  "name": "{slug(app).replace("_", "-")}",\n  "version": "0.1.0",\n'
                    '  "type": "module",\n'
                    f'  "bin": {{ "{slug(app).replace("_", "-")}": "bin/cli.mjs" }},\n'
                    '  "scripts": { "test": "node --test \'tests/**/*.test.mjs\'" }\n}\n'
                ),
                "bin/cli.mjs": (
                    "#!/usr/bin/env node\nimport { parseArgs } from 'node:util';\n\n"
                    "export function main(argv = process.argv.slice(2)) {\n"
                    "  const { values } = parseArgs({\n"
                    "    args: argv,\n    allowPositionals: true,\n"
                    "    options: { help: { type: 'boolean', short: 'h' } },\n  });\n"
                    "  if (values.help) {\n"
                    f"    console.log({usage!r});\n"
                    "    return 0;\n  }\n"
                    f"  console.log({app!r});\n  return 0;\n}}\n\n"
                    "if (import.meta.url === `file://${process.argv[1]}`) {\n"
                    "  process.exitCode = main();\n}\n"
                ),
                "tests/cli.test.mjs": (
                    "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
                    "import { main } from '../bin/cli.mjs';\n\n"
                    "test('the command runs', () => {\n  assert.equal(main([]), 0);\n});\n"
                ),
            }
        fn = re.sub(r"_(\w)", lambda m: m.group(1).upper(), name)
        return {
            f"src/{name}.mjs": (
                f"// {title}.\nexport function {fn}() {{\n"
                f"  return {{ feature: {title!r}, ready: true }};\n}}\n"
            ),
            f"tests/{name}.test.mjs": (
                "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
                f"import {{ {fn} }} from '../src/{name}.mjs';\n\n"
                f"test('{name} is ready', () => {{\n  assert.equal({fn}().ready, true);\n}});\n"
            ),
        }
    if stack == "python-api":
        if setup:
            return {
                "pyproject.toml": (
                    f'[project]\nname = "{slug(app)}"\nversion = "0.1.0"\n'
                    'requires-python = ">=3.12"\ndependencies = ["fastapi", "sqlalchemy"]\n'
                ),
                "app/__init__.py": f'"""{app}."""\n',
                "app/main.py": (
                    '"""The API."""\n\nfrom fastapi import FastAPI\n\n'
                    f"app = FastAPI(title={app!r})\n\n\n"
                    '@app.get("/health")\ndef health() -> dict:\n    return {"status": "ok"}\n'
                ),
                "tests/conftest.py": (
                    "import sys\nfrom pathlib import Path\n\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
                ),
                "tests/test_health.py": (
                    "from fastapi.testclient import TestClient\n\nfrom app.main import app\n\n\n"
                    "def test_health():\n"
                    '    assert TestClient(app).get("/health").json() == {"status": "ok"}\n'
                ),
            }
        return {
            f"app/{name}.py": _py_module(title, detail, name),
            f"tests/test_{name}.py": _py_test(f"app.{name}", name, title),
        }
    if stack not in BUILT_IN and (pack is not None or stack in STACKS):
        pack = pack if pack is not None and pack.key == stack else STACKS[stack]
        if setup and pack.reference_files(app):
            return pack.reference_files(app)
        if not setup and pack.manifest.get("feature"):
            camel = re.sub(r"_(\w)", lambda m: m.group(1).upper(), name)
            camel = camel if camel[0].isalpha() else f"feature{camel}"
            return pack.feature_files(name=camel, title=title, detail=detail, app=app)
    # flask-react
    if setup:
        return {
            "backend/app/__init__.py": (
                '"""The API, and the built front end on the same port."""\n\n'
                "from pathlib import Path\n\nfrom flask import Flask\n\n"
                'STATIC = Path(__file__).resolve().parent.parent / "static"\n\n\n'
                "def create_app() -> Flask:\n"
                '    app = Flask(__name__, static_folder=str(STATIC), static_url_path="")\n\n'
                '    @app.get("/api/health")\n    def health():\n'
                '        return {"status": "ok"}\n\n'
                '    @app.get("/")\n    def index():\n'
                '        if (STATIC / "index.html").is_file():\n'
                '            return app.send_static_file("index.html")\n'
                f'        return {{"app": {app!r}}}\n\n'
                "    return app\n"
            ),
            "backend/tests/conftest.py": (
                "import sys\nfrom pathlib import Path\n\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
            ),
            "backend/tests/test_health.py": (
                "from app import create_app\n\n\ndef test_health():\n"
                "    client = create_app().test_client()\n"
                '    assert client.get("/api/health").json == {"status": "ok"}\n'
            ),
            "frontend/package.json": (
                f'{{\n  "name": "{slug(app).replace("_", "-")}",\n  "private": true,\n'
                '  "type": "module",\n'
                '  "scripts": { "build": "mkdir -p dist && cp index.html dist/index.html" }\n}\n'
            ),
            "frontend/index.html": (
                f'<!doctype html>\n<html lang="en">\n<head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{escape(app)}</title></head>\n<body>\n<h1>{escape(app)}</h1>\n"
                '<p id="status">Checking the API...</p>\n<script>\n'
                "fetch('/api/health').then((r) => r.json()).then((d) => {\n"
                "  document.getElementById('status').textContent = 'API: ' + d.status;\n"
                "});\n</script>\n</body>\n</html>\n"
            ),
            "frontend/src/main.tsx": (
                ("import './theme.css';\n" if theme else "")
                + "import App from './App';\n\nexport default App;\n"
            ),
            "frontend/src/App.tsx": (
                f"export default function App() {{\n  return <h1>{app}</h1>;\n}}\n"
            ),
        }
    return {
        f"backend/app/{name}.py": _py_module(title, detail, name),
        f"backend/tests/test_{name}.py": _py_test(f"app.{name}", name, title),
    }


SKILL_HINT = re.compile(r"\bskill:([a-z0-9][a-z0-9-]*)")


class FakeAgent:
    """Scripted turns: look, write, test, finish (or report blocked if tests fail).

    A task whose detail says ``skill:<name>`` makes it load that skill first, when the run
    offers it, so the skill path can be followed without a model.
    """

    capabilities = frozenset({Capability.TOOLS, Capability.PARALLEL_TOOLS, Capability.USAGE})

    @classmethod
    def from_spec(cls, chat: Any, spec: SessionSpec) -> "Any":
        if spec.script.get("role") in ("reviewer", "evaluator"):
            return FakeReviewer(spec.script)
        return cls(spec.script, spec)

    def __init__(self, script: dict[str, Any], spec: SessionSpec | None = None) -> None:
        self.task = script.get("task") or {}
        offered = {t["name"]: t for t in spec.tools} if spec else {}
        skill_tool = offered.get("use_skill")
        names = (
            skill_tool["input_schema"]["properties"]["name"].get("enum", []) if skill_tool else []
        )
        wanted = SKILL_HINT.findall(self.task.get("detail") or "")
        self.skills = [n for n in wanted if n in names]
        title = self.task.get("title") or "Task"
        stack = script.get("stack") or "flask-react"
        self.files = task_files(
            stack,
            title,
            self.task.get("detail") or "",
            setup=bool(script.get("setup")),
            app=script.get("app") or "App",
            pack=pack_for(script.get("stack_pack"), stack) if script.get("stack_pack") else None,
        )
        self.phase = 0
        self.last: list[ToolResult] = []
        self.n = 0

    def _id(self) -> str:
        self.n += 1
        return f"fake_{self.n}"

    def step(self) -> AgentTurn:
        if self.skills:
            name = self.skills.pop(0)
            return AgentTurn(
                f"Loading the {name} skill.",
                [ToolCall(self._id(), "use_skill", {"name": name})],
                "tool_use",
                300,
                usage=Usage(input=300),
            )
        self.phase += 1
        tokens = 1200
        if self.phase == 1:
            return AgentTurn(
                "Looking at what is there.",
                [ToolCall(self._id(), "list_files", {})],
                "tool_use",
                tokens,
            )
        if self.phase == 2:
            calls = [
                ToolCall(self._id(), "write_file", {"path": p, "content": c})
                for p, c in self.files.items()
            ]
            return AgentTurn(f"Writing {len(calls)} file(s).", calls, "tool_use", tokens)
        if self.phase == 3:
            return AgentTurn(
                "Running the tests.", [ToolCall(self._id(), "run_tests", {})], "tool_use", tokens
            )
        if self.phase == 4:
            passed = bool(self.last) and self.last[-1].content.startswith("Tests passed")
            outcome = "done" if passed else "blocked"
            summary = (
                f"Added {', '.join(sorted(self.files))}; tests pass."
                if passed
                else "The tests failed and the demo agent cannot fix code."
            )
            return AgentTurn(
                "",
                [ToolCall(self._id(), "finish_task", {"outcome": outcome, "summary": summary})],
                "tool_use",
                tokens,
            )
        return AgentTurn("Done.", [], "end_turn", 0)

    def add_results(self, results: list[ToolResult]) -> None:
        self.last = results

    def nudge(self, text: str) -> None:
        pass


# A file holding this marker is rejected by the demo reviewer (for tests and demos).
REJECT_MARKER = "YMER-REVIEW-REJECT"


class FakeReviewer:
    """The demo model in a review role (``ymer.factory.review``): it lists the files, the
    test evaluator runs the tests, and both submit a verdict. The evaluator rejects when
    the tests fail; the reviewer rejects a file that holds :data:`REJECT_MARKER`."""

    capabilities = FakeAgent.capabilities

    def __init__(self, script: dict[str, Any]) -> None:
        self.role = script["role"]
        self.files: dict[str, str] = script.get("files") or {}
        self.phase = 0
        self.last: list[ToolResult] = []
        self.tests_ok: bool | None = None

    def step(self) -> AgentTurn:
        self.phase += 1
        if self.phase == 1:
            return AgentTurn(
                "Looking at the files.", [ToolCall("rv_1", "list_files", {})], "tool_use", 400
            )
        if self.phase == 2 and self.role == "evaluator":
            return AgentTurn(
                "Running the tests.", [ToolCall("rv_2", "run_tests", {})], "tool_use", 400
            )
        if self.role == "evaluator" and self.tests_ok is None:
            self.tests_ok = bool(self.last) and self.last[-1].content.startswith("Tests passed")
        findings: list[dict] = []
        if self.role == "evaluator" and not self.tests_ok:
            findings.append(
                {"severity": "blocker", "path": "", "message": "The test suite does not pass."}
            )
        if self.role == "reviewer":
            for path, content in sorted(self.files.items()):
                for n, line in enumerate(content.splitlines(), 1):
                    if REJECT_MARKER in line:
                        findings.append(
                            {
                                "severity": "major",
                                "path": path,
                                "line": n,
                                "message": "This line is marked as not ready to ship.",
                            }
                        )
        verdict = "reject" if findings else "approve"
        summary = (
            "The demo reviewer found problems."
            if findings
            else "The demo reviewer found nothing to stop this release."
        )
        return AgentTurn(
            "",
            [
                ToolCall(
                    "rv_3",
                    "submit_review",
                    {"verdict": verdict, "summary": summary, "findings": findings},
                )
            ],
            "tool_use",
            400,
        )

    def add_results(self, results: list[ToolResult]) -> None:
        self.last = results

    def nudge(self, text: str) -> None:
        pass
