"""The contracts between a build and the model driving it.

A *driver* is one way of talking to a model with tools: Claude over the Messages API,
any OpenAI-style server over Chat Completions, OpenAI's Responses API (the Codex models),
or the scripted demo agent. A build opens a
*session* (one conversation per task) from a :class:`SessionSpec` and steps it: each
:class:`AgentTurn` carries the model's text, its :class:`ToolCall` requests and the
:class:`Usage` it cost. The build runs the calls through the run's toolbox
(``ymer.factory.runtime.toolbox``), never the driver, so every driver gets the same tools
under the same policy.

Ids a provider hands out (tool call ids, message ids) are opaque strings that stay inside
the session: Ymer never uses them as keys for runs, tasks or files.

Every task ends in one of the :class:`Outcome` terminal states.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from ymer.ai.providers import AiError


class Capability(StrEnum):
    TOOLS = "tools"  # calls tools (needed for every build)
    PARALLEL_TOOLS = "parallel_tools"  # several tool calls in one turn
    STREAMING = "streaming"  # streams long replies instead of waiting for them whole
    PROMPT_CACHE = "prompt_cache"  # reuses the unchanging start of the conversation
    THINKING = "thinking"  # reasons before answering
    USAGE = "usage"  # reports what each turn cost


class UnsupportedFeature(AiError):
    """A build needs something this driver cannot do."""


class Outcome(StrEnum):
    """How one task's conversation ended."""

    DONE = "done"  # finish_task "done" after the tests passed
    BLOCKED = "blocked"  # finish_task "blocked": the agent says it cannot be done
    STOPPED = "stopped"  # a person pressed Stop
    OUT_OF_STEPS = "out_of_steps"  # the task, or the whole run, used its turns
    OUT_OF_BUDGET = "out_of_budget"  # the run, or the workspace, used its tokens
    NO_PROGRESS = "no_progress"  # the model stopped calling tools, even after a nudge
    REFUSED = "refused"  # the model declined to go on
    ERROR = "error"  # the provider failed (key, rate limit, network, bad answer)


@dataclass(frozen=True)
class Usage:
    """What one turn cost. ``reported`` is False when the provider sent no usage and the
    counts are estimated from the size of the conversation (never taken as zero)."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    reported: bool = True

    # Cached input is billed at a fraction of fresh input by every provider that
    # reports it; counted at a tenth, as the token budgets always have.
    CACHE_READ_WEIGHT = 10

    @property
    def weighted(self) -> int:
        """The tokens counted against build budgets."""
        return (
            self.input + self.output + self.cache_write + self.cache_read // self.CACHE_READ_WEIGHT
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "input": self.input,
            "output": self.output,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
            "reported": self.reported,
        }


@dataclass
class ToolCall:
    id: str  # opaque, from the provider
    name: str
    input: dict
    # Set when the input was invalid; the call is not run and the error is sent back.
    error: str | None = None


@dataclass
class AgentTurn:
    text: str
    calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"  # end_turn, tool_use, max_tokens or pause_turn
    tokens: int = 0  # weighted, as counted against budgets
    usage: Usage | None = None
    # The model version the provider says answered (e.g. a dated snapshot), when it says.
    model_version: str | None = None


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class SessionSpec:
    """Everything a driver needs to open one task's conversation."""

    system: str
    context: str  # the same for every task of a run, so drivers may cache it
    first: str  # the task message
    tools: list[dict]  # {"name", "description", "input_schema"}
    validate: Any = None  # (name, input) -> error or None; drivers mark bad calls with it
    requires: frozenset[Capability] = frozenset({Capability.TOOLS})
    script: dict[str, Any] = field(default_factory=dict)  # the demo agent only


class AgentSession(Protocol):
    def step(self) -> AgentTurn: ...

    def add_results(self, results: list[ToolResult]) -> None: ...

    def nudge(self, text: str) -> None:
        """Add a user message (used when the model stops without finishing)."""
        ...


class Driver(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def open(self, spec: SessionSpec) -> AgentSession: ...


def require(driver_name: str, has: frozenset[Capability], needs: frozenset[Capability]) -> None:
    missing = sorted(needs - has)
    if missing:
        raise UnsupportedFeature(
            f"Builds cannot use {driver_name}: it does not support {', '.join(missing)}."
        )
