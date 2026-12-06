"""Where audit events go. v0.1 writes to a local JSONL file."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]


def home_dir() -> Path:
    return Path(os.environ.get("AUDITMYAGENT_HOME") or Path.home() / ".auditmyagent")


def default_log_path() -> Path:
    env = os.environ.get("AUDITMYAGENT_LOG")
    return Path(env) if env else home_dir() / "events.jsonl"


class JsonlSink:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else default_log_path()

    def write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8") as fh:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.write(line)
            finally:
                if fcntl:
                    fcntl.flock(fh, fcntl.LOCK_UN)


def read_events(path: Path | None = None) -> Iterator[dict[str, Any]]:
    path = Path(path) if path else default_log_path()
    if not path.exists():
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                yield json.loads(line)
            except ValueError:
                continue
