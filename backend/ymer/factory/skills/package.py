"""Ymer's skills as a plugin that Claude Code and Codex can install (roadmap YM-06-02).

The canonical skills stay in ``builtin/`` (``SKILL.md`` + ``evals.json``). This module
turns them into one plugin folder that both clients read:

    plugins/
      .claude-plugin/marketplace.json      Claude Code marketplace
      .agents/plugins/marketplace.json     Codex marketplace
      ymer-skills/
        .claude-plugin/plugin.json         Claude Code manifest
        .codex-plugin/plugin.json          Codex manifest
        README.md
        skills/<name>/SKILL.md             shared by both clients

Each client gets the same ``SKILL.md`` file, so the instructions cannot drift apart
between vendors: only the two small manifests differ. The vendor ``SKILL.md`` keeps the
front matter both clients require (``name`` and ``description``; the trigger is folded
into the description, which is what both clients read to decide when to load a skill)
and moves the skill's contract (inputs, outputs, stop) into the body.

The files are generated, never edited by hand: ``flask factory-skills-package`` writes
them, and ``--check`` (run by the tests) fails when the committed copy is out of date.
"""

import json
from pathlib import Path

from ymer.factory.skills import Skill

PLUGIN = "ymer-skills"
MARKETPLACE = "ymer"
DESCRIPTION = (
    "Ymer's build playbooks (planning, implementation, architecture, security review, "
    "test gaps, handoff) for working on an app Ymer built or on any repository."
)
AUTHOR = {"name": "Ymer"}
# Ymer's build agent has its own tools; outside Ymer the playbook says what they mean.
TOOL_NOTE = (
    "> This playbook comes from Ymer's build agent. Where it names one of Ymer's tools, "
    "use your own equivalent: `list_files` and `read_file` read the repository, "
    "`write_file` edits a file, `run_tests` runs the project's tests, and `finish_task` "
    'with outcome "blocked" means stop and say exactly what is missing.'
)


def plugin_version(skills: list[Skill] | tuple[Skill, ...]) -> str:
    """A version that changes whenever any skill does: 1.<sum of skill versions>.<count>."""
    return f"1.{sum(s.version for s in skills)}.{len(skills)}"


def _yaml_text(value: str) -> str:
    """A YAML double-quoted scalar (JSON strings are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def skill_md(skill: Skill) -> str:
    description = f"{skill.description} Use when: {skill.when}"
    return (
        "---\n"
        f"name: {skill.name}\n"
        f"description: {_yaml_text(description)}\n"
        "---\n\n"
        f"# {skill.name}\n\n"
        f"{TOOL_NOTE}\n\n"
        f"- **Inputs:** {skill.inputs}\n"
        f"- **Outputs:** {skill.outputs}\n"
        f"- **Stop when:** {skill.stop}\n\n"
        f"{skill.body.strip()}\n\n"
        f"<!-- Generated from Ymer's {skill.name} skill, version {skill.version} "
        f"({skill.digest}). Do not edit: run `flask factory-skills-package`. -->\n"
    )


def _json(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _readme(skills: list[Skill] | tuple[Skill, ...]) -> str:
    rows = "\n".join(f"- **{s.name}**: {s.description}" for s in skills)
    return f"""# Ymer skills

{DESCRIPTION}

These are the same playbooks Ymer's own build agent loads, packaged for Claude Code and
Codex. Each skill says when to use it, what it works from, what it produces and when it
is finished.

{rows}

## Install

Claude Code:

```sh
claude plugin marketplace add <path or URL of this repository's plugins folder>
claude plugin install {PLUGIN}@{MARKETPLACE}
```

Codex:

```sh
codex plugin marketplace add <path of this repository's plugins folder>
codex plugin add {PLUGIN}@{MARKETPLACE}
```

The files are generated from `backend/ymer/factory/skills/builtin/` by
`flask factory-skills-package`; change the skills there, not here.
"""


def plugin_files(skills: list[Skill] | tuple[Skill, ...]) -> dict[str, str]:
    """Every file of the plugins folder, by path relative to it."""
    version = plugin_version(skills)
    files: dict[str, str] = {
        ".claude-plugin/marketplace.json": _json(
            {
                "name": MARKETPLACE,
                "description": "Skills from Ymer for Claude Code.",
                "owner": AUTHOR,
                "plugins": [
                    {
                        "name": PLUGIN,
                        "source": f"./{PLUGIN}",
                        "description": DESCRIPTION,
                        "version": version,
                    }
                ],
            }
        ),
        ".agents/plugins/marketplace.json": _json(
            {
                "name": MARKETPLACE,
                "plugins": [{"name": PLUGIN, "source": {"source": "local", "path": f"./{PLUGIN}"}}],
            }
        ),
        f"{PLUGIN}/.claude-plugin/plugin.json": _json(
            {
                "name": PLUGIN,
                "version": version,
                "description": DESCRIPTION,
                "author": AUTHOR,
                "keywords": ["ymer", "planning", "security", "testing"],
            }
        ),
        f"{PLUGIN}/.codex-plugin/plugin.json": _json(
            {
                "name": PLUGIN,
                "version": version,
                "description": DESCRIPTION,
                "keywords": ["ymer", "planning", "security", "testing"],
                "skills": "./skills/",
            }
        ),
        f"{PLUGIN}/README.md": _readme(skills),
    }
    for skill in skills:
        files[f"{PLUGIN}/skills/{skill.name}/SKILL.md"] = skill_md(skill)
    return files


def write(root: Path, skills: list[Skill] | tuple[Skill, ...]) -> list[str]:
    """Write the plugins folder under ``root``; remove skill folders no longer offered.
    Returns the paths written."""
    files = plugin_files(skills)
    skills_dir = root / PLUGIN / "skills"
    if skills_dir.is_dir():
        keep = {s.name for s in skills}
        for old in skills_dir.iterdir():
            if old.is_dir() and old.name not in keep:
                for f in old.iterdir():
                    f.unlink()
                old.rmdir()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return sorted(files)


def stale(root: Path, skills: list[Skill] | tuple[Skill, ...]) -> list[str]:
    """Paths under ``root`` that differ from what would be generated, are missing, or
    should not be there (a skill folder that is no longer offered)."""
    files = plugin_files(skills)
    out = [
        rel
        for rel, text in files.items()
        if not (root / rel).is_file() or (root / rel).read_text(encoding="utf-8") != text
    ]
    skills_dir = root / PLUGIN / "skills"
    if skills_dir.is_dir():
        names = {s.name for s in skills}
        out += [f"{PLUGIN}/skills/{p.name}/" for p in skills_dir.iterdir() if p.name not in names]
    return sorted(out)
