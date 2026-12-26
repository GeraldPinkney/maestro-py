"""Typed exception hierarchy for the maestro library.

Exceptions carry structured diagnostic metadata and always populate ``super().__init__()``
with an informative message, while never logging from ``__init__`` or embedding
credentials/authorization headers.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_MAX_EXCERPT_LEN = 500
_MAX_DETAIL_LEN = 240

_SENSITIVE_QUERY_TOKENS = (
    "token",
    "secret",
    "password",
    "passwd",
    "key",
    "auth",
    "credential",
)

_HTTP_STATUS_HINTS: dict[int, str] = {
    400: "The request body contains an error.",
    401: "Invalid credentials provided or authorization method not supported by the endpoint.",
    403: "The account does not have permission to perform this web service operation.",
    404: "The specified endpoint or resource does not exist.",
    405: "The specified HTTP method is not supported by the endpoint.",
    415: "The specified media type is not supported by the endpoint.",
    429: "Rate limit exceeded; retry after backoff.",
    503: "Kinaxis Maestro service is currently unavailable.",
}


def redact_url(url: str | None) -> str | None:
    """Return ``url`` with embedded userinfo and sensitive query values redacted."""
    if url is None:
        return None
    parts = urlsplit(url)
    changed = False

    netloc = parts.netloc
    userinfo, sep, host_port = netloc.rpartition("@")
    if sep:
        if ":" in userinfo:
            user, _, _ = userinfo.partition(":")
            netloc = f"{user}:REDACTED@{host_port}"
        else:
            netloc = f"REDACTED@{host_port}"
        changed = True

    query = parts.query
    if query:
        redacted_pairs: list[tuple[str, str]] = []
        query_changed = False
        for key, value in parse_qsl(query, keep_blank_values=True):
            lowered = key.lower()
            if any(tok in lowered for tok in _SENSITIVE_QUERY_TOKENS):
                redacted_pairs.append((key, "REDACTED"))
                query_changed = True
            else:
                redacted_pairs.append((key, value))
        if query_changed:
            query = urlencode(redacted_pairs)
            changed = True

    if not changed:
        return url
    return urlunsplit(parts._replace(netloc=netloc, query=query))


def _truncate_excerpt(excerpt: str | None) -> str | None:
    if excerpt is None:
        return None
    if len(excerpt) <= _MAX_EXCERPT_LEN:
        return excerpt
    return f"{excerpt[:_MAX_EXCERPT_LEN]}..."


def _summarize_response_detail(excerpt: str | None) -> str | None:
    """Extract a concise, single-line diagnostic snippet from a Maestro error response."""
    if not excerpt or not excerpt.strip():
        return None
    stripped = excerpt.strip()
    try:
        parsed = json.loads(stripped)
    except ValueError:
        compact = " ".join(stripped.split())
        if len(compact) > _MAX_DETAIL_LEN:
            return f"{compact[:_MAX_DETAIL_LEN]}..."
        return compact

    if isinstance(parsed, Mapping):
        pieces: list[str] = []
        raw_msg = parsed.get("Message")
        if isinstance(raw_msg, str) and raw_msg.strip():
            pieces.append(raw_msg.strip())
        raw_errors = parsed.get("Errors")
        if isinstance(raw_errors, Mapping):
            err_parts: list[str] = []
            for key, val in raw_errors.items():
                joined = "; ".join(str(item) for item in val) if isinstance(val, list) else str(val)
                err_parts.append(f"{key}: {joined}")
            if err_parts:
                pieces.append(f"({'; '.join(err_parts)})")
        if pieces:
            summary = " ".join(pieces)
            if len(summary) > _MAX_DETAIL_LEN:
                return f"{summary[:_MAX_DETAIL_LEN]}..."
            return summary

    compact = " ".join(stripped.split())
    if len(compact) > _MAX_DETAIL_LEN:
        return f"{compact[:_MAX_DETAIL_LEN]}..."
    return compact


class MaestroError(Exception):
    """Base exception for all maestro-py errors."""


class MaestroConfigError(MaestroError):
    """Raised when client or environment configuration is invalid or incomplete."""


class MaestroAuthError(MaestroError):
    """Raised when authentication or token acquisition fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_excerpt: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.response_excerpt = _truncate_excerpt(response_excerpt)
        detail = _summarize_response_detail(self.response_excerpt)
        full_message = f"{message} — {detail}" if detail else message
        super().__init__(full_message)


class MaestroHTTPError(MaestroError):
    """Raised when an HTTP request to Kinaxis Maestro fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        method: str | None = None,
        url: str | None = None,
        response_excerpt: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.method = method
        self.url = redact_url(url)
        self.response_excerpt = _truncate_excerpt(response_excerpt)

        parts = [message]
        if self.method and self.url:
            parts.append(f"({self.method} {self.url})")
        elif self.url:
            parts.append(f"({self.url})")

        if self.status_code is not None:
            hint = _HTTP_STATUS_HINTS.get(self.status_code)
            if hint is not None:
                parts.append(f"[HTTP {self.status_code}: {hint}]")
            else:
                parts.append(f"[HTTP {self.status_code}]")

        detail = _summarize_response_detail(self.response_excerpt)
        if detail:
            parts.append(f"— {detail}")

        super().__init__(" ".join(parts))


class MaestroScriptError(MaestroError):
    """Raised when a Maestro script executes and returns a ScriptError payload."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        script_name: str,
        script_scope: str,
        console: str = "",
        line: int | None = None,
        character: int | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.script_name = script_name
        self.script_scope = script_scope
        self.console = console
        self.line = line
        self.character = character
        self.error_location = (
            f"line {line}, character {character}"
            if line is not None and character is not None
            else None
        )

        summary = f"Script {script_scope}::{script_name} failed ({code}): {message}"
        if self.error_location is not None:
            summary = f"{summary} [{self.error_location}]"
        super().__init__(summary)


class MaestroDataError(MaestroError):
    """Raised when input data, references, or response payloads are invalid."""

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.details: dict[str, Any] | None = dict(details) if details is not None else None
        super().__init__(message)


class MaestroModelError(MaestroError):
    """Raised when DataModel metadata cannot be loaded or a table/field is invalid."""

    def __init__(
        self,
        message: str,
        *,
        table: str | None = None,
        field: str | None = None,
    ) -> None:
        self.table = table
        self.field = field
        super().__init__(message)
