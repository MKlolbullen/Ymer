"""The tools of one build run, and the one place their calls are allowed or denied.

Every tool a model can call during a build is a :class:`Tool` in the run's
:class:`Toolbox`: the built-in file and sandbox tools, ``use_skill`` and each connector
tool. Drivers only see the definitions; every call comes back here, where it is
checked against the tool's schema, against the run's policy (a connector the factory no
longer allows is refused at once, mid-build) and then handed to the tool's handler.

Each tool says what it does (:class:`Effect`), so the policy and the run log can tell a
read from a change from something that leaves Ymer.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ymer.factory.runtime import schema
from ymer.factory.runtime.protocol import ToolCall, ToolResult


class Effect(StrEnum):
    READ = "read"  # reads the app's files or a skill
    WRITE = "write"  # changes the app's files
    EXEC = "exec"  # runs a command in the sandbox
    CONTROL = "control"  # finish_task: handled by the build loop itself
    EXTERNAL_READ = "external_read"  # a connector tool an admin marked as read-only
    EXTERNAL_WRITE = "external_write"  # a connector tool that may change things outside


Handler = Callable[[ToolCall], ToolResult]
# Why a call to this tool is not allowed right now, or None.
Gate = Callable[["Tool"], str | None]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    source: str  # builtin, skill or connector
    effect: Effect
    handler: Handler | None = None
    connector: str | None = None  # the connector's id, for connector tools

    def definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


class Toolbox:
    def __init__(self, tools: Iterable[Tool], *, gate: Gate | None = None) -> None:
        self.tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self.tools:
                raise ValueError(f"Two tools are called {tool.name!r}.")
            self.tools[tool.name] = tool
        self.gate = gate

    def definitions(self) -> list[dict[str, Any]]:
        """For the driver. finish_task stays last, where drivers put their cache marks."""
        ordered = sorted(self.tools.values(), key=lambda t: t.effect is Effect.CONTROL)
        return [t.definition() for t in ordered]

    def validate(self, name: str, data: Any) -> str | None:
        tool = self.tools.get(name)
        if tool is None:
            return f"There is no tool called {name!r}."
        if not isinstance(data, dict):
            return "The tool input must be a JSON object."
        return schema.check(tool.input_schema, data)

    def denied(self, name: str) -> str | None:
        """Why this tool may not run now, or None. Unknown tools are always denied."""
        tool = self.tools.get(name)
        if tool is None:
            return f"There is no tool called {name!r}."
        return self.gate(tool) if self.gate else None

    def call(self, call: ToolCall) -> ToolResult:
        if call.error:
            return ToolResult(call.id, call.error, is_error=True)
        # Inputs are checked again here: a driver may not have checked them.
        problem = self.validate(call.name, call.input)
        if problem:
            return ToolResult(call.id, problem, is_error=True)
        reason = self.denied(call.name)
        if reason:
            return ToolResult(call.id, f"This tool is not allowed: {reason}", is_error=True)
        tool = self.tools[call.name]
        if tool.handler is None:
            return ToolResult(call.id, f"{call.name} is not run as a tool.", is_error=True)
        return tool.handler(call)

    def by_source(self, source: str) -> list[Tool]:
        return [t for t in self.tools.values() if t.source == source]

    def by_connector(self, connector_id: str) -> list[Tool]:
        return [t for t in self.tools.values() if t.connector == connector_id]
