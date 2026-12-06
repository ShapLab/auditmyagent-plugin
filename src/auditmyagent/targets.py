"""Work out what a tool call touched, as a URI.

Built-in harness tools (Edit, Bash, WebFetch, ...) are mapped directly. MCP
tools, which is how agents reach docs, tickets and databases, are resolved
generically from the tool name and arguments: ``create_issue`` and
``update_issue(id=7)`` both touch ``mcp://linear/issue/7``, and
``list_notes(tag="x")`` reads the collection ``mcp://bear/note?tag=x``. A few
systems whose URIs carry more structure (GitHub, Notion, Mintlify) have their
own resolvers in ``MCP_RESOLVERS``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode

from auditmyagent.schema import Repo, Target

READ, WRITE, EXECUTE, UNKNOWN = "read", "write", "execute", "unknown"

WRITE_VERBS = {
    "add", "append", "archive", "comment", "create", "delete", "discard", "edit",
    "finalize", "insert", "merge", "move", "overwrite", "patch", "post", "publish",
    "push", "remove", "rename", "reply", "resolve", "restore", "send", "set",
    "trash", "update", "upload", "upsert", "write",
}  # fmt: skip
READ_VERBS = {
    "describe", "diff", "fetch", "find", "get", "inspect", "list", "open",
    "query", "read", "search", "show", "status", "view",
}  # fmt: skip

FILE_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
FILE_READ_TOOLS = {"Read", "NotebookRead", "Glob", "Grep", "LS"}


def infer_operation(tool: str) -> str:
    """Guess read vs write from the verbs in a tool name (first verb wins)."""
    for token in re.split(r"[_\-\s]+|(?<=[a-z])(?=[A-Z])", tool):
        token = token.lower()
        if token in WRITE_VERBS:
            return WRITE
        if token in READ_VERBS:
            return READ
    return UNKNOWN


def file_uri(path: str, cwd: str | None, repo: Repo | None) -> tuple[str, str]:
    """Return ``(uri, system)`` for a local file, preferring a git URI."""
    if cwd and not os.path.isabs(path):
        path = os.path.join(cwd, path)
    path = os.path.normpath(path)
    if repo:
        root = os.path.normpath(repo.root)
        if path == root or path.startswith(root + os.sep):
            rel = os.path.relpath(path, root)
            base = repo.remote or root.lstrip("/")
            return f"git://{base}/{rel}", "git"
    return f"file://{path}", "file"


def _first(d: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = d.get(key)
        if isinstance(value, dict):  # e.g. Mintlify's ref: {object, id}
            value = value.get("id")
        if value not in (None, ""):
            return str(value)
    return None


# --- MCP resolvers: (tool, input) -> uri ------------------------------------


def _mintlify(tool: str, args: dict[str, Any]) -> str:
    site = args.get("subdomain") or "default"
    path = _first(args, "path", "filePath", "ref")
    uri = f"mintlify://{site}/{path.strip('/')}" if path else f"mintlify://{site}"
    if args.get("branch"):
        uri += f"?branch={quote(str(args['branch']))}"
    return uri


def _notion(tool: str, args: dict[str, Any]) -> str:
    for key, kind in (
        ("page_id", "page"),
        ("database_id", "database"),
        ("block_id", "block"),
        ("data_source_id", "data_source"),
    ):
        if args.get(key):
            return f"notion://{kind}/{args[key]}"
    ident = _first(args, "id", "url")
    return f"notion://{ident}" if ident else "notion://"


def _github(tool: str, args: dict[str, Any]) -> str:
    owner, repo = args.get("owner"), args.get("repo")
    if not (owner and repo):
        return "github://"
    uri = f"github://{owner}/{repo}"
    number = _first(args, "pullNumber", "pull_number")
    if number:
        return f"{uri}/pull/{number}"
    number = _first(args, "issue_number", "issueNumber")
    if number:
        return f"{uri}/issues/{number}"
    if args.get("path"):
        ref = args.get("branch") or args.get("ref") or "HEAD"
        return f"{uri}/blob/{ref}/{str(args['path']).lstrip('/')}"
    return uri


MCP_RESOLVERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "mintlify": _mintlify,
    "notion": _notion,
    "github": _github,
}

# --- generic MCP resolution --------------------------------------------------

# Words in a tool name that are neither the verb nor the object.
FILLER = {
    "a",
    "all",
    "an",
    "app",
    "by",
    "for",
    "from",
    "in",
    "my",
    "of",
    "on",
    "the",
    "to",
    "with",
}
# Trailing words naming a part of the object rather than the object itself.
FACETS = {
    "body",
    "content",
    "contents",
    "details",
    "info",
    "metadata",
    "outline",
    "text",
}
# Argument keys that identify one object, most specific first.
ID_KEYS = (
    "id", "path", "file_path", "filePath", "url", "uri", "ref", "slug", "key",
    "number",
)  # fmt: skip
# Weaker identifiers, used only when nothing above (or in the response) is set.
NAME_KEYS = ("name", "title")
# Arguments that page or sort a listing rather than choose what is listed.
PAGING_KEYS = {
    "cursor", "limit", "offset", "order", "order_by", "orderBy", "page",
    "page_size", "pageSize", "per_page", "perPage", "sort", "sort_by", "sortBy",
}  # fmt: skip
COLLECTION_VERBS = {"find", "list", "query", "search"}
# Nouns that say nothing about what was touched: ``create-record(object="people")``
# is about people, so a type argument names the noun instead.
GENERIC_NOUNS = {
    "document", "entity", "entry", "item", "node", "object", "record",
    "resource", "row",
}  # fmt: skip
TYPE_KEYS = (
    "object", "object_type", "objectType", "object_slug", "objectSlug",
    "entity_type", "entityType", "collection", "table", "table_name", "tableName",
    "type",
)  # fmt: skip


def _tokens(tool: str) -> list[str]:
    return [t.lower() for t in re.split(r"[_\-\s.]+|(?<=[a-z])(?=[A-Z])", tool) if t]


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def split_tool(tool: str, server: str = "") -> tuple[str | None, str]:
    """``read_note_content`` -> ``("read", "note")``; ``pull_request_read`` ->
    ``("read", "pull_request")``. The noun is the run of words after the
    first verb (or before it, when the verb comes last)."""
    words = [t for t in _tokens(tool) if t != server.lower()]
    verbs = WRITE_VERBS | READ_VERBS
    at = next((i for i, w in enumerate(words) if w in verbs), None)
    if at is None:
        return None, "_".join(words) or tool

    def run(seq: list[str]) -> list[str]:
        out: list[str] = []
        for w in seq:
            if w in verbs:
                break
            if w in FILLER:
                if out:
                    break
                continue
            out.append(w)
        return out

    noun = run(words[at + 1 :]) or list(reversed(run(list(reversed(words[:at])))))
    while len(noun) > 1 and noun[-1] in FACETS:
        noun.pop()
    if not noun:
        return words[at], words[at]
    noun[-1] = _singular(noun[-1])
    return words[at], "_".join(noun)


def _scalar(value: Any) -> str | None:
    if isinstance(value, dict):  # e.g. ref: {object, id}
        value = value.get("id")
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _noun_keys(noun: str) -> list[str]:
    camel = re.sub(r"_(\w)", lambda m: m.group(1).upper(), noun)
    return [f"{noun}_id", f"{camel}Id", noun, camel]


def _ident(
    d: dict[str, Any], nouns: str | tuple[str, ...], keys: tuple[str, ...]
) -> str | None:
    nouns = (nouns,) if isinstance(nouns, str) else nouns
    noun_keys = [k for noun in nouns for k in _noun_keys(noun)]
    for key in (*noun_keys, *keys):
        value = _scalar(d.get(key))
        if value:
            return value
    return None


def _response_dict(response: Any) -> dict[str, Any] | None:
    """MCP responses arrive as dicts, JSON strings, or text content blocks."""
    if isinstance(response, list) and len(response) == 1:
        block = response[0]
        response = block.get("text") if isinstance(block, dict) else block
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return _text_fields(response)
    if isinstance(response, dict):
        nested = response.get("structuredContent")
        return nested if isinstance(nested, dict) else response
    return None


_TEXT_FIELD = re.compile(r"^([A-Za-z_][\w.-]{0,63})\s*[:=]\s*(\S[^\n]{0,255}?)\s*$")


def _text_fields(text: str) -> dict[str, Any] | None:
    """Top-level ``key: value`` lines of a plain-text (often YAML-ish) response."""
    fields: dict[str, Any] = {}
    for line in text.splitlines()[:200]:
        match = _TEXT_FIELD.match(line)  # indented lines are nested: skipped
        if match:
            fields.setdefault(match.group(1), match.group(2).strip("\"'"))
    return fields or None


def _id_from_response(response: Any, nouns: tuple[str, ...]) -> str | None:
    data = _response_dict(response)
    if not data:
        return None
    for noun in nouns:
        inner = data.get(noun)
        if isinstance(inner, dict):
            found = _ident(inner, nouns, ("id",))
            if found:
                return found
    return _ident(data, nouns, ("id",))


def _kind(args: dict[str, Any]) -> tuple[str, str] | None:
    """The type argument that qualifies a generic noun, as ``(key, noun)``."""
    for key in TYPE_KEYS:
        value = args.get(key)
        if isinstance(value, str) and 0 < len(value) <= 64:
            slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
            if slug:
                return key, _singular(slug)
    return None


def _generic_mcp(system: str, tool: str, args: dict[str, Any], response: Any) -> str:
    verb, noun = split_tool(tool, system)
    nouns = (noun,)
    used: set[str] = set()
    kind = _kind(args) if noun in GENERIC_NOUNS else None
    if kind:
        used.add(kind[0])
        noun = kind[1]
        nouns = (noun, *nouns)  # ids may be keyed by either: record_id, person_id
    base = f"mcp://{system}/{noun}"
    ident = _ident(args, nouns, ID_KEYS)
    if not ident and verb in COLLECTION_VERBS:
        filters = {
            key: value
            for key, raw in sorted(args.items())
            if key not in PAGING_KEYS
            and key not in used
            and (value := _scalar(raw))
            and len(value) <= 200
        }
        return base + (f"?{urlencode(filters)}" if filters else "")
    ident = (
        ident
        or (_id_from_response(response, nouns) if verb in WRITE_VERBS else None)
        or _ident(args, nouns, NAME_KEYS)
    )
    return f"{base}/{quote(ident, safe='/:@')}" if ident else base


def parse_mcp_name(name: str) -> tuple[str, str] | None:
    """``mcp__server__tool`` -> ``(server, tool)``; plugin scopes are dropped."""
    if not name.startswith("mcp__"):
        return None
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    server, tool = parts[1], parts[2]
    # Plugin-bundled servers: mcp__plugin_<plugin>_<server>__<tool>
    if server.startswith("plugin_"):
        server = server.split("_")[-1]
    return server, tool


def _system_for(server: str) -> str:
    """Map a server name (``Mintlify``, ``claude_ai_Notion``) to a system key."""
    lowered = server.lower().removeprefix("claude_ai_")
    for key in MCP_RESOLVERS:
        if key in lowered:
            return key
    return lowered


def resolve(
    tool_name: str,
    tool_input: Any,
    cwd: str | None = None,
    repo: Repo | None = None,
    response: Any = None,
) -> Target:
    args: dict[str, Any] = tool_input if isinstance(tool_input, dict) else {}

    if tool_name in FILE_WRITE_TOOLS or tool_name in FILE_READ_TOOLS:
        path = _first(args, "file_path", "notebook_path", "path") or cwd or "."
        uri, system = file_uri(path, cwd, repo)
        op = WRITE if tool_name in FILE_WRITE_TOOLS else READ
        return Target(uri=uri, kind="file", operation=op, system=system)

    if tool_name in ("Bash", "PowerShell"):
        return Target(uri=f"shell://{cwd or ''}", kind="shell", operation=EXECUTE)

    if tool_name == "WebFetch":
        return Target(uri=str(args.get("url", "web://")), kind="web", operation=READ)
    if tool_name == "WebSearch":
        query = quote(str(args.get("query", "")))
        return Target(uri=f"web-search://?q={query}", kind="web", operation=READ)

    if tool_name in ("Agent", "Task"):
        agent = args.get("subagent_type") or "general-purpose"
        return Target(uri=f"agent://{agent}", kind="agent", operation=EXECUTE)

    mcp = parse_mcp_name(tool_name)
    if mcp:
        server, tool = mcp
        system = _system_for(server)
        resolver = MCP_RESOLVERS.get(system)
        if resolver:
            uri = resolver(tool, args)
        else:
            uri = _generic_mcp(system, tool, args, response)
        return Target(
            uri=uri, kind="mcp", operation=infer_operation(tool), system=system
        )

    return Target(uri=f"tool://{tool_name}", kind="tool", operation=UNKNOWN)
