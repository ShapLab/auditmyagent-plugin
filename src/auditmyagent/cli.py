"""Command line: ``auditmyagent hook | show | login | sync | doctor | mcp``."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import traceback
from collections import OrderedDict
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from auditmyagent import __version__
from auditmyagent.adapters import ADAPTERS
from auditmyagent.redact import redact
from auditmyagent.remote import (
    HOSTED_API_URL,
    RemoteConfig,
    RemoteSink,
    load_config,
    save_config,
)
from auditmyagent.sinks import JsonlSink, default_log_path, read_events

TOOL_RESPONSE_MAX = 2000


# --- hook -------------------------------------------------------------------


def run_hook(harness: str, raw: str, log: Path | None = None) -> int:
    """Record one hook event. Never fails: a broken audit must not break the agent."""
    sink = JsonlSink(log)
    try:
        payload = json.loads(raw) if raw.strip() else {}
        adapter = ADAPTERS[harness]
        event = adapter(payload)
        if event is None:
            return 0
        record = event.to_dict()
        tool = record.get("tool")
        if tool and "response" in tool:
            tool["response"] = redact(tool["response"], max_len=TOOL_RESPONSE_MAX)
        record = redact(record)
        sink.write(record)
        remote = _remote(sink.path)
        if remote:
            remote.deliver(record)
    except Exception:  # noqa: BLE001
        _log_error(sink.path, traceback.format_exc())
    return 0


def _remote(log_path: Path) -> RemoteSink | None:
    """The API sink, if configured. Its outbox lives next to the local log."""
    config = load_config()
    if not config:
        return None
    return RemoteSink(
        config,
        directory=log_path.parent,
        on_error=lambda message: _log_error(log_path, message),
    )


def _log_error(log_path: Path, message: str) -> None:
    try:
        err = log_path.with_name("errors.log")
        err.parent.mkdir(parents=True, exist_ok=True)
        with open(err, "a", encoding="utf-8") as fh:
            stamp = datetime.now(timezone.utc).isoformat()
            fh.write(f"--- {stamp}\n{message}\n")
    except Exception:  # noqa: BLE001, S110 - nowhere left to report it
        pass


# --- show -------------------------------------------------------------------


def filter_events(
    events: Iterable[dict[str, Any]],
    session: str | None = None,
    target: str | None = None,
    writes_only: bool = False,
) -> list[dict[str, Any]]:
    out = []
    for e in events:
        if session and not str(e.get("session_id", "")).startswith(session):
            continue
        t = e.get("target") or {}
        if target and target not in t.get("uri", ""):
            continue
        if writes_only and t.get("operation") != "write":
            continue
        out.append(e)
    return out


def _short(text: str | None, n: int = 90) -> str:
    if not text:
        return ""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _why(e: dict[str, Any]) -> str:
    r = e.get("rationale") or {}
    if r.get("description"):
        return r["description"]
    if r.get("reasoning"):
        return r["reasoning"][-1]
    return ""


def format_events(events: list[dict[str, Any]]) -> str:
    sessions: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for e in events:
        sessions.setdefault(e.get("session_id", "unknown"), []).append(e)

    lines = []
    for sid, evs in sessions.items():
        actor = next((e["actor"] for e in evs if e.get("actor", {}).get("model")), {})
        actor = actor or evs[0].get("actor", {})
        repo = next((e["repo"] for e in evs if e.get("repo")), None)
        head = f"session {sid[:12]}  {actor.get('harness', '?')}"
        if actor.get("model"):
            head += f" · {actor['model']}"
        if actor.get("user"):
            head += f" · {actor['user']}"
        if repo:
            head += f" · {repo.get('remote') or repo.get('root')}"
            if repo.get("branch"):
                head += f"@{repo['branch']}"
        lines.append(head)
        for e in evs:
            ts = e.get("timestamp", "")[11:19]
            kind = e.get("event", "")
            t = e.get("target") or {}
            tool = (e.get("tool") or {}).get("name", "")
            if kind in ("tool_call", "tool_failure"):
                op = t.get("operation", "?")
                mark = " FAILED" if kind == "tool_failure" else ""
                change = e.get("change")
                if change:
                    mark += f"  (+{change.get('additions', 0)} -{change.get('deletions', 0)})"
                lines.append(f"  {ts}  {op:<7} {tool:<28} {t.get('uri', '')}{mark}")
                why = _why(e)
                if why:
                    lines.append(f"  {'':8}  why: {_short(why)}")
            elif kind == "prompt":
                prompt = (e.get("rationale") or {}).get("prompt")
                lines.append(f"  {ts}  prompt  {_short(prompt)}")
            else:
                lines.append(f"  {ts}  {kind}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n" if lines else "No events recorded.\n"


# --- doctor -----------------------------------------------------------------


HINT_EVERY_SECONDS = 7 * 24 * 3600


def session_hint(now: float | None = None) -> int:
    """At session start, a one-line tip when not signed in, at most weekly.

    Prints hook JSON (a ``systemMessage`` the user sees) or nothing. Quick and
    silent on any error: it runs before the session starts.
    """
    import time

    try:
        if load_config():
            return 0
        marker = default_log_path().parent / "hint_shown"
        now = time.time() if now is None else now
        try:
            if now - marker.stat().st_mtime < HINT_EVERY_SECONDS:
                return 0
        except OSError:
            pass
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        os.utime(marker, (now, now))
        message = (
            "AuditMyAgent is recording this session locally. To send it to your "
            "team's dashboard, run /auditmyagent:login or say "
            '"sign me in to AuditMyAgent".'
        )
        print(json.dumps({"systemMessage": message}))
    except Exception:  # noqa: BLE001, S110 - never get in the way of a session
        pass
    return 0


def doctor(log: Path | None) -> int:
    path = Path(log) if log else default_log_path()
    count = sum(1 for _ in read_events(path))
    print(f"auditmyagent {__version__} on Python {sys.version.split()[0]}")
    print(f"log file:  {path} ({'exists' if path.exists() else 'not created yet'})")
    print(f"events:    {count}")
    err = path.with_name("errors.log")
    if err.exists() and err.stat().st_size:
        print(f"errors:    see {err}")
    remote = _remote(path)
    if remote:
        key = remote.config.api_key
        print(f"api:       {remote.config.api_url} (key {key[:8]}…{key[-4:]})")
        print(f"pending:   {remote.pending()} event(s) not yet uploaded")
    else:
        print("api:       not configured (local log only); run `auditmyagent login`")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        probe = path.with_name(".write-test")
        probe.write_text("ok")
        probe.unlink()
        print("writable:  yes")
    except OSError as exc:
        print(f"writable:  NO ({exc})")
        return 1
    return 0


# --- entry point ------------------------------------------------------------


def email_login(email: str, url: str) -> int:
    """Sign in with an emailed code; the key is saved, never printed."""
    from auditmyagent import account

    os.environ.setdefault("AUDITMYAGENT_API_URL", url)
    try:
        started = account.start(email)
        print(f"Sent a 6-digit code to {started['email']}.")
        code = input("Code: ").strip()
        try:
            result = account.verify(started["challenge_id"], code)
        except account.AccountError as exc:
            orgs = exc.details.get("orgs")
            if exc.status != 409 or not orgs:
                raise
            for i, org in enumerate(orgs, 1):
                print(f"  {i}. {org['name']} ({org['role']})")
            choice = orgs[int(input("Which org? ")) - 1]
            result = account.verify(started["challenge_id"], code, org_id=choice["id"])
    except account.AccountError as exc:
        print(f"sign-in failed: {exc}", file=sys.stderr)
        return 1
    org = result["org"]
    print(
        f"Signed in as {result['email']} to {org['name']}. Key saved to {result['saved_to']}."
    )
    if result.get("warning"):
        print(result["warning"], file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="auditmyagent", description="Audit trails for agent work."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--log", type=Path, help="event log (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_hook = sub.add_parser("hook", help="record one hook event read from stdin")
    p_hook.add_argument("--harness", default="claude-code", choices=sorted(ADAPTERS))

    p_show = sub.add_parser("show", help="print recorded trails")
    p_show.add_argument("--session", help="session id or prefix")
    p_show.add_argument("--target", help="substring of the target URI")
    p_show.add_argument("--writes", action="store_true", help="only changes")
    p_show.add_argument("--limit", type=int, default=200, help="last N events")
    p_show.add_argument("--json", action="store_true", help="raw JSON lines")

    p_login = sub.add_parser("login", help="save the API URL and key")
    p_login.add_argument(
        "--url",
        default=HOSTED_API_URL,
        help="API URL (default: the hosted service, %(default)s)",
    )
    p_login.add_argument(
        "--key", help="API key (omit to be prompted, keeping it out of shell history)"
    )
    p_login.add_argument(
        "--email", help="sign in or sign up with a code sent to this email instead"
    )

    sub.add_parser("sync", help="upload events still waiting in the outbox")
    sub.add_parser("doctor", help="check the install")
    sub.add_parser("mcp", help="serve the audit trail to agents over MCP (stdio)")
    sub.add_parser(
        "session-hint",
        help="(hook) suggest signing in, at most weekly, if not signed in",
    )

    args = parser.parse_args(argv)
    if args.command == "hook":
        return run_hook(args.harness, sys.stdin.read(), args.log)
    if args.command == "show":
        events = filter_events(
            read_events(args.log), args.session, args.target, args.writes
        )[-args.limit :]
        if args.json:
            for e in events:
                print(json.dumps(e, ensure_ascii=False))
        else:
            sys.stdout.write(format_events(events))
        return 0
    if args.command == "login" and args.email:
        return email_login(args.email, args.url)
    if args.command == "login":
        key = args.key or getpass.getpass("API key: ").strip()
        if not key:
            print("no key given", file=sys.stderr)
            return 1
        path = save_config(RemoteConfig(api_url=args.url.rstrip("/"), api_key=key))
        print(f"saved to {path}")
        return 0
    if args.command == "sync":
        log_path = Path(args.log) if args.log else default_log_path()
        remote = _remote(log_path)
        if not remote:
            print("api not configured; run `auditmyagent login`", file=sys.stderr)
            return 1
        sent, left = remote.flush(wait=True)
        print(f"uploaded {sent} event(s), {left} still pending")
        return 0 if left == 0 else 1
    if args.command == "doctor":
        return doctor(args.log)
    if args.command == "session-hint":
        return session_hint()
    if args.command == "mcp":
        from auditmyagent.mcp_server import serve

        return serve()
    return 2
