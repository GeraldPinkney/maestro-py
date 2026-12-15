"""Typed exception hierarchy for the maestro library.

Exceptions carry structured diagnostic metadata and always populate ``super().__init__()``
with an informative message, while never logging from ``__init__`` or embedding
credentials/authorization headers.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_MAX_EXCERPT_LEN = 500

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
    503: "Kinaxis Maestro service is currently unavailable.",
}


def _redact_url(url: str | None) -> str | None:
    if url is None:
        return None
    parts = urlsplit(url)
    if not parts.query:
        return url
    redacted_pairs: list[tuple[str, str]] = []
    changed = False
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if any(tok in lowered for tok in _SENSITIVE_QUERY_TOKENS):
            redacted_pairs.append((key, "REDACTED"))
            changed = True
        else:
            redacted_pairs.append((key, value))
    if not changed:
        return url
    return urlunsplit(parts._replace(query=urlencode(redacted_pairs)))


def _truncate_excerpt(excerpt: str | None) -> str | None:
    if excerpt is None:
        return None
    if len(excerpt) <= _MAX_EXCERPT_LEN:
        return excerpt
    return f"{excerpt[:_MAX_EXCERPT_LEN]}..."


class MaestroError(Exception):
    """Base exception for all maestro-py errors."""


class MaestroConfigError(MaestroError):
    """Raised when client or environment configuration is invalid or incomplete."""


class MaestroAuthError(MaestroError):
    """Raised when authentication or token acquisition fails."""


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
        self.url = _redact_url(url)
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
