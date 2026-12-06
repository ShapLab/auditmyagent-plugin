"""Claude Code hook payloads -> ``AuditEvent``.

Reference: https://code.claude.com/docs/en/hooks
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from auditmyagent import gitinfo, schema, targets, transcript
from auditmyagent.schema import Actor, AuditEvent, Rationale, Repo, ToolCall

HARNESS = "claude-code"

EVENT_MAP = {
    "SessionStart": schema.SESSION_START,
    "UserPromptSubmit": schema.PROMPT,
    "PostToolUse": schema.TOOL_CALL,
    "PostToolUseFailure": schema.TOOL_FAILURE,
    "SubagentStart": schema.SUBAGENT_START,
    "SubagentStop": schema.SUBAGENT_STOP,
    "Stop": schema.TURN_END,
    "SessionEnd": schema.SESSION_END,
}

# Payload fields kept as event details, per event.
DETAIL_KEYS = (
    "source",
    "reason",
    "last_assistant_message",
    "stop_hook_active",
    "error",
    "is_interrupt",
)


def to_event(
    payload: dict[str, Any],
    *,
    repo_lookup: Callable[[str | None], Repo | None] = gitinfo.repo_info,
    user_lookup: Callable[[str | None], str | None] = gitinfo.current_user,
) -> AuditEvent | None:
    event = EVENT_MAP.get(payload.get("hook_event_name", ""))
    if event is None:
        return None

    cwd = payload.get("cwd")
    repo = repo_lookup(cwd)
    entries = transcript.load(payload.get("transcript_path"))

    tool = target = rationale = change = None
    if event in (schema.TOOL_CALL, schema.TOOL_FAILURE):
        name = payload.get("tool_name") or "unknown"
        tool_input = payload.get("tool_input")
        use_id = payload.get("tool_use_id")
        ctx = (
            transcript.context_for_tool(entries, use_id)
            if use_id
            else transcript.latest_model(entries)
        )
        failed = event == schema.TOOL_FAILURE
        response = payload.get("error") if failed else payload.get("tool_response")
        change, response = file_change(response)
        tool = ToolCall(
            name=name,
            use_id=use_id,
            input=tool_input,
            response=response,
            duration_ms=payload.get("duration_ms"),
            succeeded=not failed,
        )
        target = targets.resolve(name, tool_input, cwd, repo, response)
        description = (
            tool_input.get("description") if isinstance(tool_input, dict) else None
        )
        rationale = Rationale(
            prompt=ctx.prompt, reasoning=ctx.reasoning, description=description
        )
    else:
        ctx = transcript.latest_model(entries)
        if event == schema.PROMPT and payload.get("prompt"):
            rationale = Rationale(prompt=payload["prompt"])

    details = {k: payload[k] for k in DETAIL_KEYS if k in payload} or None

    actor = Actor(
        harness=HARNESS,
        harness_version=ctx.harness_version,
        model=payload.get("model") or ctx.model,
        effort=_effort(payload.get("effort")),
        permission_mode=payload.get("permission_mode"),
        agent_id=payload.get("agent_id"),
        agent_type=payload.get("agent_type"),
        user=user_lookup(cwd),
    )
    return AuditEvent(
        event=event,
        session_id=payload.get("session_id") or "unknown",
        actor=actor,
        cwd=cwd,
        prompt_id=payload.get("prompt_id"),
        repo=repo,
        tool=tool,
        target=target,
        rationale=rationale,
        change=change,
        details=details,
    )


# Bulky copies of file contents that the patch already captures.
_FILE_COPY_KEYS = ("originalFile", "structuredPatch", "content", "gitDiff")


def file_change(response: Any) -> tuple[dict[str, Any] | None, Any]:
    """Pull a unified-diff ``change`` out of an Edit/Write response.

    Returns ``(change, slimmed_response)``. Responses without a
    ``structuredPatch`` are returned unchanged.
    """
    if not isinstance(response, dict) or not isinstance(
        response.get("structuredPatch"), list
    ):
        return None, response
    lines: list[str] = []
    additions = deletions = 0
    for hunk in response["structuredPatch"]:
        if not isinstance(hunk, dict):
            continue
        lines.append(
            f"@@ -{hunk.get('oldStart')},{hunk.get('oldLines')} "
            f"+{hunk.get('newStart')},{hunk.get('newLines')} @@"
        )
        for line in hunk.get("lines") or []:
            lines.append(line)
            if line.startswith("+"):
                additions += 1
            elif line.startswith("-"):
                deletions += 1
    change: dict[str, Any] = {
        "patch": "\n".join(lines),
        "additions": additions,
        "deletions": deletions,
    }
    if response.get("type") == "create":
        change["created"] = True
    slim = {k: v for k, v in response.items() if k not in _FILE_COPY_KEYS}
    return change, slim


def _effort(value: Any) -> str | None:
    if isinstance(value, dict):  # tolerate {"level": "high"} shapes
        value = value.get("level")
    return str(value) if value not in (None, "") else None
