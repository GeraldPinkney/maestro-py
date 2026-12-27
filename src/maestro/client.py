"""Sync-first HTTP transport client for Kinaxis Maestro REST Web Services."""

from __future__ import annotations

import datetime
import email.utils
import importlib.metadata
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Self, cast
from urllib.parse import urlsplit

import httpx

from maestro.auth import AuthStrategy, BasicAuth, OAuth2ClientCredentialsAuth
from maestro.exceptions import (
    MaestroAuthError,
    MaestroConfigError,
    MaestroHTTPError,
    redact_url,
)
from maestro.logging_utils import format_event
from maestro.models import ENTERPRISE_DATA_SCENARIO, VALID_SCOPES, ScenarioRef, Scope

_LOGGER = logging.getLogger("maestro.client")
_LOGGER.addHandler(logging.NullHandler())

_BULK_PATH = "/integration/V1/bulk"
_WORKBOOK_PATH = "/integration/V1/data/workbook"
_WORKSHEET_PATH = "/integration/V1/data/worksheet"
_SCRIPT_PATH = "/integration/V1/script"
_ASYNC_SCRIPT_PATH = "/integration/V1/async/script"
_WORKFLOW_PATH = "/integration/V1/workflow"
_OAUTH2_PATH = "/oauth2/token"

_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
_FALLBACK_VERSION = "0.1.0"


def _resolve_default_user_agent() -> str:
    try:
        version = importlib.metadata.version("maestro-py")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover
        version = _FALLBACK_VERSION
    return f"maestro-py/{version}"


def _validate_http_url(raw_url: str, *, field_name: str, strip_trailing_slash: bool) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise MaestroConfigError(f"{field_name} must be a non-empty HTTP(S) URL")
    normalized = raw_url.strip().rstrip("/") if strip_trailing_slash else raw_url.strip()
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        safe_url = redact_url(raw_url) or raw_url
        raise MaestroConfigError(
            f"{field_name} must use http:// or https:// with a host, got {safe_url!r}"
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise MaestroConfigError(
            f"{field_name} must not contain embedded credentials; "
            "pass BasicAuth or OAuth2ClientCredentialsAuth instead"
        )
    return normalized


def _parse_retry_after(
    header_value: str | None,
    *,
    now_utc: datetime.datetime,
) -> float | None:
    if not header_value or not header_value.strip():
        return None
    raw = header_value.strip()
    try:
        seconds = float(raw)
        if seconds >= 0.0:
            return seconds
        return 0.0
    except ValueError:
        pass
    try:
        target = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=datetime.UTC)
    else:
        target = target.astimezone(datetime.UTC)
    return max(0.0, (target - now_utc).total_seconds())


def _parse_bool_env(raw: str | None, *, default: bool, name: str) -> bool:
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise MaestroConfigError(f"Invalid boolean for {name}: {raw!r}")


def _parse_int_env(raw: str | None, *, default: int, name: str) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise MaestroConfigError(f"Invalid integer for {name}: {raw!r}") from exc


def _parse_float_env(raw: str | None, *, default: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise MaestroConfigError(f"Invalid float for {name}: {raw!r}") from exc


@dataclass(frozen=True, slots=True)
class MaestroConfig:
    """Validated configuration for :class:`MaestroClient`."""

    base_url: str
    auth: AuthStrategy
    default_scenario: ScenarioRef = ENTERPRISE_DATA_SCENARIO
    max_connections: int = 8
    connect_timeout: float = 30.0
    read_timeout: float = 60.0
    verify_ssl: bool = True
    worksheets_script: str | None = None
    variables_script: str | None = None
    max_retries: int = 0
    retry_backoff_seconds: float = 0.5
    retry_max_backoff_seconds: float = 60.0
    user_agent: str | None = None

    def __post_init__(self) -> None:
        normalized = _validate_http_url(
            self.base_url,
            field_name="base_url",
            strip_trailing_slash=True,
        )
        object.__setattr__(self, "base_url", normalized)

        if self.max_connections < 1:
            raise MaestroConfigError("max_connections must be >= 1")
        if self.connect_timeout <= 0:
            raise MaestroConfigError("connect_timeout must be > 0")
        if self.read_timeout <= 0:
            raise MaestroConfigError("read_timeout must be > 0")
        if self.max_retries < 0:
            raise MaestroConfigError("max_retries must be >= 0")
        if self.retry_backoff_seconds < 0:
            raise MaestroConfigError("retry_backoff_seconds must be >= 0")
        if self.retry_max_backoff_seconds < 0:
            raise MaestroConfigError("retry_max_backoff_seconds must be >= 0")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> MaestroConfig:
        """Build a :class:`MaestroConfig` from ``MAESTRO_*`` environment variables."""
        env = os.environ if environ is None else environ
        raw_url = env.get("MAESTRO_URL", "").strip()
        if not raw_url:
            raise MaestroConfigError("MAESTRO_URL environment variable is required")
        normalized_url = raw_url.rstrip("/")

        auth_type = env.get("MAESTRO_AUTH_TYPE", "basic").strip().lower()
        auth: AuthStrategy
        if auth_type == "basic":
            auth = BasicAuth(
                username=env.get("MAESTRO_USERNAME", ""),
                password=env.get("MAESTRO_PASSWORD", ""),
            )
        elif auth_type == "oauth2":
            raw_token_url = env.get("MAESTRO_TOKEN_URL", "").strip()
            token_url = (
                _validate_http_url(
                    raw_token_url,
                    field_name="MAESTRO_TOKEN_URL",
                    strip_trailing_slash=False,
                )
                if raw_token_url
                else f"{normalized_url}{_OAUTH2_PATH}"
            )
            auth = OAuth2ClientCredentialsAuth(
                client_id=env.get("MAESTRO_CLIENT_ID", ""),
                client_secret=env.get("MAESTRO_CLIENT_SECRET", ""),
                token_url=token_url,
            )
        else:
            raise MaestroConfigError(
                f"Unsupported MAESTRO_AUTH_TYPE {auth_type!r}; expected 'basic' or 'oauth2'"
            )

        raw_scenario = env.get("MAESTRO_DEFAULT_SCENARIO", "").strip()
        raw_scope = env.get("MAESTRO_DEFAULT_SCENARIO_SCOPE", "").strip()
        if raw_scope and raw_scope not in VALID_SCOPES:
            valid = ", ".join(sorted(VALID_SCOPES))
            raise MaestroConfigError(
                f"Invalid MAESTRO_DEFAULT_SCENARIO_SCOPE {raw_scope!r}; expected one of {{{valid}}}"
            )
        if raw_scenario or raw_scope:
            scenario_name = raw_scenario or ENTERPRISE_DATA_SCENARIO.name
            scenario_scope = cast(Scope, raw_scope or ENTERPRISE_DATA_SCENARIO.scope)
            default_scenario = ScenarioRef(name=scenario_name, scope=scenario_scope)
        else:
            default_scenario = ENTERPRISE_DATA_SCENARIO

        worksheets_script = env.get("MAESTRO_WORKSHEETS_SCRIPT", "").strip() or None
        variables_script = env.get("MAESTRO_VARIABLES_SCRIPT", "").strip() or None

        return cls(
            base_url=normalized_url,
            auth=auth,
            default_scenario=default_scenario,
            max_connections=_parse_int_env(
                env.get("MAESTRO_MAX_CONNECTIONS"),
                default=8,
                name="MAESTRO_MAX_CONNECTIONS",
            ),
            connect_timeout=_parse_float_env(
                env.get("MAESTRO_CONNECT_TIMEOUT"),
                default=30.0,
                name="MAESTRO_CONNECT_TIMEOUT",
            ),
            read_timeout=_parse_float_env(
                env.get("MAESTRO_READ_TIMEOUT"),
                default=60.0,
                name="MAESTRO_READ_TIMEOUT",
            ),
            verify_ssl=_parse_bool_env(
                env.get("MAESTRO_VERIFY_SSL"),
                default=True,
                name="MAESTRO_VERIFY_SSL",
            ),
            worksheets_script=worksheets_script,
            variables_script=variables_script,
            max_retries=_parse_int_env(
                env.get("MAESTRO_MAX_RETRIES"),
                default=0,
                name="MAESTRO_MAX_RETRIES",
            ),
        )


class MaestroClient:
    """Context-managed synchronous HTTP client for Kinaxis Maestro REST endpoints."""

    def __init__(
        self,
        config: MaestroConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self._config = config
        self._sleep = sleep
        self._now: Callable[[], datetime.datetime] = (
            now if now is not None else lambda: datetime.datetime.now(datetime.UTC)
        )
        self._user_agent = (
            config.user_agent.strip()
            if config.user_agent and config.user_agent.strip()
            else _resolve_default_user_agent()
        )
        timeout = httpx.Timeout(
            timeout=config.read_timeout,
            connect=config.connect_timeout,
        )
        limits = httpx.Limits(
            max_connections=config.max_connections,
            max_keepalive_connections=config.max_connections,
        )
        self._http = httpx.Client(
            timeout=timeout,
            limits=limits,
            verify=config.verify_ssl,
            transport=transport,
        )

    @property
    def config(self) -> MaestroConfig:
        return self._config

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def default_scenario(self) -> ScenarioRef:
        return self._config.default_scenario

    @property
    def max_connections(self) -> int:
        return self._config.max_connections

    @property
    def oauth2_url(self) -> str:
        return f"{self._config.base_url}{_OAUTH2_PATH}"

    @property
    def bulk_export_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/export"

    @property
    def bulk_upload_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/upload"

    @property
    def bulk_remove_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/remove"

    @property
    def bulk_dataupdate_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/dataupdate"

    @property
    def bulk_tableorder_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/tableorder"

    @property
    def workbook_url(self) -> str:
        return f"{self._config.base_url}{_WORKBOOK_PATH}"

    @property
    def workbook_import_url(self) -> str:
        return f"{self._config.base_url}{_WORKBOOK_PATH}/import"

    @property
    def worksheet_url(self) -> str:
        return f"{self._config.base_url}{_WORKSHEET_PATH}"

    @property
    def script_url(self) -> str:
        return f"{self._config.base_url}{_SCRIPT_PATH}"

    @property
    def async_script_url(self) -> str:
        return f"{self._config.base_url}{_ASYNC_SCRIPT_PATH}"

    @property
    def workflow_url(self) -> str:
        return f"{self._config.base_url}{_WORKFLOW_PATH}"

    @property
    def is_closed(self) -> bool:
        return self._http.is_closed

    def close(self) -> None:
        """Close the underlying ``httpx.Client`` connection pool."""
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"MaestroClient(base_url={self.base_url!r}, auth={self._config.auth!r})"

    def authenticate(self) -> None:
        """Ensure credentials are ready (e.g. acquire/cache an OAuth2 token)."""
        self._ensure_open()
        self._config.auth.get_auth_header(self._http)

    def _ensure_open(self) -> None:
        if self._http.is_closed:
            raise MaestroConfigError("MaestroClient is closed and cannot send requests")

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: Any | None = None,
    ) -> httpx.Response:
        """Send an authenticated HTTP request with one-shot 401 refresh and optional retries."""
        self._ensure_open()
        return self._send_with_auth(
            method=method,
            url=url,
            params=params,
            json_body=json_body,
            auth_retried=False,
            attempt=0,
        )

    def _compute_retry_delay(
        self,
        *,
        attempt: int,
        retry_after_header: str | None = None,
    ) -> float:
        now_utc = self._now().astimezone(datetime.UTC)
        parsed = _parse_retry_after(retry_after_header, now_utc=now_utc)
        if parsed is not None:
            return min(parsed, self._config.retry_max_backoff_seconds)
        backoff = self._config.retry_backoff_seconds * (2**attempt)
        return min(backoff, self._config.retry_max_backoff_seconds)

    def _can_retry_status(self, method: str, status_code: int) -> bool:
        if status_code == 429:
            return True
        return status_code == 503 and method.upper() in _IDEMPOTENT_METHODS

    def _send_with_auth(
        self,
        *,
        method: str,
        url: str,
        params: Mapping[str, str | int] | None,
        json_body: Any | None,
        auth_retried: bool,
        attempt: int,
    ) -> httpx.Response:
        auth_header = self._config.auth.get_auth_header(self._http)
        headers: dict[str, str] = {
            "Authorization": auth_header,
            "Accept": "application/json",
            "User-Agent": self._user_agent,
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        safe_url = redact_url(url) or url
        started = time.monotonic()
        try:
            response = self._http.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            _LOGGER.error(
                "%s",
                format_event(
                    "http_transport_error",
                    level="ERROR",
                    method=method,
                    url=safe_url,
                    error_type=type(exc).__name__,
                    duration_ms=elapsed_ms,
                ),
            )
            if (
                isinstance(exc, httpx.TransportError)
                and method.upper() in _IDEMPOTENT_METHODS
                and attempt < self._config.max_retries
            ):
                delay = self._compute_retry_delay(attempt=attempt)
                _LOGGER.debug(
                    "%s",
                    format_event(
                        "http_retry",
                        level="DEBUG",
                        method=method,
                        url=safe_url,
                        attempt=attempt + 1,
                        delay_seconds=delay,
                        reason=type(exc).__name__,
                    ),
                )
                self._sleep(delay)
                return self._send_with_auth(
                    method=method,
                    url=url,
                    params=params,
                    json_body=json_body,
                    auth_retried=auth_retried,
                    attempt=attempt + 1,
                )
            raise MaestroHTTPError(
                f"HTTP transport error ({type(exc).__name__})",
                method=method,
                url=safe_url,
            ) from exc

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        _LOGGER.debug(
            "%s",
            format_event(
                "http_response",
                level="DEBUG",
                method=method,
                url=safe_url,
                status_code=response.status_code,
                duration_ms=elapsed_ms,
            ),
        )

        if response.status_code == 401 and not auth_retried and self._config.auth.supports_refresh:
            self._config.auth.invalidate(failed_header=auth_header)
            return self._send_with_auth(
                method=method,
                url=url,
                params=params,
                json_body=json_body,
                auth_retried=True,
                attempt=attempt,
            )

        if attempt < self._config.max_retries and self._can_retry_status(
            method, response.status_code
        ):
            delay = self._compute_retry_delay(
                attempt=attempt,
                retry_after_header=response.headers.get("Retry-After"),
            )
            _LOGGER.debug(
                "%s",
                format_event(
                    "http_retry",
                    level="DEBUG",
                    method=method,
                    url=safe_url,
                    attempt=attempt + 1,
                    delay_seconds=delay,
                    reason=f"HTTP_{response.status_code}",
                ),
            )
            self._sleep(delay)
            return self._send_with_auth(
                method=method,
                url=url,
                params=params,
                json_body=json_body,
                auth_retried=auth_retried,
                attempt=attempt + 1,
            )

        if response.status_code in {401, 403}:
            raise MaestroAuthError(
                f"Authentication/authorization failed with HTTP {response.status_code} "
                f"for {method} {safe_url}",
                status_code=response.status_code,
                response_excerpt=response.text,
            )

        if response.status_code < 200 or response.status_code >= 300:
            raise MaestroHTTPError(
                f"Maestro API returned HTTP {response.status_code}",
                status_code=response.status_code,
                method=method,
                url=url,
                response_excerpt=response.text,
            )

        return response

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any]:
        """Perform an authenticated ``GET`` request and decode a JSON object."""
        response = self.request("GET", url, params=params)
        return self._decode_json_object(response, method="GET", url=url)

    def post_json(
        self,
        url: str,
        *,
        json_body: Any | None = None,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any]:
        """Perform an authenticated ``POST`` request and decode a JSON object."""
        response = self.request("POST", url, params=params, json_body=json_body)
        return self._decode_json_object(response, method="POST", url=url)

    @staticmethod
    def _decode_json_object(
        response: httpx.Response,
        *,
        method: str,
        url: str,
    ) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise MaestroHTTPError(
                "Maestro API returned non-JSON response",
                status_code=response.status_code,
                method=method,
                url=url,
                response_excerpt=response.text,
            ) from exc
        if not isinstance(data, dict):
            raise MaestroHTTPError(
                f"Expected JSON object from Maestro API, got {type(data).__name__}",
                status_code=response.status_code,
                method=method,
                url=url,
                response_excerpt=response.text,
            )
        return data
