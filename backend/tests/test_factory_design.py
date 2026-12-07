"""The design quality pass: design packs, the design system, the guide and the check."""

import json
import uuid

import pytest

from tests.test_factory import team  # noqa: F401 (fixture)
from tests.test_factory_build import _events
from tests.test_factory_ci import _build
from ymer.db import db_session
from ymer.factory import architecture
from ymer.factory.build import run_context
from ymer.factory.design import (
    check_design,
    contrast_ratio,
    css_tokens,
    design_report,
    parse_colour,
    ts_tokens,
)
from ymer.factory.fake import fake_architecture
from ymer.factory.fake_agent import task_files
from ymer.factory.packs import BUILTIN, PackError, load_pack
from ymer.factory.runner import work_once
from ymer.factory.stacks import STACKS
from ymer.models import FactoryFile

DESIGNED = {
    "static-web": "theme.css",
    "flask-react": "frontend/src/theme.css",
    "nextjs-web": "app/theme.css",
    "electron-desktop": "renderer/theme.css",
    "expo-mobile": "src/theme.ts",
}
NOT_DESIGNED = ("python-cli", "node-cli", "python-api", "go-api", "rust-cli", "dotnet-api")


def web_app(page: str, css: str = "", extra: dict | None = None) -> dict[str, str]:
    """A static-web app on the starter design system, with the given page and styles."""
    pack = STACKS["static-web"]
    return {**pack.design_files(), "index.html": page, "styles.css": css, **(extra or {})}


GOOD_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Trips</title>
  <link rel="stylesheet" href="theme.css">
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <main class="container">
    <h1>Upcoming trips</h1>
    <form class="form-row">
      <div class="field"><label for="where">Where to</label><input id="where" name="where"></div>
      <label class="field">Date <input type="date" name="date"></label>
      <button type="submit">Add trip</button>
      <button type="button" class="btn-ghost" aria-label="Close"><svg></svg></button>
    </form>
    <img src="logo.svg" alt="">
  </main>
</body>
</html>
"""


def messages(findings) -> str:
    return "\n".join(str(f) for f in findings)


# --- the packs ----------------------------------------------------------------------------


@pytest.mark.parametrize("key", list(DESIGNED))
def test_ui_stacks_carry_a_design_system_and_guide(key):
    pack = STACKS[key]
    assert pack.design["tokens"] == DESIGNED[key]
    assert set(pack.design_files()) == {DESIGNED[key]}
    assert "design" in pack.describe() and pack.describe()["design"] in ("web", "native")
    guide = pack.design_guide()
    assert DESIGNED[key] in guide and "empty" in guide.lower() and "4.5:1" in guide
    assert DESIGNED[key].rsplit("/", 1)[-1] in pack.layout


@pytest.mark.parametrize("key", NOT_DESIGNED)
def test_stacks_without_a_ui_have_no_design_step(key):
    pack = STACKS[key]
    assert pack.design is None and pack.design_files() == {} and pack.design_guide() == ""
    assert check_design({"x": "y"}, pack) is None


def test_older_pack_versions_keep_their_checks():
    # Factories pinned to the version before the design pass are not checked for design.
    for ref in ("static-web@1", "flask-react@2", "nextjs-web@1", "expo-mobile@1"):
        key, _, version = ref.partition("@")
        assert load_pack(BUILTIN / key / version, builtin=True).design is None


@pytest.mark.parametrize("key", ["nextjs-web", "electron-desktop", "expo-mobile"])
def test_reference_apps_pass_the_design_check(key):
    pack = STACKS[key]
    files = pack.reference_files("Trip planner")
    assert DESIGNED[key] in files  # the reference app is built on the design system
    report = design_report(files, pack)
    assert report.ok, report.text(pack)
    assert not report.warnings, report.text(pack)


@pytest.mark.parametrize("key", ["static-web", "flask-react"])
def test_demo_agent_apps_pass_the_design_check(key):
    pack = STACKS[key]
    files = {
        **pack.design_files(),
        **task_files(key, "Set up the project skeleton", "", True, "Trip planner", pack),
    }
    report = design_report(files, pack)
    assert report.ok, report.text(pack)


def test_demo_agent_links_the_theme_only_when_the_pack_has_one():
    v1 = load_pack(BUILTIN / "static-web" / "1", builtin=True)
    old = task_files("static-web", "Set up", "", True, "App", v1)["index.html"]
    new = task_files("static-web", "Set up", "", True, "App", STACKS["static-web"])["index.html"]
    assert "theme.css" not in old and "theme.css" in new


def _design_pack(tmp_path, design):
    folder = tmp_path / "static-web" / "9"
    import shutil

    shutil.copytree(BUILTIN / "static-web" / "2", folder)
    manifest = json.loads((folder / "pack.json").read_text())
    manifest["version"] = 9
    manifest["design"] = design
    (folder / "pack.json").write_text(json.dumps(manifest))
    return folder


@pytest.mark.parametrize(
    "design, message",
    [
        ({"system": "css"}, "design.system"),
        ({"system": "web", "guide": "nope.md", "starter": {}, "tokens": "x"}, "nope.md"),
        (
            {"system": "web", "guide": "design/GUIDE.md", "starter": {}, "tokens": "x"},
            "design.starter",
        ),
        (
            {
                "system": "web",
                "guide": "design/GUIDE.md",
                "starter": {".git/theme.css": "design/theme.css"},
                "tokens": ".git/theme.css",
            },
            ".git",
        ),
        (
            {
                "system": "web",
                "guide": "design/GUIDE.md",
                "starter": {"theme.css": "design/theme.css"},
                "tokens": "other.css",
            },
            "design.tokens",
        ),
        ({"system": "web", "extra": 1}, "design may hold"),
    ],
)
def test_bad_design_sections_are_refused(tmp_path, design, message):
    with pytest.raises(PackError, match=message.replace(".", r"\.")):
        load_pack(_design_pack(tmp_path, design))


# --- the build is told about design -------------------------------------------------------


def test_the_build_context_carries_the_design_guide():
    ctx = {"app": "Trips", "brief": "b", "architecture": "a"}
    designed = run_context(ctx, STACKS["flask-react"])
    assert "<design_guide>" in designed and "frontend/src/theme.css" in designed
    assert designed.index("<design_guide>") < designed.index("<brief>")
    assert "<design_guide>" not in run_context(ctx, STACKS["python-api"])


def test_architecture_asks_for_a_design_direction_and_cleans_it():
    schema = architecture.architecture_schema()
    assert "design" in schema["required"]
    assert "accent colour" in architecture.ARCHITECTURE_SYSTEM
    spec = {
        "design": {
            "personality": "calm and clinical",
            "accent_color": "#0E7C86",
            "neutrals": "Cool",
            "corners": "weird",
            "density": "compact",
            "screens": [{"name": "Patients", "purpose": "Find a patient", "states": "empty"}],
        }
    }
    arch = architecture.clean_architecture(spec, "flask-react")
    assert arch["design"] == {
        "personality": "calm and clinical",
        "accent_color": "#0e7c86",
        "neutrals": "cool",
        "corners": "",
        "density": "compact",
        "screens": [{"name": "Patients", "purpose": "Find a patient", "states": "empty"}],
    }
    bad = architecture.clean_architecture({"design": {"accent_color": "red"}}, "flask-react")
    assert bad["design"]["accent_color"] == ""
    # A stack without a UI keeps no design direction.
    assert architecture.clean_architecture(spec, "python-api")["design"]["personality"] == ""


def test_the_architecture_document_shows_the_design_direction():
    arch = architecture.clean_architecture(
        json.loads(
            fake_architecture(
                {"brief": "## Features\n### Must have\n- Show the list of trips: name, date"}
            )
        ),
        "static-web",
    )
    assert arch["design"]["accent_color"] == "#4f46e5"
    text = repr(architecture.architecture_blocks(arch, None))
    assert "Design direction" in text and "Accent colour: #4f46e5" in text
    assert "Show the list of trips" in text
    cli = architecture.clean_architecture(
        json.loads(fake_architecture({"brief": "A command line tool", "stack": "python-cli"})),
        "python-cli",
    )
    assert "Design direction" not in repr(architecture.architecture_blocks(cli, None))


# --- the check ------------------------------------------------------------------------------


def test_contrast_maths():
    assert parse_colour("#fff") == (1.0, 1.0, 1.0)
    assert parse_colour("rgb(0, 0, 0)") == (0.0, 0.0, 0.0)
    assert parse_colour("var(--x)") is None
    assert contrast_ratio((1, 1, 1), (0, 0, 0)) == pytest.approx(21)
    assert contrast_ratio(parse_colour("#777777"), parse_colour("#ffffff")) == pytest.approx(
        4.48, abs=0.01
    )


def test_tokens_are_read_for_both_palettes():
    light, dark = css_tokens(STACKS["static-web"].design_files()["theme.css"])
    assert light["text"] == "#15171c" and dark["text"] == "#eceef3"
    light, dark = ts_tokens(STACKS["expo-mobile"].design_files()["src/theme.ts"])
    assert light["textmuted"] == "#5a606c" and dark["onaccent"] == "#0e1015"


def test_a_well_built_page_passes():
    report = design_report(web_app(GOOD_PAGE), STACKS["static-web"])
    assert report.ok, report.text(STACKS["static-web"])


def test_a_generic_page_fails_with_what_to_fix():
    page = """<html><head><title></title><link rel="stylesheet" href="styles.css"></head>
<body><input placeholder="Search"><button><svg></svg></button><img src="x.png">
<p>Lorem ipsum dolor sit amet</p><script>alert('saved')</script></body></html>"""
    css = """button:focus { outline: none; }
.a { color: #111; } .b { color: #222; } .c { color: #333; } .d { color: #444; }
.e { color: #555; } .f { color: #666; } .g { color: #777; } .h { color: #888; }
.i { color: #999; } .j { color: #aaa; } .k { color: #bbb; } .l { color: #ccc; }
.m { background: rgb(1, 2, 3); font-size: 13px; }
#app { margin: 0; }
"""
    pack = STACKS["static-web"]
    report = design_report(web_app(page, css), pack)
    assert not report.ok
    found = messages(report.problems)
    assert "lang" in found
    assert "viewport" in found
    assert "<img> has no alt" in found
    assert "<input> has no label" in found
    assert "<button> has no text" in found
    assert "removes the focus outline" in found
    assert "lorem ipsum" in found
    assert "Nothing in the app loads the design system" in found
    assert "13 literal colours" in found
    warned = messages(report.warnings)
    assert "font-size 13px" in warned and "alert() dialogs" in warned
    assert "#app" not in warned  # an id selector is not a colour
    step = check_design(web_app(page, css), pack)
    assert step["status"] == "failed" and step["exit_code"] == 1 and step["key"] == "design"
    assert "Problems (these fail the check)" in step["output"]


def test_a_few_literal_colours_only_warn():
    css = ".brand { color: #123456; }\n.x { border-color: rgb(1 2 3); }\n"
    report = design_report(web_app(GOOD_PAGE, css), STACKS["static-web"])
    assert report.ok
    assert "2 literal colours" in messages(report.warnings)
    assert "styles.css:1: literal colour #123456" in messages(report.warnings)


def test_low_contrast_tokens_fail():
    pack = STACKS["static-web"]
    files = web_app(GOOD_PAGE)
    files["theme.css"] = files["theme.css"].replace(
        "--color-text-muted: #5a606c;", "--color-text-muted: #aaaaaa;", 1
    )
    report = design_report(files, pack)
    assert not report.ok
    assert "textmuted (#aaaaaa) on bg" in messages(report.problems)
    assert "light palette" in messages(report.problems)


def test_a_deleted_design_system_fails():
    files = web_app(GOOD_PAGE)
    del files["theme.css"]
    report = design_report(files, STACKS["static-web"])
    assert "design system file is missing" in messages(report.problems)


def test_jsx_labels_and_buttons():
    pack = STACKS["flask-react"]
    good = """import './theme.css';
export function Form({ id }: { id: string }) {
  return (
    <form>
      <label htmlFor="name">Name</label>
      <input id="name" value={name} onChange={(e) => setName(e.target.value)} />
      <label htmlFor={`qty-${id}`}>Quantity</label>
      <input id={`qty-${id}`} type="number" />
      <input type="hidden" name="x" />
      <button type="submit">{saving ? 'Saving' : 'Save'}</button>
      <button aria-label="Remove" onClick={() => remove(id)}><TrashIcon /></button>
    </form>
  );
}
"""
    files = {**pack.design_files(), "frontend/src/Form.tsx": good}
    report = design_report(files, pack)
    assert report.ok, report.text(pack)
    bad = good.replace('<label htmlFor="name">Name</label>', "").replace('aria-label="Remove" ', "")
    report = design_report({**pack.design_files(), "frontend/src/Form.tsx": bad}, pack)
    found = messages(report.problems)
    assert "Form.tsx:6: <input> has no label" in found
    assert "<button> has no text" in found


def test_tests_and_the_back_end_are_not_read_as_ui():
    pack = STACKS["flask-react"]
    files = {
        **pack.design_files(),
        "frontend/src/main.tsx": "import './theme.css';\n",
        "frontend/src/App.tsx": "export default () => <h1>Trips</h1>;\n",
        "frontend/src/App.test.tsx": "render(<input />); const c = '#ff0000';\n",
        "backend/app/static/x.js": "const c = '#00ff00';\n",
        "frontend/node_modules/x/index.js": "<img src='x'>",
    }
    report = design_report(files, pack)
    assert report.ok and not report.warnings, report.text(pack)


def test_native_screens():
    pack = STACKS["expo-mobile"]
    good = """import { Pressable, Text, TextInput, View } from 'react-native';
import { useTheme } from '../theme';
export function Add() {
  const { colors } = useTheme();
  return (
    <View>
      <Text accessibilityRole="header">Log a workout</Text>
      <TextInput accessibilityLabel="Workout name" />
      <Pressable accessibilityRole="button" onPress={save}><Text>Save workout</Text></Pressable>
    </View>
  );
}
"""
    files = {**pack.design_files(), "src/screens/Add.tsx": good}
    report = design_report(files, pack)
    assert report.ok and not report.warnings, report.text(pack)
    bad = (
        good.replace(' accessibilityLabel="Workout name"', "")
        .replace("<Text>Save workout</Text>", "")
        .replace("import { useTheme } from '../theme';", "")
        + "const styles = { a: { color: '#ff0000' } };\n"
    )
    report = design_report({**pack.design_files(), "src/screens/Add.tsx": bad}, pack)
    found = messages(report.problems)
    assert "<TextInput> has no accessibilityLabel" in found
    assert "<Pressable> has no text" in found
    assert "Nothing in the app loads the design system" in found
    assert "literal colour #ff0000" in messages(report.warnings)


# --- a whole build on a designed stack ----------------------------------------------------


@pytest.mark.parametrize("stack", ["static-web", "flask-react"])
def test_a_build_adds_the_design_system_and_the_checks_read_the_ui(app, client, team, stack):  # noqa: F811
    data = _build(app, client, team, stack=stack)
    h = team.viewer.headers
    run = data["build"]["latest_run"]
    events = _events(client, team, run["id"])["events"]
    added = [e for e in events if e["title"] == "Added the design system"]
    assert len(added) == 1 and DESIGNED[stack] in added[0]["detail"]
    # The first task is still the setup task, though the design system came first.
    assert events.index(added[0]) < next(i for i, e in enumerate(events) if e["kind"] == "task")
    paths = [f["path"] for f in client.get(f"{team.url}/files", headers=h).get_json()["files"]]
    assert DESIGNED[stack] in paths

    latest = data["checks"]["latest"]
    keys = [s["key"] for s in latest["steps"]]
    assert keys[:5] == ["lint", "build", "test", "smoke", "design"]
    design = latest["steps"][4]
    assert design["status"] == "passed", latest
    assert latest["status"] == "passed"

    # A rebuild keeps a palette the app tuned: the starter never overwrites it.
    with app.app_context():
        row = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), DESIGNED[stack]))
        row.content = row.content.replace("#4f46e5", "#0e7c86")
        db_session.commit()
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code in (202, 409)
    if resp.status_code == 202:
        work_once(app)
    content = client.get(
        f"{team.url}/files/content", query_string={"path": DESIGNED[stack]}, headers=h
    ).get_json()["content"]
    assert "#0e7c86" in content


def test_a_failing_design_check_blocks_the_release_and_opens_a_fix(app, client, team):  # noqa: F811
    _build(app, client, team, stack="static-web")
    h = team.editor.headers
    with app.app_context():
        row = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), "index.html"))
        row.content = row.content.replace(' lang="en"', "").replace("<h1>", "<img src='x.png'><h1>")
        db_session.commit()
    assert client.post(f"{team.url}/checks", headers=h).status_code == 202
    while work_once(app):
        pass
    data = client.get(team.url, headers=h).get_json()["factory"]
    latest = data["checks"]["latest"]
    assert latest["status"] == "failed"
    design = next(s for s in latest["steps"] if s["key"] == "design")
    assert design["status"] == "failed"
    assert data["checks"]["release_blocker"]
    detail = client.get(f"{team.url}/checks/{latest['number']}", headers=h).get_json()["run"]
    output = next(s for s in detail["steps"] if s["key"] == "design")["output"]
    assert "<html> has no lang" in output and "<img> has no alt" in output
