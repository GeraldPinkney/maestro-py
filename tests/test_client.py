"""Unit tests for MaestroConfig and MaestroClient."""

from __future__ import annotations

import logging
import pathlib

import httpx
import pytest

from maestro.auth import BasicAuth, OAuth2ClientCredentialsAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import MaestroAuthError, MaestroConfigError, MaestroHTTPError
from maestro.models import ENTERPRISE_DATA_SCENARIO, ScenarioRef


def _basic_config(base_url: str = "https://maestro.example.com/rapidresponse/") -> MaestroConfig:
    return MaestroConfig(
        base_url=base_url,
        auth=BasicAuth("ws_user", "very-secret-pw"),
    )


def test_config_normalizes_url_and_validates_fields() -> None:
    cfg = _basic_config("https://maestro.example.com/rapidresponse///")
    assert cfg.base_url == "https://maestro.example.com/rapidresponse"
    assert cfg.default_scenario == ENTERPRISE_DATA_SCENARIO
    assert "very-secret-pw" not in repr(cfg)

    with pytest.raises(MaestroConfigError):
        MaestroConfig(base_url="ftp://invalid", auth=BasicAuth("u", "p"))
    with pytest.raises(MaestroConfigError):
        MaestroConfig(base_url="https://example.com", auth=BasicAuth("u", "p"), max_connections=0)
    with pytest.raises(MaestroConfigError):
        MaestroConfig(base_url="https://example.com", auth=BasicAuth("u", "p"), connect_timeout=0)
    with pytest.raises(MaestroConfigError):
        MaestroConfig(base_url="https://example.com", auth=BasicAuth("u", "p"), read_timeout=-1)


def test_config_from_env_basic_and_oauth2() -> None:
    basic = MaestroConfig.from_env(
        {
            "MAESTRO_URL": "http://localhost/rapidresponse/",
            "MAESTRO_AUTH_TYPE": "basic",
            "MAESTRO_USERNAME": "gpinkney_ws",
            "MAESTRO_PASSWORD": "secret-password",
            "MAESTRO_VERIFY_SSL": "false",
            "MAESTRO_MAX_CONNECTIONS": "4",
            "MAESTRO_WORKSHEETS_SCRIPT": "GP.GetWorkbook.Worksheets",
            "MAESTRO_VARIABLES_SCRIPT": "GP.GetWorkbook.Variables",
        }
    )
    assert basic.base_url == "http://localhost/rapidresponse"
    assert isinstance(basic.auth, BasicAuth)
    assert basic.verify_ssl is False
    assert basic.max_connections == 4
    assert basic.worksheets_script == "GP.GetWorkbook.Worksheets"
    assert basic.variables_script == "GP.GetWorkbook.Variables"

    oauth = MaestroConfig.from_env(
        {
            "MAESTRO_URL": "https://maestro.example.com",
            "MAESTRO_AUTH_TYPE": "oauth2",
            "MAESTRO_CLIENT_ID": "cid",
            "MAESTRO_CLIENT_SECRET": "csecret",
        }
    )
    assert isinstance(oauth.auth, OAuth2ClientCredentialsAuth)
    assert oauth.verify_ssl is True

    with pytest.raises(MaestroConfigError):
        MaestroConfig.from_env({})
    with pytest.raises(MaestroConfigError):
        MaestroConfig.from_env({"MAESTRO_URL": "http://localhost", "MAESTRO_AUTH_TYPE": "kerberos"})


def test_client_endpoint_urls_and_context_manager() -> None:
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"ok": True}))
    with MaestroClient(_basic_config(), transport=transport) as client:
        base = "https://maestro.example.com/rapidresponse"
        assert client.base_url == base
        assert client.oauth2_url == f"{base}/oauth2/token"
        assert client.bulk_export_url == f"{base}/integration/V1/bulk/export"
        assert client.bulk_upload_url == f"{base}/integration/V1/bulk/upload"
        assert client.bulk_remove_url == f"{base}/integration/V1/bulk/remove"
        assert client.workbook_url == f"{base}/integration/V1/data/workbook"
        assert client.workbook_import_url == f"{base}/integration/V1/data/workbook/import"
        assert client.worksheet_url == f"{base}/integration/V1/data/worksheet"
        assert client.script_url == f"{base}/integration/V1/script"
        assert client.default_scenario == ScenarioRef("Enterprise Data", "Public")
        assert client.is_closed is False
        assert "very-secret-pw" not in repr(client)

        data = client.get_json(client.worksheet_url, params={"worksheetName": "A & B"})
        assert data == {"ok": True}

    assert client.is_closed is True
    with pytest.raises(MaestroConfigError):
        client.get_json(client.worksheet_url)


def test_client_sends_auth_and_json_and_never_logs_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"Status": "Success"})

    with (
        caplog.at_level(logging.DEBUG),
        MaestroClient(_basic_config(), transport=httpx.MockTransport(handler)) as client,
    ):
        result = client.post_json(client.bulk_export_url, json_body={"Table": {"Name": "Part"}})

    assert result == {"Status": "Success"}
    assert len(seen) == 1
    assert seen[0].headers["Authorization"].startswith("Basic ")
    assert seen[0].headers["Content-Type"] == "application/json"
    for record in caplog.records:
        assert "very-secret-pw" not in record.getMessage()
        assert "Authorization" not in record.getMessage()


def test_client_retries_once_on_401_for_oauth2_and_fails_on_second_401() -> None:
    token_calls = 0
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, api_calls
        if str(request.url).endswith("/oauth2/token"):
            token_calls += 1
            return httpx.Response(
                200,
                json={"access_token": f"token-{token_calls}", "expires_in": 300},
            )
        api_calls += 1
        if api_calls == 1:
            assert request.headers["Authorization"] == "Bearer token-1"
            return httpx.Response(401, text="expired")
        assert request.headers["Authorization"] == "Bearer token-2"
        return httpx.Response(200, json={"Value": "ok"})

    cfg = MaestroConfig(
        base_url="https://maestro.example.com",
        auth=OAuth2ClientCredentialsAuth(
            client_id="cid",
            client_secret="csec",
            token_url="https://maestro.example.com/oauth2/token",
        ),
    )

    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        assert client.post_json(client.script_url + "/Public/Test", json_body={}) == {"Value": "ok"}
    assert token_calls == 2
    assert api_calls == 2


def test_client_does_not_retry_basic_401_and_maps_http_errors() -> None:
    calls = 0

    def make_transport(status: int, body: str = "err") -> httpx.MockTransport:
        def _handler(_req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(status, text=body)

        return httpx.MockTransport(_handler)

    with (
        MaestroClient(_basic_config(), transport=make_transport(401, "bad auth")) as client,
        pytest.raises(MaestroAuthError) as auth_exc,
    ):
        client.get_json(client.worksheet_url)
    assert calls == 1
    assert "very-secret-pw" not in str(auth_exc.value)

    with (
        MaestroClient(_basic_config(), transport=make_transport(403, "forbidden")) as client,
        pytest.raises(MaestroAuthError),
    ):
        client.get_json(client.worksheet_url)

    for status in (400, 404, 405, 415, 503):
        with (
            MaestroClient(_basic_config(), transport=make_transport(status, "detail")) as client,
            pytest.raises(MaestroHTTPError) as http_exc,
        ):
            client.get_json(client.worksheet_url)
        assert http_exc.value.status_code == status
        assert "very-secret-pw" not in str(http_exc.value)


def test_client_wraps_timeout_and_invalid_json() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with (
        MaestroClient(_basic_config(), transport=httpx.MockTransport(timeout_handler)) as client,
        pytest.raises(MaestroHTTPError) as exc_info,
    ):
        client.get_json(client.worksheet_url)
    assert exc_info.value.status_code is None

    bad_json = httpx.MockTransport(lambda _req: httpx.Response(200, text="<html>oops</html>"))
    with (
        MaestroClient(_basic_config(), transport=bad_json) as client,
        pytest.raises(MaestroHTTPError),
    ):
        client.get_json(client.worksheet_url)


def test_client_redacts_query_secrets_in_structured_logs_and_auth_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    url_with_secret = (
        "https://maestro.example.com/rapidresponse/integration/V1/data/worksheet"
        "?access_token=live-tok-999&pageSize=10"
    )

    def handler_403(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text='{"Message":"Access denied for user"}')

    with (
        caplog.at_level(logging.DEBUG, logger="maestro.client"),
        MaestroClient(_basic_config(), transport=httpx.MockTransport(handler_403)) as client,
        pytest.raises(MaestroAuthError) as exc_info,
    ):
        client.get_json(url_with_secret)

    assert exc_info.value.status_code == 403
    assert "Access denied for user" in (exc_info.value.response_excerpt or "")
    assert "live-tok-999" not in str(exc_info.value)
    maestro_records = [r for r in caplog.records if r.name.startswith("maestro.")]
    assert maestro_records
    for record in maestro_records:
        assert "live-tok-999" not in record.getMessage()
        assert "REDACTED" in record.getMessage()

    caplog.clear()

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with (
        caplog.at_level(logging.DEBUG, logger="maestro.client"),
        MaestroClient(_basic_config(), transport=httpx.MockTransport(failing_handler)) as client,
        pytest.raises(MaestroHTTPError),
    ):
        client.get_json(url_with_secret)

    maestro_records = [r for r in caplog.records if r.name.startswith("maestro.")]
    assert maestro_records
    for record in maestro_records:
        assert "live-tok-999" not in record.getMessage()
        assert "REDACTED" in record.getMessage()


@pytest.mark.parametrize(
    ("env_override", "expected_key"),
    [
        ({"MAESTRO_VERIFY_SSL": "maybe"}, "MAESTRO_VERIFY_SSL"),
        ({"MAESTRO_MAX_CONNECTIONS": "not-an-int"}, "MAESTRO_MAX_CONNECTIONS"),
        ({"MAESTRO_CONNECT_TIMEOUT": "not-a-float"}, "MAESTRO_CONNECT_TIMEOUT"),
        ({"MAESTRO_READ_TIMEOUT": "abc"}, "MAESTRO_READ_TIMEOUT"),
    ],
)
def test_config_from_env_rejects_malformed_numeric_and_bool_values(
    env_override: dict[str, str],
    expected_key: str,
) -> None:
    base_env = {
        "MAESTRO_URL": "http://localhost/rapidresponse",
        "MAESTRO_AUTH_TYPE": "basic",
        "MAESTRO_USERNAME": "u",
        "MAESTRO_PASSWORD": "p",
    }
    base_env.update(env_override)
    with pytest.raises(MaestroConfigError, match=expected_key):
        MaestroConfig.from_env(base_env)


def test_live_write_scenario_guard_blocks_enterprise_data() -> None:
    from conftest import resolve_live_write_scenario

    assert resolve_live_write_scenario({}) is None
    assert resolve_live_write_scenario({"MAESTRO_ALLOW_LIVE_WRITES": "false"}) is None

    integration = resolve_live_write_scenario(
        {"MAESTRO_ALLOW_LIVE_WRITES": "1", "MAESTRO_TEST_SCENARIO": "Integration"}
    )
    assert integration == ScenarioRef("Integration", "Public")

    with pytest.raises(ValueError, match="Enterprise Data"):
        resolve_live_write_scenario(
            {"MAESTRO_ALLOW_LIVE_WRITES": "true", "MAESTRO_TEST_SCENARIO": "Enterprise Data"}
        )
    with pytest.raises(ValueError, match="Enterprise Data"):
        resolve_live_write_scenario(
            {"MAESTRO_ALLOW_LIVE_WRITES": "1", "MAESTRO_TEST_SCENARIO": "  enterprise data  "}
        )


def test_env_example_uses_placeholders_and_documents_all_config_vars(
    repo_root: pathlib.Path,
) -> None:
    from conftest import _read_dotenv

    env_example = repo_root / ".env.example"
    raw_text = env_example.read_text(encoding="utf-8")
    parsed = _read_dotenv(env_example)

    assert parsed["MAESTRO_URL"] == "https://maestro.example.com"
    assert parsed["MAESTRO_AUTH_TYPE"] == "basic"
    assert parsed["MAESTRO_USERNAME"] == "CHANGE_ME"
    assert parsed["MAESTRO_PASSWORD"] == "CHANGE_ME"
    assert "MAESTRO_CLIENT_ID=CHANGE_ME" in raw_text
    assert "MAESTRO_CLIENT_SECRET=CHANGE_ME" in raw_text

    expected_documented_vars = (
        "MAESTRO_URL",
        "MAESTRO_AUTH_TYPE",
        "MAESTRO_USERNAME",
        "MAESTRO_PASSWORD",
        "MAESTRO_CLIENT_ID",
        "MAESTRO_CLIENT_SECRET",
        "MAESTRO_VERIFY_SSL",
        "MAESTRO_MAX_CONNECTIONS",
        "MAESTRO_CONNECT_TIMEOUT",
        "MAESTRO_READ_TIMEOUT",
        "MAESTRO_WORKSHEETS_SCRIPT",
        "MAESTRO_VARIABLES_SCRIPT",
    )
    for var in expected_documented_vars:
        assert var in raw_text, f"{var} missing from .env.example"

    cfg = MaestroConfig.from_env(parsed)
    assert cfg.base_url == "https://maestro.example.com"


def test_read_dotenv_handles_missing_comments_and_quotes(tmp_path: pathlib.Path) -> None:
    from conftest import _read_dotenv

    assert _read_dotenv(tmp_path / "missing.env") == {}

    sample = tmp_path / "sample.env"
    sample.write_text(
        "# comment\n"
        "\n"
        "INVALID_LINE_WITHOUT_EQUALS\n"
        'MAESTRO_URL = "https://maestro.example.com"\n'
        "MAESTRO_USERNAME='demo_user'\n"
        "MAESTRO_AUTH_TYPE=basic\n",
        encoding="utf-8",
    )
    assert _read_dotenv(sample) == {
        "MAESTRO_URL": "https://maestro.example.com",
        "MAESTRO_USERNAME": "demo_user",
        "MAESTRO_AUTH_TYPE": "basic",
    }


def test_integration_collection_hook_skips_by_default_and_runs_when_selected() -> None:
    from types import SimpleNamespace

    from conftest import pytest_collection_modifyitems

    class _DummyItem:
        def __init__(self, keywords: set[str]) -> None:
            self.keywords = keywords
            self.markers: list[pytest.MarkDecorator] = []

        def add_marker(self, marker: pytest.MarkDecorator) -> None:
            self.markers.append(marker)

    def _cfg(markexpr: str) -> SimpleNamespace:
        return SimpleNamespace(getoption=lambda _opt: markexpr)

    int_item = _DummyItem({"integration"})
    unit_item = _DummyItem(set())
    pytest_collection_modifyitems(_cfg(""), [int_item, unit_item])  # type: ignore[arg-type]
    assert len(int_item.markers) == 1
    assert unit_item.markers == []

    int_item_selected = _DummyItem({"integration"})
    pytest_collection_modifyitems(
        _cfg("integration"),  # type: ignore[arg-type]
        [int_item_selected],  # type: ignore[list-item]
    )
    assert int_item_selected.markers == []


def test_config_rejects_embedded_userinfo_credentials_without_leaking_secret() -> None:
    """Issue #37: MaestroConfig rejects embedded credentials in base_url."""
    with pytest.raises(MaestroConfigError) as exc_info:
        MaestroConfig(
            base_url="https://ws_user:leaked-pw-123@maestro.example.com/rapidresponse",
            auth=BasicAuth("ws_user", "pw"),
        )
    assert "leaked-pw-123" not in str(exc_info.value)
    assert "credentials" in str(exc_info.value).lower()

    # Invalid scheme with embedded credentials also redacts password
    with pytest.raises(MaestroConfigError) as scheme_exc:
        MaestroConfig(
            base_url="ftp://ws_user:leaked-ftp-pw@maestro.example.com",
            auth=BasicAuth("ws_user", "pw"),
        )
    assert "leaked-ftp-pw" not in str(scheme_exc.value)


def test_client_concurrent_401_triggers_single_oauth2_refresh() -> None:
    """Issue #37: concurrent workers receiving 401 on stale token-1 refresh only once."""
    import concurrent.futures
    import threading

    barrier = threading.Barrier(2, timeout=5.0)
    lock = threading.Lock()
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if str(request.url).endswith("/oauth2/token"):
            with lock:
                token_calls += 1
                tok = f"token-{token_calls}"
            return httpx.Response(200, json={"access_token": tok, "expires_in": 300})

        if request.headers["Authorization"] == "Bearer token-1":
            # Force both worker threads to experience 401 on token-1 concurrently
            barrier.wait()
            return httpx.Response(401, text="expired")

        assert request.headers["Authorization"] == "Bearer token-2"
        return httpx.Response(200, json={"ok": True})

    cfg = MaestroConfig(
        base_url="https://maestro.example.com",
        auth=OAuth2ClientCredentialsAuth(
            client_id="cid",
            client_secret="csec",
            token_url="https://maestro.example.com/oauth2/token",
        ),
        max_connections=4,
    )

    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        # Seed token-1 so both workers start with the same soon-to-expire token
        client.authenticate()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(client.get_json, client.worksheet_url)
            f2 = pool.submit(client.get_json, client.worksheet_url)
            assert f1.result() == {"ok": True}
            assert f2.result() == {"ok": True}

    # Initial token-1 + exactly ONE refresh to token-2 (no redundant token-3!)
    assert token_calls == 2
