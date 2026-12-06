"""Skills: short, versioned playbooks the build agent can load when a task calls for one.

A skill is a folder with a ``SKILL.md`` and an ``evals.json``::

    ---
    name: security-review
    version: 1
    description: One line: what the skill is for.
    when: When to load it (the trigger the model reads).
    inputs: What it works from.
    outputs: What it produces.
    stop: When it is finished.
    default: true
    ---
    The playbook itself, in Markdown.

``evals.json`` holds trigger cases, ``{"cases": [{"task": ..., "detail": ..., "use":
true}]}``, at least one task that should load the skill and one that should not.
``flask factory-skill-eval`` asks a model which skill it would load for each case.

The build agent sees only each skill's name, description and trigger (in the run's
context, cached), and loads the full playbook with the ``use_skill`` tool when it needs
it, so unused skills cost a line each. Skills ship with Ymer (``builtin/``); an admin can
add folders with ``YMER_FACTORY_SKILL_DIRS``. A build stores the text of the skills it
was started with, so a retry or a later server change never swaps a skill mid-build.
"""

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

BUILTIN = Path(__file__).resolve().parent / "builtin"
MAX_BODY = 20_000
MAX_SKILLS = 30
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_FIELDS = ("name", "version", "description", "when", "inputs", "outputs", "stop", "default")
_REQUIRED = ("name", "version", "description", "when", "inputs", "outputs", "stop")


class SkillError(ValueError):
    """A skill folder is not valid; the message names the folder and the problem."""


@dataclass(frozen=True)
class Skill:
    name: str
    version: int
    description: str
    when: str
    inputs: str
    outputs: str
    stop: str
    default: bool
    body: str
    digest: str
    builtin: bool
    cases: tuple[dict, ...] = ()

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "when": self.when,
            "default": self.default,
            "builtin": self.builtin,
        }

    def pinned(self) -> dict[str, Any]:
        """What a build stores: enough to run the skill again exactly as it was."""
        return {
            "name": self.name,
            "version": self.version,
            "digest": self.digest,
            "description": self.description,
            "when": self.when,
            "body": self.text(),
        }

    def text(self) -> str:
        """The playbook as the agent reads it, with its contract at the top."""
        return (
            f"# Skill: {self.name} (version {self.version})\n\n"
            f"Use when: {self.when}\nInputs: {self.inputs}\nOutputs: {self.outputs}\n"
            f"Stop when: {self.stop}\n\n{self.body.strip()}\n"
        )


def parse_skill(text: str, where: str, *, builtin: bool = False) -> Skill:
    if not text.startswith("---\n"):
        raise SkillError(f"{where}: SKILL.md must start with a --- front matter block.")
    head, sep, body = text[4:].partition("\n---\n")
    if not sep:
        raise SkillError(f"{where}: the front matter block is not closed with ---.")
    meta: dict[str, str] = {}
    for n, line in enumerate(head.splitlines(), 2):
        if not line.strip():
            continue
        key, colon, value = line.partition(":")
        key = key.strip()
        if not colon or key not in _FIELDS:
            raise SkillError(f"{where}: line {n} is not one of {', '.join(_FIELDS)}.")
        if key in meta:
            raise SkillError(f"{where}: {key} appears twice.")
        meta[key] = value.strip()
    missing = [k for k in _REQUIRED if not meta.get(k)]
    if missing:
        raise SkillError(f"{where}: missing {', '.join(missing)}.")
    if not _NAME.match(meta["name"]):
        raise SkillError(f"{where}: names are 1-40 lowercase letters, digits and dashes.")
    if not meta["version"].isdigit() or int(meta["version"]) < 1:
        raise SkillError(f"{where}: version must be a whole number from 1.")
    if meta.get("default", "false") not in ("true", "false"):
        raise SkillError(f"{where}: default must be true or false.")
    if not body.strip():
        raise SkillError(f"{where}: the skill has no instructions after the front matter.")
    if len(body) > MAX_BODY:
        raise SkillError(f"{where}: the instructions are over {MAX_BODY} characters.")
    for key in ("description", "when"):
        if len(meta[key]) > 300:
            raise SkillError(f"{where}: {key} is over 300 characters.")
    return Skill(
        name=meta["name"],
        version=int(meta["version"]),
        description=meta["description"],
        when=meta["when"],
        inputs=meta["inputs"],
        outputs=meta["outputs"],
        stop=meta["stop"],
        default=meta.get("default") == "true",
        body=body,
        digest="sha256:" + hashlib.sha256(text.encode()).hexdigest(),
        builtin=builtin,
    )


def parse_cases(text: str, where: str) -> tuple[dict, ...]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SkillError(f"{where}: evals.json is not valid JSON: {exc}") from exc
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise SkillError(f"{where}: evals.json needs a non-empty list under 'cases'.")
    out = []
    for n, case in enumerate(cases, 1):
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("task"), str)
            or not case["task"].strip()
            or not isinstance(case.get("use"), bool)
            or not isinstance(case.get("detail", ""), str)
            or set(case) - {"task", "detail", "use"}
        ):
            raise SkillError(
                f"{where}: evals.json case {n} needs task (text), use (true or false) and "
                "may have detail (text)."
            )
        out.append({"task": case["task"], "detail": case.get("detail", ""), "use": case["use"]})
    if not any(c["use"] for c in out) or all(c["use"] for c in out):
        raise SkillError(
            f"{where}: evals.json needs a task that should load the skill and one that should not."
        )
    return tuple(out)


def load_skill(folder: Path, *, builtin: bool = False) -> Skill:
    where = str(folder)
    skill_md, evals = folder / "SKILL.md", folder / "evals.json"
    if not skill_md.is_file():
        raise SkillError(f"{where}: no SKILL.md.")
    if not evals.is_file():
        raise SkillError(f"{where}: no evals.json (every skill needs trigger cases).")
    skill = parse_skill(skill_md.read_text(encoding="utf-8"), where, builtin=builtin)
    if skill.name != folder.name:
        raise SkillError(f"{where}: the folder must be named after the skill ({skill.name}).")
    cases = parse_cases(evals.read_text(encoding="utf-8"), where)
    return Skill(**{**skill.__dict__, "cases": cases})


def _folders(root: Path) -> Iterable[Path]:
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))


@lru_cache(maxsize=4)
def catalog(extra_dirs: str | None = None) -> tuple[Skill, ...]:
    """Every skill this server offers: the built-in ones, then the admin's folders."""
    skills = [load_skill(f, builtin=True) for f in _folders(BUILTIN)]
    for raw in (extra_dirs or "").split(","):
        if not raw.strip():
            continue
        root = Path(raw.strip())
        if not root.is_dir():
            raise SkillError(f"YMER_FACTORY_SKILL_DIRS: {root} is not a folder.")
        skills.extend(load_skill(f) for f in _folders(root))
    seen: set[str] = set()
    for s in skills:
        if s.name in seen:
            raise SkillError(f"Two skills are called {s.name!r}.")
        seen.add(s.name)
    if len(skills) > MAX_SKILLS:
        raise SkillError(f"A server can offer at most {MAX_SKILLS} skills.")
    return tuple(skills)


def skills_for(settings: Any) -> tuple[Skill, ...]:
    """The catalog, or nothing when skills are turned off (YMER_FACTORY_SKILLS=false)."""
    if not getattr(settings, "factory_skills", True):
        return ()
    return catalog(getattr(settings, "factory_skill_dirs", None))


def index_text(pinned: list[dict]) -> str:
    """The lines the agent reads to decide which skill to load (part of the run context)."""
    lines = [f"- {s['name']}: {s['description']} Use when: {s['when']}" for s in pinned]
    return (
        "<skills>\nPlaybooks you can load with the use_skill tool. Load one when its "
        "'Use when' fits the current task, before you start on that part, and follow it. "
        "Do not load skills that do not fit.\n" + "\n".join(lines) + "\n</skills>"
    )
