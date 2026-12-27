"""Authentication strategies for Kinaxis Maestro REST Web Services.

Supports HTTP Basic authentication and OAuth2 client-credentials flow with
thread-safe token caching, clock-injected expiry checks, and strict secret
redaction in ``__repr__`` and error messages.
"""

from __future__ import annotations

import asyncio
import base64
import threading
import time
from collections.abc import Callable
from typing import Protocol

import httpx

from maestro.exceptions import MaestroAuthError, MaestroConfigError, redact_url


class AuthStrategy(Protocol):
    """Protocol implemented by all Maestro authentication strategies."""

    @property
    def supports_refresh(self) -> bool:
        """Return True if a 401 response should trigger one invalidate + retry cycle."""
        ...

    def get_auth_header(self, client: httpx.Client) -> str:
        """Return the ``Authorization`` header value for an outgoing request."""
        ...

    def invalidate(self, *, failed_header: str | None = None) -> None:
        """Invalidate cached token state (optionally only when matching ``failed_header``)."""
        ...


class AsyncAuthStrategy(Protocol):
    """Protocol implemented by Maestro authentication strategies supporting async HTTP."""

    @property
    def supports_refresh(self) -> bool: ...

    async def aget_auth_header(self, client: httpx.AsyncClient) -> str: ...

    def invalidate(self, *, failed_header: str | None = None) -> None: ...


def _encode_basic(identifier: str, secret: str) -> str:
    raw = f"{identifier}:{secret}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _parse_token_response(
    response: httpx.Response,
    *,
    safe_url: str,
    default_ttl: float,
) -> tuple[str, float]:
    if response.status_code != 200:
        raise MaestroAuthError(
            f"OAuth2 token request to {safe_url} failed with HTTP {response.status_code}",
            status_code=response.status_code,
            response_excerpt=response.text,
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise MaestroAuthError(
            f"OAuth2 token endpoint {safe_url} returned non-JSON response",
            status_code=response.status_code,
            response_excerpt=response.text,
        ) from exc

    if not isinstance(payload, dict):
        raise MaestroAuthError(
            "OAuth2 token endpoint returned unexpected JSON payload",
            status_code=response.status_code,
            response_excerpt=response.text,
        )

    token = payload.get("access_token")
    if not isinstance(token, str) or not token.strip():
        raise MaestroAuthError(
            "OAuth2 token response missing non-empty 'access_token'",
            status_code=response.status_code,
            response_excerpt=response.text,
        )

    raw_ttl = payload.get("expires_in")
    if isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool) and raw_ttl > 0:
        ttl = float(raw_ttl)
    else:
        ttl = default_ttl

    return token, ttl


class BasicAuth:
    """HTTP Basic authentication strategy with redacted repr."""

    def __init__(self, username: str, password: str) -> None:
        if not isinstance(username, str) or not username.strip():
            raise MaestroConfigError("BasicAuth username must be a non-empty string")
        if not isinstance(password, str) or not password.strip():
            raise MaestroConfigError("BasicAuth password must be a non-empty string")
        self._username = username
        self._header = _encode_basic(username, password)

    @property
    def supports_refresh(self) -> bool:
        return False

    @property
    def username(self) -> str:
        return self._username

    def get_auth_header(self, client: httpx.Client) -> str:
        del client
        return self._header

    async def aget_auth_header(self, client: httpx.AsyncClient) -> str:
        del client
        return self._header

    def invalidate(self, *, failed_header: str | None = None) -> None:
        """No-op for static Basic credentials."""
        del failed_header

    def __repr__(self) -> str:
        return f"BasicAuth(username={self._username!r}, password='***')"


class OAuth2ClientCredentialsAuth:
    """OAuth2 ``client_credentials`` strategy with thread-safe & async-safe token caching."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_url: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        refresh_margin_seconds: float = 30.0,
        default_ttl_seconds: float = 300.0,
    ) -> None:
        if not isinstance(client_id, str) or not client_id.strip():
            raise MaestroConfigError("OAuth2 client_id must be a non-empty string")
        if not isinstance(client_secret, str) or not client_secret.strip():
            raise MaestroConfigError("OAuth2 client_secret must be a non-empty string")
        if not isinstance(token_url, str) or not token_url.strip():
            raise MaestroConfigError("OAuth2 token_url must be a non-empty string")
        if refresh_margin_seconds < 0:
            raise MaestroConfigError("refresh_margin_seconds must be >= 0")
        if default_ttl_seconds <= 0:
            raise MaestroConfigError("default_ttl_seconds must be > 0")

        self._client_id = client_id
        self._basic_header = _encode_basic(client_id, client_secret)
        self._token_url = token_url
        self._clock = clock
        self._refresh_margin = refresh_margin_seconds
        self._default_ttl = default_ttl_seconds

        self._lock = threading.Lock()
        self._async_lock: asyncio.Lock | None = None
        self._async_lock_loop: asyncio.AbstractEventLoop | None = None
        self._cached_token: str | None = None
        self._expires_at: float = 0.0

    @property
    def supports_refresh(self) -> bool:
        return True

    @property
    def client_id(self) -> str:
        return self._client_id

    @property
    def token_url(self) -> str:
        return self._token_url

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._async_lock is None or self._async_lock_loop is not loop:
            self._async_lock = asyncio.Lock()
            self._async_lock_loop = loop
        return self._async_lock

    def invalidate(self, *, failed_header: str | None = None) -> None:
        """Clear any cached access token so the next request acquires a fresh one.

        When ``failed_header`` is provided, only evicts the cached token if it still
        matches ``failed_header``, preventing concurrent 401 retries from evicting a
        fresh token already acquired by another thread or coroutine.
        """
        with self._lock:
            if (
                failed_header is not None
                and self._cached_token is not None
                and f"Bearer {self._cached_token}" != failed_header
            ):
                return
            self._cached_token = None
            self._expires_at = 0.0

    def get_auth_header(self, client: httpx.Client) -> str:
        """Return a cached or freshly fetched ``Bearer <token>`` header."""
        with self._lock:
            now = self._clock()
            if self._cached_token is not None and now < self._expires_at:
                return f"Bearer {self._cached_token}"

            token, ttl = self._fetch_token(client)
            self._cached_token = token
            effective_ttl = max(0.0, ttl - self._refresh_margin)
            self._expires_at = now + effective_ttl
            return f"Bearer {token}"

    async def aget_auth_header(self, client: httpx.AsyncClient) -> str:
        """Asynchronously return a cached or freshly fetched ``Bearer <token>`` header."""
        async with self._get_async_lock():
            with self._lock:
                now = self._clock()
                if self._cached_token is not None and now < self._expires_at:
                    return f"Bearer {self._cached_token}"

            token, ttl = await self._afetch_token(client)
            with self._lock:
                now = self._clock()
                self._cached_token = token
                effective_ttl = max(0.0, ttl - self._refresh_margin)
                self._expires_at = now + effective_ttl
                return f"Bearer {token}"

    def _fetch_token(self, client: httpx.Client) -> tuple[str, float]:
        headers = {
            "Authorization": self._basic_header,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        safe_url = redact_url(self._token_url) or self._token_url
        try:
            response = client.post(
                self._token_url,
                headers=headers,
                content="grant_type=client_credentials",
            )
        except httpx.HTTPError as exc:
            raise MaestroAuthError(
                f"OAuth2 token request to {safe_url} failed: {type(exc).__name__}"
            ) from exc

        return _parse_token_response(response, safe_url=safe_url, default_ttl=self._default_ttl)

    async def _afetch_token(self, client: httpx.AsyncClient) -> tuple[str, float]:
        headers = {
            "Authorization": self._basic_header,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        safe_url = redact_url(self._token_url) or self._token_url
        try:
            response = await client.post(
                self._token_url,
                headers=headers,
                content="grant_type=client_credentials",
            )
        except httpx.HTTPError as exc:
            raise MaestroAuthError(
                f"OAuth2 token request to {safe_url} failed: {type(exc).__name__}"
            ) from exc

        return _parse_token_response(response, safe_url=safe_url, default_ttl=self._default_ttl)

    def __repr__(self) -> str:
        safe_url = redact_url(self._token_url) or self._token_url
        return (
            f"OAuth2ClientCredentialsAuth(client_id={self._client_id!r}, "
            f"token_url={safe_url!r}, client_secret='***')"
        )
