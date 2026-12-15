"""Unit tests for Maestro Script execution resource and run_script helper."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from maestro.auth import BasicAuth
from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import (
    MaestroAuthError,
    MaestroDataError,
    MaestroHTTPError,
    MaestroScriptError,
)
from maestro.models import ScriptResult
from maestro.scripts import Script, run_script


def _make_client(handler: Any) -> MaestroClient:
    cfg = MaestroConfig(
        base_url="https://maestro.example.com/rapidresponse",
        auth=BasicAuth("ws_user", "secret-pw"),
    )
    return MaestroClient(cfg, transport=httpx.MockTransport(handler))


def test_script_initial_state_validation_and_parameter_isolation() -> None:
    initial_params = {"newScenario": "Demo_1"}

    with _make_client(lambda _req: httpx.Response(200, json={})) as client:
        script = Script(client, "Ignite_Create_Scenario", scope="Public", parameters=initial_params)
        initial_params["newScenario"] = "MutatedExternally"

        assert script.name == "Ignite_Create_Scenario"
        assert script.scope == "Public"
        assert script.qualified_name == {"Name": "Ignite_Create_Scenario", "Scope": "Public"}
        assert script.parameters == {"newScenario": "Demo_1"}
        assert script.status == "Not Run"
        assert script.console == ""
        assert script.value is None
        assert script.last_result is None
        assert script.last_error is None
        assert "Ignite_Create_Scenario" in repr(script)
        assert "secret-pw" not in repr(script)

        with pytest.raises(MaestroDataError):
            Script(client, "")
        with pytest.raises(MaestroDataError):
            Script(client, "   ")
        with pytest.raises(MaestroDataError):
            Script(client, "Valid", scope="Shared")  # type: ignore[arg-type]


def test_script_execute_success_empty_params_and_reexecution() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode("utf-8"))
        seen.append((str(request.url), payload))
        if not payload:
            return httpx.Response(200, json={"Console": "empty ok", "Value": None})
        return httpx.Response(
            200,
            json={"Console": f"Created {payload['name']}", "Value": payload["name"]},
        )

    with _make_client(handler) as client:
        script = Script(client, "Create_Scenario", scope="Private")
        res1 = script.execute()
        assert res1 == ScriptResult(console="empty ok", value=None, status="Success")
        assert script.status == "Success"
        assert script.console == "empty ok"
        assert script.value is None

        # Per-call override does not mutate stored parameters
        res2 = script.execute(parameters={"name": "S1"})
        assert res2 == ScriptResult(console="Created S1", value="S1", status="Success")
        assert script.parameters == {}
        assert script.value == "S1"

        # Updating stored parameters and re-executing
        script.parameters = {"name": "S2"}
        res3 = script.execute()
        assert res3.value == "S2"

    assert seen[0] == (
        "https://maestro.example.com/rapidresponse/integration/V1/script/Private/Create_Scenario",
        {},
    )
    assert seen[1][1] == {"name": "S1"}
    assert seen[2][1] == {"name": "S2"}


def test_script_url_encodes_special_characters_and_slashes() -> None:
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(200, json={"Console": "", "Value": "ok"})

    with _make_client(handler) as client:
        res = run_script(client, "Sales & Ops / Q1 #1 100% Café")
        assert res.value == "ok"

    assert captured_urls == [
        "https://maestro.example.com/rapidresponse/integration/V1/script/Public/"
        "Sales%20%26%20Ops%20%2F%20Q1%20%231%20100%25%20Caf%C3%A9"
    ]


def test_script_error_raises_loudly_and_resets_prior_state() -> None:
    call_num = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return httpx.Response(200, json={"Console": "ok", "Value": "first"})
        return httpx.Response(
            200,
            json={
                "ScriptError": {
                    "Code": "JavascriptException",
                    "Message": "Shared Scenario already exists",
                    "Console": "Error: Shared Scenario already exists",
                    "ScriptName": "Create_Scenario",
                    "ScriptScope": "Public",
                    "Line": 130,
                    "Character": 4,
                }
            },
        )

    with _make_client(handler) as client:
        script = Script(client, "Create_Scenario")
        first = script.execute()
        assert first.value == "first"

        with pytest.raises(MaestroScriptError) as exc_info:
            script.execute()

        err = exc_info.value
        assert err.code == "JavascriptException"
        assert err.message == "Shared Scenario already exists"
        assert err.console == "Error: Shared Scenario already exists"
        assert err.script_name == "Create_Scenario"
        assert err.script_scope == "Public"
        assert err.line == 130
        assert err.character == 4
        assert err.error_location == "line 130, character 4"

        # State from the 1st run must not bleed through after a failed 2nd run
        assert script.status == "Error"
        assert script.value is None
        assert script.console == "Error: Shared Scenario already exists"
        assert script.last_error is err

        # Opt-in non-raising inspection mode
        non_raising = script.execute(raise_on_error=False)
        assert non_raising == ScriptResult(
            console="Error: Shared Scenario already exists",
            value=None,
            status="Error",
        )
        assert script.status == "Error"


def test_script_error_handles_missing_optional_fields() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ScriptError": {
                    "Code": "RuntimeError",
                    "Message": "boom",
                }
            },
        )

    with _make_client(handler) as client, pytest.raises(MaestroScriptError) as exc_info:
        run_script(client, "FallbackScript", scope="Private")

    err = exc_info.value
    assert err.script_name == "FallbackScript"
    assert err.script_scope == "Private"
    assert err.line is None
    assert err.character is None
    assert err.console == ""


def test_script_propagates_http_and_auth_errors_without_leaking_secrets() -> None:
    with (
        _make_client(lambda _req: httpx.Response(401, text="denied")) as client,
        pytest.raises(MaestroAuthError) as auth_exc,
    ):
        run_script(client, "AnyScript")
    assert "secret-pw" not in str(auth_exc.value)

    with (
        _make_client(lambda _req: httpx.Response(404, text='{"Message":"Script not found"}')) as c2,
        pytest.raises(MaestroHTTPError) as http_exc,
    ):
        run_script(c2, "MissingScript")
    assert http_exc.value.status_code == 404
    assert "Script not found" in str(http_exc.value)
    assert "secret-pw" not in str(http_exc.value)
