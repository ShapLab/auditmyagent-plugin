"""The harness-agnostic audit record.

Every adapter turns a harness-specific hook payload into an ``AuditEvent``.
Code is not special: a file edit, a docs page update and a database write are
all just a ``Target`` with a URI, a kind and an operation.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1

# Normalized event names, shared by every harness.
SESSION_START = "session_start"
PROMPT = "prompt"
TOOL_CALL = "tool_call"
TOOL_FAILURE = "tool_failure"
SUBAGENT_START = "subagent_start"
SUBAGENT_STOP = "subagent_stop"
TURN_END = "turn_end"
SESSION_END = "session_end"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Actor:
    """Who made the change: the harness, model and human behind it."""

    harness: str
    harness_version: str | None = None
    model: str | None = None
    effort: str | None = None
    permission_mode: str | None = None
    agent_id: str | None = None
    agent_type: str | None = None
    user: str | None = None


@dataclass
class Repo:
    root: str
    branch: str | None = None
    commit: str | None = None
    remote: str | None = None


@dataclass
class Target:
    """What was touched.

    ``uri`` examples: ``git://github.com/acme/app/src/x.py``,
    ``mintlify://shaplab/why-now``, ``notion://page/<id>``, ``shell:///repo``.
    """

    uri: str
    kind: str  # file | shell | mcp | web | agent | tool
    operation: str  # read | write | execute | unknown
    system: str | None = None  # git | mintlify | notion | github | <mcp server>


@dataclass
class ToolCall:
    name: str
    use_id: str | None = None
    input: Any = None
    response: Any = None
    duration_ms: int | None = None
    succeeded: bool | None = None


@dataclass
class Rationale:
    """Why the agent did it, taken from the prompt and the transcript."""

    prompt: str | None = None
    reasoning: list[str] = field(default_factory=list)
    description: str | None = None  # the agent's own label for the tool call


@dataclass
class AuditEvent:
    event: str
    session_id: str
    actor: Actor
    cwd: str | None = None
    prompt_id: str | None = None
    repo: Repo | None = None
    tool: ToolCall | None = None
    target: Target | None = None
    rationale: Rationale | None = None
    change: dict[str, Any] | None = None  # e.g. {"patch", "additions", "deletions"}
    details: dict[str, Any] | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    timestamp: str = field(default_factory=_now)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return _drop_none(asdict(self))


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_none(v) for v in value]
    return value
