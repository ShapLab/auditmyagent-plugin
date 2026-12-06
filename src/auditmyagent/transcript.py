"""Read a Claude Code session transcript to recover the "why" of a tool call.

Transcripts are JSONL files where each line is a message. For a given
``tool_use_id`` we walk back to the user prompt that started the turn and keep
whatever the agent said or thought along the way.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

TAIL_BYTES = 4 * 1024 * 1024  # only the end of long transcripts is relevant
MAX_REASONING_ITEMS = 5


@dataclass
class ToolContext:
    prompt: str | None = None
    reasoning: list[str] = field(default_factory=list)
    model: str | None = None
    harness_version: str | None = None


def load(path: str | None, tail_bytes: int = TAIL_BYTES) -> list[dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return []
    entries: list[dict[str, Any]] = []
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        start = max(0, size - tail_bytes)
        fh.seek(start)
        if start:
            fh.readline()  # skip the partial first line
        for raw in fh:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def _blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _is_human_prompt(entry: dict[str, Any]) -> bool:
    if entry.get("type") != "user" or entry.get("isMeta"):
        return False
    blocks = _blocks(entry)
    return bool(blocks) and not any(b.get("type") == "tool_result" for b in blocks)


def _prompt_text(entry: dict[str, Any]) -> str:
    return "\n".join(
        b.get("text", "") for b in _blocks(entry) if b.get("type") == "text"
    ).strip()


def _thoughts(blocks: list[dict[str, Any]]) -> list[str]:
    out = []
    for b in blocks:
        text = b.get("text") if b.get("type") == "text" else None
        if b.get("type") == "thinking":
            text = b.get("thinking")
        if text and text.strip():
            out.append(text.strip())
    return out


def latest_model(entries: list[dict[str, Any]]) -> ToolContext:
    for entry in reversed(entries):
        if entry.get("type") == "assistant":
            return ToolContext(
                model=(entry.get("message") or {}).get("model"),
                harness_version=entry.get("version"),
            )
    return ToolContext()


def context_for_tool(entries: list[dict[str, Any]], tool_use_id: str) -> ToolContext:
    idx = None
    for i in range(len(entries) - 1, -1, -1):
        entry = entries[i]
        if entry.get("type") != "assistant":
            continue
        if any(
            b.get("type") == "tool_use" and b.get("id") == tool_use_id
            for b in _blocks(entry)
        ):
            idx = i
            break
    if idx is None:
        # The harness may not have flushed this tool_use yet when the hook
        # runs, so fall back to the turn in progress: the latest prompt and
        # whatever the agent said since.
        return _current_turn(entries)

    hit = entries[idx]
    ctx = ToolContext(
        model=(hit.get("message") or {}).get("model"),
        harness_version=hit.get("version"),
    )

    # Text and thinking in the same message, before the tool_use block.
    own: list[dict[str, Any]] = []
    for b in _blocks(hit):
        if b.get("type") == "tool_use":
            break
        own.append(b)
    reasoning = _thoughts(own)

    for entry in reversed(entries[:idx]):
        if _is_human_prompt(entry):
            ctx.prompt = _prompt_text(entry) or None
            break
        if entry.get("type") == "assistant":
            reasoning = _thoughts(_blocks(entry)) + reasoning

    ctx.reasoning = reasoning[-MAX_REASONING_ITEMS:]
    return ctx


def _current_turn(entries: list[dict[str, Any]]) -> ToolContext:
    ctx = latest_model(entries)
    reasoning: list[str] = []
    for entry in reversed(entries):
        if _is_human_prompt(entry):
            ctx.prompt = _prompt_text(entry) or None
            break
        if entry.get("type") == "assistant":
            reasoning = _thoughts(_blocks(entry)) + reasoning
    ctx.reasoning = reasoning[-MAX_REASONING_ITEMS:]
    return ctx
