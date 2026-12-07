"""An MCP server for asking questions about the audit trail.

``auditmyagent mcp`` speaks MCP over stdio (newline-delimited JSON-RPC) so any
agent can answer "which agent changed the pricing doc to $20, and why?" by
calling a few read-only tools against the AuditMyAgent API. The agent's own
model does the language part; nothing here calls an LLM.

Standard library only, like the rest of the plugin: the server ships inside it
and runs with plain ``python3``.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import IO, Any

from auditmyagent import __version__, account
from auditmyagent.remote import load_config

DEFAULT_PROTOCOL = "2025-06-18"
TIMEOUT_SECONDS = 15.0

INSTRUCTIONS = """\
AuditMyAgent records what AI agents did across code, docs, tickets and other
tools: who (harness, model, person), what (the target and the change) and why
(the prompt and the agent's reasoning). Use these tools to answer questions
like "which agent changed the pricing page to $20?" or "what has touched
auth.py this week?". Start with search_changes for text that was added or
removed, or find_targets to resolve a name to target URIs, then
target_history, blame, session_trail and get_event to dig in. Cite event ids.

If the user isn't signed in, or asks to sign up, connect, join their team or
invite someone, use sign_in with their email (a teammate at a work domain
their org opened joins it automatically), ask them for the 6-digit code
from the email, then verify_code. Never ask the user for an API key or put
one in the conversation: verify_code saves it on this machine."""


class ToolError(Exception):
    """A problem to report back to the model as a failed tool call."""


Getter = Callable[[str, dict[str, Any]], Any]


def api_get(path: str, params: dict[str, Any]) -> Any:
    config = load_config()
    if not config:
        raise ToolError(
            "Not signed in to AuditMyAgent. Use sign_in with the user's email."
        )
    query = urllib.parse.urlencode(
        {k: v for k, v in params.items() if v not in (None, "", False)}
    )
    url = f"{config.api_url}{path}" + (f"?{query}" if query else "")
    req = urllib.request.Request(
        url,
        headers={
            "authorization": f"Bearer {config.api_key}",
            "user-agent": f"auditmyagent/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read()).get("error")
        except (ValueError, AttributeError):
            message = None
        raise ToolError(f"API error {exc.code}: {message or exc.reason}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ToolError(f"Could not reach the AuditMyAgent API: {exc}") from None


# --- presenting events compactly --------------------------------------------


def _clip(text: Any, n: int) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _why(record: dict[str, Any]) -> str | None:
    rationale = record.get("rationale") or {}
    reasoning = rationale.get("reasoning") or []
    if isinstance(reasoning, list):
        reasoning = " ".join(r for r in reasoning if isinstance(r, str))
    return _clip(rationale.get("description"), 300) or _clip(reasoning, 400)


def compact(item: dict[str, Any]) -> dict[str, Any]:
    """One API event as the few fields a model needs to answer who/what/why."""
    record = item.get("record") or {}
    actor = record.get("actor") or {}
    tool = record.get("tool") or {}
    change = record.get("change") or {}
    out: dict[str, Any] = {
        "id": item.get("id"),
        "time": item.get("timestamp"),
        "session": item.get("session_id"),
        "harness": actor.get("harness"),
        "model": actor.get("model"),
        "user": actor.get("user"),
        "tool": item.get("tool_name"),
        "target": item.get("target_uri"),
        "operation": item.get("operation"),
        "failed": tool.get("succeeded") is False or None,
        "prompt": _clip((record.get("rationale") or {}).get("prompt"), 300),
        "why": _why(record),
        "lines": f"+{change['additions']} -{change['deletions']}"
        if "additions" in change
        else None,
        "match": {k: v for k, v in (item.get("match") or {}).items() if v} or None,
        "truncated": item.get("truncated") or None,
    }
    return {k: v for k, v in out.items() if v is not None}


def _events(page: dict[str, Any]) -> dict[str, Any]:
    return {
        "events": [compact(e) for e in page.get("events") or []],
        "more": bool(page.get("next_cursor")),
    }


def _limit(args: dict[str, Any], default: int, maximum: int) -> int:
    try:
        value = int(args.get("limit") or default)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, maximum))


def _clip_deep(value: Any, n: int = 2000) -> Any:
    if isinstance(value, str):
        return value if len(value) <= n else value[:n] + f"…[{len(value) - n} more]"
    if isinstance(value, list):
        return [_clip_deep(v, n) for v in value]
    if isinstance(value, dict):
        return {k: _clip_deep(v, n) for k, v in value.items()}
    return value


# --- tools ------------------------------------------------------------------

FILTER_PROPS = {
    "target": {"type": "string", "description": "Only targets whose URI contains this."},
    "user": {"type": "string", "description": "Person, as recorded (e.g. an email)."},
    "model": {"type": "string", "description": "Exact model id."},
    "harness": {"type": "string", "description": "e.g. claude-code or codex."},
    "since": {"type": "string", "description": "ISO 8601 start time."},
    "until": {"type": "string", "description": "ISO 8601 end time."},
    "limit": {"type": "integer", "description": "Max results (default 20)."},
}  # fmt: skip


def search_changes(get: Getter, args: dict[str, Any]) -> Any:
    text = str(args.get("text") or "")
    if len(text) < 3:
        raise ToolError("text must be at least 3 characters")
    params = {
        k: args.get(k) for k in ("target", "user", "model", "harness", "since", "until")
    }
    params.update(q=text, event="tool_call", limit=_limit(args, 20, 100))
    if args.get("side") in ("added", "removed"):
        params["in"] = args["side"]
    return _events(get("/v1/events", params))


def find_targets(get: Getter, args: dict[str, Any]) -> Any:
    query = str(args.get("query") or "")
    return get("/v1/targets", {"q": query, "limit": _limit(args, 20, 200)})


def target_history(get: Getter, args: dict[str, Any]) -> Any:
    target = str(args.get("target") or "")
    if not target:
        raise ToolError("target is required")
    params: dict[str, Any] = {"limit": _limit(args, 30, 200)}
    params["uri" if "://" in target else "target"] = target
    if args.get("writes_only", True):
        params.update(operation="write", event="tool_call")
    for key in ("user", "model", "harness", "since", "until"):
        params[key] = args.get(key)
    return _events(get("/v1/events", params))


def session_trail(get: Getter, args: dict[str, Any]) -> Any:
    session = str(args.get("session_id") or "")
    if not session:
        raise ToolError("session_id is required")
    path = f"/v1/sessions/{urllib.parse.quote(session, safe='')}/events"
    data = get(path, {"limit": _limit(args, 200, 1000)})
    return {"session": data.get("session"), **_events(data)}


def get_event(get: Getter, args: dict[str, Any]) -> Any:
    event_id = str(args.get("id") or "")
    if not event_id:
        raise ToolError("id is required")
    return _clip_deep(get(f"/v1/events/{urllib.parse.quote(event_id, safe='')}", {}))


MAX_BLAME_LINES = 400


def blame_target(get: Getter, args: dict[str, Any]) -> Any:
    uri = str(args.get("uri") or "")
    if "://" not in uri:
        raise ToolError("uri must be an exact target URI (use find_targets first)")
    data = get("/v1/blame", {"uri": uri})
    contains = str(args.get("contains") or "").lower()

    # Group consecutive lines by the write that last changed them.
    runs: list[dict[str, Any]] = []
    for line in data.get("lines") or []:
        if line.get("gap"):
            runs.append({"gap": "text no agent wrote or quoted"})
            continue
        event = line.get("event")
        if runs and "lines" in runs[-1] and runs[-1]["event"] == event:
            runs[-1]["lines"].append(line["text"])
        else:
            runs.append({"event": event, "lines": [line["text"]]})
    if contains:
        runs = [
            r for r in runs if any(contains in t.lower() for t in r.get("lines", []))
        ]

    shown = 0
    kept: list[dict[str, Any]] = []
    for run in runs:
        if shown >= MAX_BLAME_LINES:
            break
        if "lines" in run:
            run["lines"] = run["lines"][: MAX_BLAME_LINES - shown]
            shown += len(run["lines"])
        kept.append(run)
    events = data.get("events") or {}
    used = {r["event"] for r in kept if r.get("event")}
    return {
        "uri": uri,
        "writes": data.get("writes"),
        "runs": kept,
        "cut": len(kept) < len(runs) or None,
        "events": {
            k: {f: v for f, v in e.items() if v is not None}
            for k, e in events.items()
            if k in used
        },
        "untracked_writes": data.get("untracked") or None,
        "note": "event null means the line predates the recorded trail",
    }


# --- account tools ----------------------------------------------------------------

# The sign-in waiting for its code, kept for the life of this server process.
_pending: dict[str, str] = {}


def _account(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except account.AccountError as exc:
        details = {k: v for k, v in exc.details.items() if k != "api_key"}
        raise ToolError(
            f"{exc}" + (f" {json.dumps(details)}" if details else "")
        ) from None


def sign_in(get: Getter, args: dict[str, Any]) -> Any:
    email = str(args.get("email") or "").strip()
    if not email:
        raise ToolError("email is required")
    started = _account(lambda: account.start(email))
    _pending.update(challenge_id=started["challenge_id"], email=started["email"])
    return {
        "sent_to": started["email"],
        "next": "Ask the user for the 6-digit code from that email, then call verify_code.",
        "expires_in_minutes": int(started.get("expires_in", 600)) // 60,
    }


def verify_code(get: Getter, args: dict[str, Any]) -> Any:
    code = str(args.get("code") or "").strip()
    if not code:
        raise ToolError("code is required")
    if not _pending.get("challenge_id"):
        raise ToolError("no sign-in in progress; call sign_in first")
    result = _account(
        lambda: account.verify(
            _pending["challenge_id"],
            code,
            org_id=args.get("org_id") or None,
            org_name=args.get("new_org_name") or None,
        )
    )
    _pending.clear()
    result["next"] = (
        "Signed in. This and future sessions on this machine now upload to "
        "AuditMyAgent; the trail tools work right away."
    )
    return result


def invite_teammate(get: Getter, args: dict[str, Any]) -> Any:
    email = str(args.get("email") or "").strip()
    if not email:
        raise ToolError("email is required")
    return _account(lambda: account.invite(email))


def domain_join(get: Getter, args: dict[str, Any]) -> Any:
    enabled = args.get("enabled", True) is not False
    return _account(lambda: account.domain_join(enabled, args.get("domain") or None))


def whoami(get: Getter, args: dict[str, Any]) -> Any:
    return _account(account.whoami)


TOOLS: dict[str, tuple[Callable[[Getter, dict[str, Any]], Any], dict[str, Any]]] = {
    "search_changes": (
        search_changes,
        {
            "description": (
                "Find writes and commands whose added or removed text contains "
                "a substring (case-insensitive, 3+ characters), newest first. "
                "Answers 'who changed X to Y': search for Y with side=added."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to find."},
                    "side": {
                        "type": "string",
                        "enum": ["added", "removed"],
                        "description": "Only text the change added, or removed.",
                    },
                    **FILTER_PROPS,
                },
                "required": ["text"],
            },
        },
    ),
    "find_targets": (
        find_targets,
        {
            "description": (
                "Resolve a name (e.g. 'pricing', 'auth.py', 'ENG-7') to the "
                "target URIs agents have touched, with write counts and last activity."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Part of a target URI."},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    ),
    "target_history": (
        target_history,
        {
            "description": (
                "Everything recorded against one target, newest first: which "
                "agent, model and person, the prompt and the reasoning. Pass an "
                "exact URI, or part of one to match several."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "writes_only": {
                        "type": "boolean",
                        "description": "Only successful writes (default true).",
                    },
                    **{k: v for k, v in FILTER_PROPS.items() if k != "target"},
                },
                "required": ["target"],
            },
        },
    ),
    "session_trail": (
        session_trail,
        {
            "description": "One agent session's full trail, oldest first.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["session_id"],
            },
        },
    ),
    "blame": (
        blame_target,
        {
            "description": (
                "Git blame for a target: its text as agents left it, each run of "
                "lines credited to the write (agent, model, person, prompt) that "
                "last changed it. Answers 'who wrote this line?'. Use contains= "
                "to show only runs with some text."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string", "description": "Exact target URI."},
                    "contains": {
                        "type": "string",
                        "description": "Only runs whose lines contain this text.",
                    },
                },
                "required": ["uri"],
            },
        },
    ),
    "get_event": (
        get_event,
        {
            "description": "The full record of one event: input, diff, prompt, reasoning.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            },
        },
    ),
    "sign_in": (
        sign_in,
        {
            "description": (
                "Sign the user in to AuditMyAgent, or create their account, by "
                "email. Sends a 6-digit code to that address; ask the user for "
                "it, then call verify_code. Never ask for an API key."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            },
            "annotations": {"readOnlyHint": False, "openWorldHint": True},
        },
    ),
    "verify_code": (
        verify_code,
        {
            "description": (
                "Finish signing in with the code from the email. Saves the API "
                "key on this machine (it is never shown). A new person gets an "
                "org of their own, or joins the org that invited them. If they "
                "belong to several orgs, the error lists them: retry with "
                "org_id. Pass new_org_name to create another org instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "The 6 digits."},
                    "org_id": {"type": "string"},
                    "new_org_name": {"type": "string"},
                },
                "required": ["code"],
            },
            "annotations": {"readOnlyHint": False, "openWorldHint": True},
        },
    ),
    "invite_teammate": (
        invite_teammate,
        {
            "description": (
                "Invite someone to the user's AuditMyAgent org by email. They "
                "get install steps and join when they sign in with that email."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            },
            "annotations": {"readOnlyHint": False, "openWorldHint": True},
        },
    ),
    "domain_join": (
        domain_join,
        {
            "description": (
                "Let anyone who verifies an email at the owner's work domain "
                "(e.g. @acme.io) join the user's org when they sign in, or stop "
                "it with enabled=false. Owners only; personal domains like "
                "gmail.com can't be used."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean", "description": "Default true."},
                    "domain": {
                        "type": "string",
                        "description": "Defaults to the domain of the owner's email.",
                    },
                },
            },
            "annotations": {"readOnlyHint": False, "openWorldHint": False},
        },
    ),
    "whoami": (
        whoami,
        {
            "description": (
                "Whether this machine is signed in to AuditMyAgent, as whom, "
                "the org, its members, pending invites, domains that can join, "
                "and this month's event usage against the limit."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
    ),
}


# --- JSON-RPC ---------------------------------------------------------------


def _tool_list() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
            **spec,
        }
        for name, (_, spec) in TOOLS.items()
    ]


def handle(message: dict[str, Any], get: Getter = api_get) -> dict[str, Any] | None:
    """Answer one JSON-RPC message; notifications get no reply."""
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:
        return None

    def reply(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    params = message.get("params") or {}
    if method == "initialize":
        version = params.get("protocolVersion")
        return reply(
            {
                "protocolVersion": version
                if isinstance(version, str)
                else DEFAULT_PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "auditmyagent", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        )
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": _tool_list()})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"unknown tool: {name}"},
            }
        func, _ = TOOLS[name]
        try:
            result = func(get, params.get("arguments") or {})
        except ToolError as exc:
            return reply(
                {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            )
        text = json.dumps(result, ensure_ascii=False, indent=1)
        return reply({"content": [{"type": "text", "text": text}], "isError": False})
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def serve(
    stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout, get: Getter = api_get
) -> int:
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
        else:
            response = handle(message, get) if isinstance(message, dict) else None
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
