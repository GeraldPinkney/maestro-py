"""Opt-in live integration tests for Maestro Script execution."""

from __future__ import annotations

import json
import os

import pytest

from maestro.client import MaestroClient
from maestro.exceptions import MaestroHTTPError, MaestroScriptError
from maestro.scripts import Script, run_script

pytestmark = pytest.mark.integration


def test_live_script_variables_success(live_maestro_client: MaestroClient) -> None:
    """Verify executing GP.GetWorkbook.Variables returns valid variable metadata."""
    script_name = os.environ.get("MAESTRO_VARIABLES_SCRIPT", "GP.GetWorkbook.Variables").strip()
    workbook_name = os.environ.get("MAESTRO_HELPER_WORKBOOK", "KXSHelperREST").strip()

    try:
        result = run_script(
            live_maestro_client,
            script_name,
            scope="Public",
            parameters={
                "SharedWorkbookName": workbook_name,
                "IsIncludeHiddenWorksheet": False,
                "loggingLevel": "2",
            },
        )
    except MaestroHTTPError as exc:
        if exc.status_code == 404:
            pytest.skip(f"Helper script {script_name!r} not uploaded in local Maestro: {exc}")
        raise

    assert result.status == "Success"
    assert isinstance(result.value, str)
    assert result.value.strip()
    parsed = json.loads(f"[{result.value}]")
    assert isinstance(parsed, list)
    assert len(parsed) > 0


def test_live_script_error_surfaces_maestro_script_error(
    live_maestro_client: MaestroClient,
) -> None:
    """Verify a live Maestro ScriptError payload raises MaestroScriptError with location."""
    script_name = os.environ.get("MAESTRO_WORKSHEETS_SCRIPT", "GP.GetWorkbook.Worksheets").strip()
    script = Script(
        live_maestro_client,
        script_name,
        scope="Public",
        parameters={
            "SharedWorkbookName": "__MAESTRO_PY_NONEXISTENT_WORKBOOK__",
            "IsIncludeHiddenWorksheet": False,
            "loggingLevel": "2",
        },
    )

    try:
        with pytest.raises(MaestroScriptError) as exc_info:
            script.execute()
    except MaestroHTTPError as exc:
        if exc.status_code == 404:
            pytest.skip(f"Helper script {script_name!r} not uploaded in local Maestro: {exc}")
        raise

    err = exc_info.value
    assert err.code
    assert "__MAESTRO_PY_NONEXISTENT_WORKBOOK__" in err.message
    assert err.script_name == script_name
    assert err.line is not None
    assert err.character is not None
    assert script.status == "Error"
