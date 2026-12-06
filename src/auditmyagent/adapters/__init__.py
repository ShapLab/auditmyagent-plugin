"""Per-harness adapters: hook payload in, ``AuditEvent`` out."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from auditmyagent.adapters import claude_code
from auditmyagent.schema import AuditEvent

ADAPTERS: dict[str, Callable[[dict[str, Any]], AuditEvent | None]] = {
    "claude-code": claude_code.to_event,
}
