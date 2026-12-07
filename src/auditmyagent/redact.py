"""Strip secrets and cap sizes before anything is written to disk."""

from __future__ import annotations

import re
from typing import Any

MASK = "[REDACTED]"
DEFAULT_MAX_LEN = 4000

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), MASK),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{10,}"), MASK),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), MASK),
    # Prefixed tokens: AuditMyAgent (amk_), Daytona (dtn_), Stripe (sk_live_), ...
    (re.compile(r"\b[a-z]{2,10}_(?:live_|test_)?[A-Za-z0-9]{32,}\b"), MASK),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), MASK),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), MASK),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), MASK),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), MASK),
    (re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._\-~+/]{16,}=*"), r"\1 " + MASK),
    (
        re.compile(
            r"(?i)\b((?:api[_-]?key|secret|password|passwd|access[_-]?key|auth[_-]?token)"
            r"[\"']?\s*[=:]\s*[\"']?)[^\s\"',}]{6,}"
        ),
        r"\1" + MASK,
    ),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1" + MASK + "@"),  # user:pass@host
]  # fmt: skip


def redact_text(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len] + f"…[truncated {len(text) - max_len} chars]"


def redact(value: Any, max_len: int = DEFAULT_MAX_LEN, _depth: int = 0) -> Any:
    """Recursively redact strings in dicts and lists, capping long strings."""
    if _depth > 20:
        return "[too deep]"
    if isinstance(value, str):
        return truncate(redact_text(value), max_len)
    if isinstance(value, dict):
        return {k: redact(v, max_len, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, max_len, _depth + 1) for v in value]
    return value
