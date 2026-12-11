"""The skills plugin for Claude Code and Codex (roadmap YM-06-02).

The plugin is generated from the canonical skills; these tests keep the committed copy in
step with them and check its shape. That the real clients discover it is checked by
scripts/check-skill-plugin.sh (CI job "Skills plugin"), with pinned client versions."""

import json
from pathlib import Path

from ymer.factory.skills import BUILTIN, catalog, parse_skill
from ymer.factory.skills.package import PLUGIN, plugin_files, skill_md, stale, write

PLUGINS = Path(__file__).resolve().parents[2] / "plugins"


def test_the_committed_plugin_matches_the_skills():
    assert stale(PLUGINS, catalog(None)) == [], "run: flask factory-skills-package"


def test_both_clients_read_one_copy_of_each_skill():
    skills = catalog(None)
    files = plugin_files(skills)
    claude = json.loads(files[f"{PLUGIN}/.claude-plugin/plugin.json"])
    codex = json.loads(files[f"{PLUGIN}/.codex-plugin/plugin.json"])
    assert claude["name"] == codex["name"] == PLUGIN
    assert claude["version"] == codex["version"]
    assert codex["skills"] == "./skills/"  # Codex needs a ./ path; Claude reads skills/
    skill_files = [p for p in files if p.endswith("/SKILL.md")]
    assert sorted(skill_files) == sorted(f"{PLUGIN}/skills/{s.name}/SKILL.md" for s in skills)
    codex_market = json.loads(files[".agents/plugins/marketplace.json"])
    claude_market = json.loads(files[".claude-plugin/marketplace.json"])
    assert codex_market["plugins"][0]["source"]["path"] == f"./{PLUGIN}"
    assert claude_market["plugins"][0]["source"] == f"./{PLUGIN}"


def test_a_vendor_skill_keeps_the_whole_contract():
    skill = next(s for s in catalog(None) if s.name == "security-review")
    text = skill_md(skill)
    head, _, body = text[4:].partition("\n---\n")
    meta = dict(line.split(": ", 1) for line in head.splitlines())
    assert set(meta) == {"name", "description"}  # what both clients require
    assert meta["name"] == skill.name
    description = json.loads(meta["description"])
    assert skill.description in description and skill.when in description
    for part in (skill.inputs, skill.outputs, skill.stop, skill.body.strip()):
        assert part in body
    assert skill.digest in body


def test_a_changed_skill_makes_the_plugin_stale(tmp_path):
    skills = list(catalog(None))
    write(tmp_path, skills)
    assert stale(tmp_path, skills) == []
    source = (BUILTIN / "planning" / "SKILL.md").read_text()
    changed = parse_skill(source.replace("version: 1", "version: 2"), "planning", builtin=True)
    skills = [changed if s.name == "planning" else s for s in skills]
    behind = stale(tmp_path, skills)
    assert f"{PLUGIN}/skills/planning/SKILL.md" in behind
    assert f"{PLUGIN}/.claude-plugin/plugin.json" in behind  # the version moved too
    # A skill that is no longer offered is removed, not left behind.
    write(tmp_path, [s for s in skills if s.name != "handoff"])
    assert not (tmp_path / PLUGIN / "skills" / "handoff").exists()
