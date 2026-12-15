"""Minimal stdlib structured JSONL event logger with injected UTC clock."""

from __future__ import annotations

import datetime
import json
import pathlib
from typing import Any


def format_event(
    event: str,
    *,
    level: str = "INFO",
    now: datetime.datetime | None = None,
    **fields: Any,
) -> str:
    """Serialize a structured log event as a single-line JSON string with UTC timestamp."""
    ts = (now or datetime.datetime.now(datetime.UTC)).astimezone(datetime.UTC)
    payload: dict[str, Any] = {
        "ts": ts.isoformat().replace("+00:00", "Z"),
        "level": level.upper(),
        "event": event,
        **fields,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def append_event(
    log_path: pathlib.Path,
    event: str,
    *,
    level: str = "INFO",
    now: datetime.datetime | None = None,
    **fields: Any,
) -> str:
    """Append a structured JSONL event to `log_path`, creating parent directories as needed."""
    line = format_event(event, level=level, now=now, **fields)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return line
