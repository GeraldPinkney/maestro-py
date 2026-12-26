"""Unit tests for BasicAuth and OAuth2ClientCredentialsAuth."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from maestro.auth import BasicAuth, OAuth2ClientCredentialsAuth
from maestro.exceptions import MaestroAuthError, MaestroConfigError


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_basic_auth_builds_header_and_redacts_password() -> None:
    auth = BasicAuth(username="ws_user", password="super-secret-password")
    expected = "Basic " + base64.b64encode(b"ws_user:super-secret-password").decode("ascii")

    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200))) as client:
        assert auth.get_auth_header(client) == expected
        auth.invalidate()  # no-op for BasicAuth
        assert auth.get_auth_header(client) == expected

    assert auth.supports_refresh is False
    assert "super-secret-password" not in repr(auth)
    assert "super-secret-password" not in str(auth)
    assert "ws_user" in repr(auth)


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("", "secret"),
        ("   ", "secret"),
        ("user", ""),
        ("user", "   "),
    ],
)
def test_basic_auth_rejects_blank_credentials(username: str, password: str) -> None:
    with pytest.raises(MaestroConfigError):
        BasicAuth(username=username, password=password)


def test_oauth2_fetches_caches_refreshes_and_redacts_secrets() -> None:
    clock = _FakeClock(100.0)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        token_num = len(calls)
        return httpx.Response(
            200,
            json={"access_token": f"tok-{token_num}", "expires_in": 120},
        )

    auth = OAuth2ClientCredentialsAuth(
        client_id="cid-1",
        client_secret="top-secret-client-val",
        token_url="https://maestro.example.com/oauth2/token",
        clock=clock,
        refresh_margin_seconds=30.0,
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        # First call fetches token
        assert auth.get_auth_header(client) == "Bearer tok-1"
        assert len(calls) == 1
        assert calls[0].method == "POST"
        assert str(calls[0].url) == "https://maestro.example.com/oauth2/token"
        expected_basic = "Basic " + base64.b64encode(b"cid-1:top-secret-client-val").decode("ascii")
        assert calls[0].headers["Authorization"] == expected_basic
        assert calls[0].headers["Content-Type"] == "application/x-www-form-urlencoded"
        assert calls[0].content == b"grant_type=client_credentials"

        # Within cache window (100 + 89 < 100 + 120 - 30 = 190): cached
        clock.advance(89.0)
        assert auth.get_auth_header(client) == "Bearer tok-1"
        assert len(calls) == 1

        # Secret and token never appear in repr/str
        assert "top-secret-client-val" not in repr(auth)
        assert "tok-1" not in repr(auth)
        assert "cid-1" in repr(auth)

        # Past refresh margin (t=190): refreshes automatically
        clock.advance(1.0)
        assert auth.get_auth_header(client) == "Bearer tok-2"
        assert len(calls) == 2

        # Explicit invalidation forces immediate re-fetch
        auth.invalidate()
        assert auth.get_auth_header(client) == "Bearer tok-3"
        assert len(calls) == 3

    assert auth.supports_refresh is True


def test_oauth2_handles_missing_expires_in_with_default_ttl() -> None:
    clock = _FakeClock(0.0)
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(200, json={"access_token": f"t-{call_count}"})

    auth = OAuth2ClientCredentialsAuth(
        client_id="cid",
        client_secret="csec",
        token_url="https://maestro.example.com/oauth2/token",
        clock=clock,
        default_ttl_seconds=60.0,
        refresh_margin_seconds=10.0,
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert auth.get_auth_header(client) == "Bearer t-1"
        clock.advance(49.0)
        assert auth.get_auth_header(client) == "Bearer t-1"
        clock.advance(2.0)
        assert auth.get_auth_header(client) == "Bearer t-2"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, text="invalid_client"),
        httpx.Response(500, text="server error"),
        httpx.Response(200, text="not-json"),
        httpx.Response(200, content=json.dumps({"no_token": True}).encode("utf-8")),
    ],
)
def test_oauth2_raises_auth_error_on_bad_token_response(response: httpx.Response) -> None:
    auth = OAuth2ClientCredentialsAuth(
        client_id="cid",
        client_secret="super-secret",
        token_url="https://maestro.example.com/oauth2/token",
    )

    with (
        httpx.Client(transport=httpx.MockTransport(lambda _req: response)) as client,
        pytest.raises(MaestroAuthError) as exc_info,
    ):
        auth.get_auth_header(client)

    assert "super-secret" not in str(exc_info.value)


def test_oauth2_wraps_network_error_as_auth_error() -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    auth = OAuth2ClientCredentialsAuth(
        client_id="cid",
        client_secret="super-secret",
        token_url="https://maestro.example.com/oauth2/token",
    )

    with (
        httpx.Client(transport=httpx.MockTransport(failing_handler)) as client,
        pytest.raises(MaestroAuthError) as exc_info,
    ):
        auth.get_auth_header(client)

    assert "super-secret" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("client_id", "client_secret", "token_url"),
    [
        ("", "sec", "https://example.com/oauth2/token"),
        ("cid", "", "https://example.com/oauth2/token"),
        ("cid", "sec", ""),
    ],
)
def test_oauth2_rejects_invalid_config(
    client_id: str,
    client_secret: str,
    token_url: str,
) -> None:
    with pytest.raises(MaestroConfigError):
        OAuth2ClientCredentialsAuth(
            client_id=client_id,
            client_secret=client_secret,
            token_url=token_url,
        )


def test_oauth2_preserves_status_excerpt_and_redacts_token_url_secrets() -> None:
    """Issue #37: OAuth2 failures expose status_code/excerpt and redact token_url secrets."""
    token_url = "https://idp_user:idp-pw@maestro.example.com/oauth2/token?api_key=key-secret-1"
    auth = OAuth2ClientCredentialsAuth(
        client_id="cid",
        client_secret="super-secret",
        token_url=token_url,
    )

    assert "idp-pw" not in repr(auth)
    assert "key-secret-1" not in repr(auth)
    assert "REDACTED" in repr(auth)

    resp = httpx.Response(401, text='{"Message":"Invalid client credentials"}')
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _req: resp)) as client,
        pytest.raises(MaestroAuthError) as exc_info,
    ):
        auth.get_auth_header(client)

    err = exc_info.value
    assert err.status_code == 401
    assert err.response_excerpt == '{"Message":"Invalid client credentials"}'
    assert "Invalid client credentials" in str(err)
    assert "idp-pw" not in str(err)
    assert "key-secret-1" not in str(err)
    assert "super-secret" not in str(err)

    # Non-JSON 200 response also preserves status_code, excerpt, and redacted URL
    bad_json = httpx.Response(200, text="<html>Bad Gateway</html>")
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _req: bad_json)) as client,
        pytest.raises(MaestroAuthError) as json_exc,
    ):
        auth.get_auth_header(client)

    assert json_exc.value.status_code == 200
    assert "Bad Gateway" in (json_exc.value.response_excerpt or "")
    assert "idp-pw" not in str(json_exc.value)
    assert "key-secret-1" not in str(json_exc.value)


def test_oauth2_invalidate_with_failed_header_guards_fresh_token() -> None:
    """Issue #37: invalidate(failed_header=...) skips evicting a newer cached token."""
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"access_token": f"tok-{calls}", "expires_in": 300})

    auth = OAuth2ClientCredentialsAuth(
        client_id="cid",
        client_secret="csec",
        token_url="https://maestro.example.com/oauth2/token",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert auth.get_auth_header(client) == "Bearer tok-1"
        # Stale header does NOT evict tok-1
        auth.invalidate(failed_header="Bearer tok-0")
        assert auth.get_auth_header(client) == "Bearer tok-1"
        assert calls == 1

        # Matching header DOES evict tok-1
        auth.invalidate(failed_header="Bearer tok-1")
        assert auth.get_auth_header(client) == "Bearer tok-2"
        assert calls == 2

        # Unconditional invalidate() (no args) still evicts tok-2
        auth.invalidate()
        assert auth.get_auth_header(client) == "Bearer tok-3"
        assert calls == 3
