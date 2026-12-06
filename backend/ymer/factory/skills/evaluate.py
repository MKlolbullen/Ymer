"""Do models load the right skill? Each skill's ``evals.json`` cases, asked of a model.

For every case the model gets the skill index (as in a build), the case's task and two
tools, ``use_skill`` and ``finish_task``, and is asked to load a skill that fits before
starting, or to finish if none does. One model turn per case. A case passes when the
skill it belongs to was loaded exactly when the case says it should be.
"""

from dataclasses import dataclass, field
from typing import Any

from ymer.ai.providers import ChatProvider
from ymer.factory.agent import TOOLS_BY_NAME, start_session
from ymer.factory.skills import Skill, index_text

SYSTEM_NOTE = (
    "This is the first turn of a build task. If one or more skills fit the task, call "
    'use_skill for each now. If none fits, call finish_task with outcome "blocked" and '
    'the summary "no skill". Do not do the task itself.'
)


@dataclass
class CaseResult:
    skill: str
    task: str
    expected: bool
    loaded: list[str] = field(default_factory=list)
    tokens: int = 0

    @property
    def passed(self) -> bool:
        return (self.skill in self.loaded) == self.expected


def skill_tool(names: list[str]) -> dict:
    return {
        "name": "use_skill",
        "description": "Load one of the skills listed in <skills>.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": names}},
            "required": ["name"],
            "additionalProperties": False,
        },
    }


def run_trigger_eval(chat: ChatProvider, skills: list[Skill]) -> dict[str, Any]:
    pinned = [s.pinned() for s in skills]
    tools = [skill_tool([s.name for s in skills]), TOOLS_BY_NAME["finish_task"]]
    results: list[CaseResult] = []
    for skill in skills:
        for case in skill.cases:
            first = f"{SYSTEM_NOTE}\n\nCurrent task: {case['task']}"
            if case["detail"]:
                first += f"\nDetail: {case['detail']}"
            session = start_session(
                chat,
                context=index_text(pinned),
                first=first,
                script={"task": {"title": case["task"], "detail": case["detail"]}},
                tools=tools,
            )
            turn = session.step()
            loaded = [
                c.input.get("name")
                for c in turn.calls
                if c.name == "use_skill" and not c.error and isinstance(c.input, dict)
            ]
            results.append(CaseResult(skill.name, case["task"], case["use"], loaded, turn.tokens))
    per_skill: dict[str, dict[str, int]] = {}
    for r in results:
        row = per_skill.setdefault(r.skill, {"cases": 0, "passed": 0})
        row["cases"] += 1
        row["passed"] += int(r.passed)
    return {
        "model": chat.model,
        "provider": chat.name,
        "cases": len(results),
        "passed": sum(r.passed for r in results),
        "tokens": sum(r.tokens for r in results),
        "skills": per_skill,
        "results": [
            {
                "skill": r.skill,
                "task": r.task,
                "expected": r.expected,
                "loaded": r.loaded,
                "passed": r.passed,
            }
            for r in results
        ],
    }
