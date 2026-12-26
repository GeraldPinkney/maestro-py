"""Unit tests for the maestro exception hierarchy."""

from __future__ import annotations

import logging

import pytest

from maestro.exceptions import (
    MaestroAuthError,
    MaestroConfigError,
    MaestroDataError,
    MaestroError,
    MaestroHTTPError,
    MaestroModelError,
    MaestroScriptError,
    redact_url,
)


def test_exception_hierarchy() -> None:
    for exc_cls in (
        MaestroConfigError,
        MaestroAuthError,
        MaestroHTTPError,
        MaestroScriptError,
        MaestroDataError,
        MaestroModelError,
    ):
        assert issubclass(exc_cls, MaestroError)
        assert issubclass(exc_cls, Exception)


def test_simple_exceptions_preserve_message_and_do_not_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        cfg_err = MaestroConfigError("missing url")
        auth_err = MaestroAuthError("invalid credentials")
        data_err = MaestroDataError("bad row length", details={"expected": 3, "actual": 2})
        model_err = MaestroModelError("missing field", table="Mfg::Part", field="Foo")

    assert str(cfg_err) == "missing url"
    assert str(auth_err) == "invalid credentials"
    assert str(data_err) == "bad row length"
    assert data_err.details == {"expected": 3, "actual": 2}
    assert str(model_err) == "missing field"
    assert model_err.table == "Mfg::Part"
    assert model_err.field == "Foo"
    assert caplog.records == []


@pytest.mark.parametrize(
    ("status_code", "expected_fragment"),
    [
        (400, "request body"),
        (401, "Invalid credentials"),
        (403, "permission"),
        (404, "not exist"),
        (405, "HTTP method"),
        (415, "media type"),
        (503, "unavailable"),
        (500, "HTTP 500"),
    ],
)
def test_http_error_includes_status_hint_and_metadata(
    status_code: int,
    expected_fragment: str,
) -> None:
    err = MaestroHTTPError(
        "bulk export failed",
        status_code=status_code,
        method="POST",
        url="https://maestro.example.com/integration/V1/bulk/export",
        response_excerpt="server detail",
    )

    text = str(err)
    assert "bulk export failed" in text
    assert str(status_code) in text
    assert expected_fragment.lower() in text.lower()
    assert err.status_code == status_code
    assert err.method == "POST"
    assert err.url == "https://maestro.example.com/integration/V1/bulk/export"
    assert err.response_excerpt == "server detail"


def test_http_error_truncates_large_response_excerpt_and_strips_query_secrets() -> None:
    huge_body = "x" * 1000
    err = MaestroHTTPError(
        "request failed",
        status_code=502,
        method="GET",
        url="https://maestro.example.com/oauth2/token?access_token=super-secret&page=1",
        response_excerpt=huge_body,
    )

    assert err.response_excerpt is not None
    assert len(err.response_excerpt) <= 503
    assert err.response_excerpt.endswith("...")
    assert "super-secret" not in str(err)
    assert "super-secret" not in (err.url or "")


def test_http_error_without_status_code() -> None:
    err = MaestroHTTPError("connection timed out", method="GET", url="https://maestro.example.com")
    assert err.status_code is None
    assert "connection timed out" in str(err)


def test_script_error_preserves_structured_fields_and_location(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        err = MaestroScriptError(
            code="JavascriptException",
            message="Shared Scenario already exists",
            script_name="Ignite_Create_Scenario",
            script_scope="Public",
            console="Error: Shared Scenario already exists",
            line=14,
            character=8,
        )

    assert err.code == "JavascriptException"
    assert err.message == "Shared Scenario already exists"
    assert err.script_name == "Ignite_Create_Scenario"
    assert err.script_scope == "Public"
    assert err.console == "Error: Shared Scenario already exists"
    assert err.line == 14
    assert err.character == 8
    assert err.error_location == "line 14, character 8"
    assert "Ignite_Create_Scenario" in str(err)
    assert "JavascriptException" in str(err)
    assert "Shared Scenario already exists" in str(err)
    assert "line 14, character 8" in str(err)
    assert caplog.records == []


def test_script_error_handles_missing_location() -> None:
    err = MaestroScriptError(
        code="RuntimeError",
        message="boom",
        script_name="MyScript",
        script_scope="Private",
    )
    assert err.error_location is None
    assert err.console == ""
    assert "MyScript" in str(err)


def test_redact_url_masks_sensitive_query_params_only() -> None:
    assert redact_url(None) is None
    assert redact_url("https://example.com/path") == "https://example.com/path"
    assert (
        redact_url("https://example.com/p?page=1&size=50") == "https://example.com/p?page=1&size=50"
    )
    redacted = redact_url("https://example.com/p?access_token=abc&page=2&client_secret=xyz")
    assert redacted is not None
    assert "abc" not in redacted
    assert "xyz" not in redacted
    assert "page=2" in redacted
    assert "REDACTED" in redacted


def test_http_error_surfaces_maestro_json_message_and_errors() -> None:
    err = MaestroHTTPError(
        "Maestro API returned HTTP 400",
        status_code=400,
        method="POST",
        url="https://maestro.example.com/integration/V1/bulk/export",
        response_excerpt=(
            '{"Message":"Invalid input.","Errors":{"input.Filter":["Enter an expression."]}}'
        ),
    )
    text = str(err)
    assert "Invalid input." in text
    assert "input.Filter" in text
    assert "Enter an expression." in text


def test_auth_error_preserves_status_code_and_excerpt() -> None:
    err = MaestroAuthError(
        "Authentication failed",
        status_code=403,
        response_excerpt="User lacks WebService role",
    )
    assert err.status_code == 403
    assert err.response_excerpt == "User lacks WebService role"
    assert "Authentication failed" in str(err)
    assert "User lacks WebService role" in str(err)


def test_http_error_summary_edge_cases_and_url_without_method() -> None:
    # 1. URL set without HTTP method still formats and redacts query secrets
    url_only = MaestroHTTPError(
        "Request failed",
        url="https://maestro.example.com/api?token=supersecret&page=1",
    )
    assert "supersecret" not in str(url_only)
    assert "REDACTED" in str(url_only)
    assert "(https://maestro.example.com/api?" in str(url_only)

    # 2. Long JSON Message + Errors summary is truncated with ellipsis
    long_msg = "M" * 400
    long_json_err = MaestroHTTPError(
        "HTTP 400",
        status_code=400,
        response_excerpt=f'{{"Message": "{long_msg}", "Errors": {{"field": "bad"}}}}',
    )
    assert "..." in str(long_json_err)

    # 3. JSON dict with empty Message and empty Errors falls back to compact JSON
    empty_dict_err = MaestroHTTPError(
        "HTTP 400",
        status_code=400,
        response_excerpt='{"Message": "", "Errors": {}}',
    )
    assert '{"Message": "", "Errors": {}}' in str(empty_dict_err)

    # 4. Non-mapping JSON (short and long) falls back to compact JSON with truncation
    short_list_err = MaestroHTTPError("HTTP 400", response_excerpt='["bad request"]')
    assert '["bad request"]' in str(short_list_err)

    long_list_err = MaestroHTTPError("HTTP 400", response_excerpt='["' + ("x" * 400) + '"]')
    assert "..." in str(long_list_err)


@pytest.mark.parametrize(
    ("raw_url", "expected", "secret"),
    [
        (
            "https://ws_user:super-secret@maestro.example.com/integration/V1/bulk/export",
            "https://ws_user:REDACTED@maestro.example.com/integration/V1/bulk/export",
            "super-secret",
        ),
        (
            "https://ws_user:super-secret@maestro.example.com:8443/api?token=tok99&page=1",
            "https://ws_user:REDACTED@maestro.example.com:8443/api?token=REDACTED&page=1",
            "super-secret",
        ),
        (
            "https://bare-api-token@maestro.example.com/api",
            "https://REDACTED@maestro.example.com/api",
            "bare-api-token",
        ),
        (
            "https://user:secret-v6@[::1]:8443/api",
            "https://user:REDACTED@[::1]:8443/api",
            "secret-v6",
        ),
    ],
)
def test_redact_url_masks_embedded_userinfo_credentials(
    raw_url: str,
    expected: str,
    secret: str,
) -> None:
    """Issue #37: redact_url() masks embedded userinfo credentials including IPv6/port URLs."""
    redacted = redact_url(raw_url)
    assert redacted == expected
    assert redacted is not None
    assert secret not in redacted
    assert "tok99" not in redacted
