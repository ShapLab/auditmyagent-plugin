"""Send events to the AuditMyAgent API, with an outbox for when it's unreachable.

Every record is first appended to ``outbox.jsonl``. Whichever hook process gets
the flush lock then moves the outbox aside, sends it in batches, and puts back
anything that didn't go through. Other hooks running at the same time just
append and leave, so nothing waits on the network and nothing is lost: the
next hook (or ``auditmyagent sync``) retries.
"""

from __future__ import annotations

import json
import os
import stat
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auditmyagent import __version__
from auditmyagent.sinks import home_dir

try:
    import fcntl
except ImportError:  # Windows: no cross-process lock, flush anyway
    fcntl = None  # type: ignore[assignment]

BATCH_SIZE = 100
MAX_PER_FLUSH = 1000
TIMEOUT_SECONDS = 3.0
# Status codes worth retrying later. Anything else 4xx means the batch itself
# is bad and would fail forever, so it is dropped (and logged).
RETRYABLE = {401, 403, 408, 425, 429}


# The hosted service. Self-managed deployments set their own URL.
HOSTED_API_URL = "https://api.auditmyagent.dev"


def config_path() -> Path:
    return home_dir() / "config.json"


@dataclass
class RemoteConfig:
    api_url: str
    api_key: str


def load_config() -> RemoteConfig | None:
    """Environment variables win over ``~/.auditmyagent/config.json``.

    A key on its own connects to the hosted service, so setting
    ``AUDITMYAGENT_API_KEY`` is enough.
    """
    data: dict[str, Any] = {}
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    key = os.environ.get("AUDITMYAGENT_API_KEY") or data.get("api_key")
    if not key:
        return None
    url = (
        os.environ.get("AUDITMYAGENT_API_URL") or data.get("api_url") or HOSTED_API_URL
    )
    return RemoteConfig(api_url=str(url).rstrip("/"), api_key=str(key))


def save_config(config: RemoteConfig) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"api_url": config.api_url, "api_key": config.api_key}, fh, indent=2)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


@dataclass
class SendResult:
    ok: bool  # delivered, or rejected for good: don't retry
    retry: bool  # keep for a later attempt
    rejected: list[dict[str, Any]]
    error: str | None = None


Poster = Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]]


def _urllib_post(url: str, body: bytes, headers: dict[str, str], timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class RemoteSink:
    def __init__(
        self,
        config: RemoteConfig,
        directory: Path | None = None,
        post: Poster | None = None,
        on_error: Callable[[str], None] | None = None,
    ):
        self.config = config
        self.dir = Path(directory) if directory else home_dir()
        self.outbox = self.dir / "outbox.jsonl"
        self.inflight = self.dir / "outbox.inflight.jsonl"
        self.lock_path = self.dir / "outbox.lock"
        self._post = post or _urllib_post
        self._on_error = on_error or (lambda message: None)

    # -- public ---------------------------------------------------------------

    def deliver(self, record: dict[str, Any]) -> None:
        """Queue one record, then flush if no other process is flushing."""
        self.enqueue(record)
        self.flush(wait=False)

    def enqueue(self, record: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        fd = os.open(self.outbox, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)

    def pending(self) -> int:
        return sum(_count_lines(p) for p in (self.outbox, self.inflight))

    def flush(self, wait: bool = True) -> tuple[int, int]:
        """Send what's queued. Returns ``(sent, still_pending)``."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a") as lock:
            if fcntl:
                try:
                    flags = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
                    fcntl.flock(lock, flags)
                except BlockingIOError:
                    return 0, -1  # someone else is flushing
            try:
                return self._flush_locked()
            finally:
                if fcntl:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def send(self, records: list[dict[str, Any]]) -> SendResult:
        body = json.dumps({"events": records}, ensure_ascii=False).encode("utf-8")
        headers = {
            "authorization": f"Bearer {self.config.api_key}",
            "content-type": "application/json",
            "user-agent": f"auditmyagent/{__version__}",
        }
        try:
            status, raw = self._post(
                f"{self.config.api_url}/v1/events", body, headers, TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - network errors come in many types
            return SendResult(ok=False, retry=True, rejected=[], error=str(exc))
        if 200 <= status < 300:
            try:
                rejected = json.loads(raw or b"{}").get("rejected") or []
            except ValueError:
                rejected = []
            return SendResult(ok=True, retry=False, rejected=rejected)
        message = f"HTTP {status}: {raw[:300].decode('utf-8', 'replace')}"
        if status >= 500 or status in RETRYABLE:
            return SendResult(ok=False, retry=True, rejected=[], error=message)
        return SendResult(ok=True, retry=False, rejected=[], error=message)

    # -- internals ------------------------------------------------------------

    def _flush_locked(self) -> tuple[int, int]:
        # Rename first, then read: hooks appending meanwhile start a new outbox.
        # A previous flush may have crashed mid-way; its inflight file comes first.
        if self.outbox.exists():
            if not self.inflight.exists():
                os.replace(self.outbox, self.inflight)
            else:
                moving = self.dir / "outbox.moving.jsonl"
                os.replace(self.outbox, moving)
                with (
                    open(moving, encoding="utf-8") as src,
                    open(self.inflight, "a", encoding="utf-8") as dst,
                ):
                    dst.write(src.read())
                moving.unlink()
        if not self.inflight.exists():
            return 0, 0

        records: list[dict[str, Any]] = []
        with open(self.inflight, encoding="utf-8") as fh:
            for line in fh:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
        now, later = records[:MAX_PER_FLUSH], records[MAX_PER_FLUSH:]

        sent = 0
        unsent: list[dict[str, Any]] = []
        for start in range(0, len(now), BATCH_SIZE):
            batch = now[start : start + BATCH_SIZE]
            if unsent:  # the API is down; don't hammer it with the rest
                unsent.extend(batch)
                continue
            result = self.send(batch)
            if result.retry:
                self._on_error(f"upload failed, will retry: {result.error}")
                unsent.extend(batch)
                continue
            if result.error:
                self._on_error(f"upload rejected, dropping batch: {result.error}")
            for item in result.rejected:
                self._on_error(f"event rejected by API: {item}")
            sent += len(batch) - len(result.rejected)

        for record in unsent + later:
            self.enqueue(record)
        self.inflight.unlink()
        return sent, len(unsent) + len(later)


def _count_lines(path: Path) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0
