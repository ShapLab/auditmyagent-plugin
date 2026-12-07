"""Sign in, invite teammates and check who you are, by email code.

Used by the MCP tools (so a person can sign up from inside Claude Code) and by
``auditmyagent login --email``. The API key a sign-in issues is written to
``~/.auditmyagent/config.json`` (mode 600) and never returned: tool results go
into the conversation, which is sent to the model and recorded in the trail
itself, so the key must not appear there.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Optional

from auditmyagent import __version__
from auditmyagent.remote import (
    HOSTED_API_URL,
    RemoteConfig,
    config_path,
    load_config,
    save_config,
)

TIMEOUT_SECONDS = 15.0


class AccountError(Exception):
    def __init__(self, message: str, status: int = 0, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


# Optional, not `str | None`: aliases are evaluated at runtime, and the plugin
# runs on the user's python3, which may be 3.9.
Requester = Callable[[str, str, Any, Optional[str]], Any]  # noqa: UP045


def api_url() -> str:
    config = load_config()
    return (
        os.environ.get("AUDITMYAGENT_API_URL")
        or (config.api_url if config else None)
        or HOSTED_API_URL
    ).rstrip("/")


def _urllib_request(method: str, url: str, body: Any, key: str | None) -> Any:
    headers = {
        "content-type": "application/json",
        "user-agent": f"auditmyagent/{__version__}",
    }
    if key:
        headers["authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read())
        except ValueError:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        message = payload.pop("error", None) or exc.reason
        raise AccountError(str(message), exc.code, payload) from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AccountError(f"could not reach {url}: {exc}") from None


request: Requester = _urllib_request


def _key() -> str:
    config = load_config()
    if not config:
        raise AccountError("not signed in")
    return config.api_key


def start(email: str) -> dict[str, Any]:
    """Email a 6-digit code. Returns ``{challenge_id, email, expires_in}``."""
    return request("POST", f"{api_url()}/v1/auth/start", {"email": email}, None)


def verify(
    challenge_id: str,
    code: str,
    org_id: str | None = None,
    org_name: str | None = None,
) -> dict[str, Any]:
    """Trade the code for a key, save it, and return a summary without it."""
    url = api_url()
    body: dict[str, Any] = {
        "challenge_id": challenge_id,
        "code": code,
        "key_name": (socket.gethostname() or "signed in")[:100],
    }
    if org_id:
        body["org_id"] = org_id
    if org_name:
        body["org_name"] = org_name
    result = request("POST", f"{url}/v1/auth/verify", body, None)
    save_config(RemoteConfig(api_url=url, api_key=result["api_key"]))
    summary = {
        "email": result.get("email"),
        "org": result.get("org"),
        "role": result.get("role"),
        "created_org": result.get("created_org"),
        "saved_to": str(config_path()),
    }
    if os.environ.get("AUDITMYAGENT_API_KEY"):
        summary["warning"] = (
            "AUDITMYAGENT_API_KEY is set in the environment and overrides the "
            "saved key; unset it to use this sign-in."
        )
    return summary


def invite(email: str) -> dict[str, Any]:
    return request("POST", f"{api_url()}/v1/invites", {"email": email}, _key())


def domain_join(enabled: bool, domain: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"enabled": enabled}
    if domain:
        body["domain"] = domain
    return request("POST", f"{api_url()}/v1/org/domains", body, _key())


def whoami() -> dict[str, Any]:
    config = load_config()
    if not config:
        return {"signed_in": False, "api_url": api_url()}
    me = request("GET", f"{config.api_url}/v1/me", None, config.api_key)
    return {"signed_in": True, "api_url": config.api_url, **me}
