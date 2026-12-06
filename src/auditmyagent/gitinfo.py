"""Repository context for an event, read with plain ``git`` commands."""

from __future__ import annotations

import getpass
import re
import subprocess

from auditmyagent.schema import Repo


def _git(cwd: str, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def normalize_remote(url: str | None) -> str | None:
    """Turn any git remote URL into ``host/owner/repo``, dropping credentials.

    >>> normalize_remote("https://tok@github.com/acme/app.git")
    'github.com/acme/app'
    >>> normalize_remote("git@github.com:acme/app.git")
    'github.com/acme/app'
    """
    if not url:
        return None
    url = url.strip()
    scp = re.match(r"^[\w.-]+@([^:/]+):(.+)$", url)
    if scp:
        host, path = scp.groups()
    else:
        m = re.match(r"^[a-z+]+://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", url)
        if not m:
            return None
        host, path = m.groups()
    path = path.strip("/")
    path = path.removesuffix(".git")
    # Local git proxies serve repos under /git/<owner>/<repo>.
    if path.startswith("git/") and path.count("/") >= 2:
        path = path[len("git/") :]
        host = "github.com" if host in ("127.0.0.1", "localhost") else host
    return f"{host}/{path}"


def repo_info(cwd: str | None) -> Repo | None:
    if not cwd:
        return None
    root = _git(cwd, "rev-parse", "--show-toplevel")
    if not root:
        return None
    return Repo(
        root=root,
        branch=_git(cwd, "rev-parse", "--abbrev-ref", "HEAD"),
        commit=_git(cwd, "rev-parse", "HEAD"),
        remote=normalize_remote(_git(cwd, "config", "--get", "remote.origin.url")),
    )


def current_user(cwd: str | None) -> str | None:
    """The human the agent works for: git email, falling back to the OS user."""
    email = _git(cwd or ".", "config", "--get", "user.email")
    if email:
        return email
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - getuser raises several unrelated types
        return None
