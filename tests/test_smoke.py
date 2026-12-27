"""Fresh-interpreter import smoke tests and starter package unit tests."""

from __future__ import annotations

import datetime
import json
import pathlib
import subprocess
import sys

import pytest

from maestro import __version__, cli, logging_utils


def test_package_and_cli_import_cleanly_in_fresh_interpreter(repo_root: pathlib.Path) -> None:
    """Importing the package and CLI module must produce zero stderr output."""
    proc = subprocess.run(
        [sys.executable, "-c", "import maestro, maestro.cli, maestro.logging_utils"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""


def test_cli_no_subcommand_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main([])
    assert rc == 0
    out = capsys.readouterr().out.lower()
    assert "usage:" in out
    assert "doctor" in out
    assert "model" in out


def test_golden_bulk_export_contract(repo_root: pathlib.Path) -> None:
    """Verify DataTable.refresh() against the pinned bulk export golden contract."""
    import httpx

    from maestro import BasicAuth, DataModel, DataTable, MaestroClient, MaestroConfig

    fixture = json.loads(
        (repo_root / "tests" / "fixtures" / "bulk_export_contract.json").read_text(encoding="utf-8")
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=fixture["init_response"])
        return httpx.Response(200, json=fixture["page_response"])

    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    dm = DataModel.from_package()
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        table = DataTable(client, dm, fixture["table"], columns=fixture["columns"])
        rows = table.refresh()
    assert [row.to_dict() for row in rows] == fixture["expected_records"]


def test_golden_workbook_export_contract(repo_root: pathlib.Path) -> None:
    """Verify Worksheet.refresh() against the pinned workbook export golden contract."""
    import httpx

    from maestro import BasicAuth, MaestroClient, MaestroConfig, Worksheet

    fixture = json.loads(
        (repo_root / "tests" / "fixtures" / "workbook_export_contract.json").read_text(
            encoding="utf-8"
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=fixture["init_response"])
        return httpx.Response(200, json=fixture["page_response"])

    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    with MaestroClient(cfg, transport=httpx.MockTransport(handler)) as client:
        ws = Worksheet(client, workbook=fixture["workbook"], name=fixture["worksheet"])
        rows = ws.refresh()
    assert [row.to_dict() for row in rows] == fixture["expected_records"]


def test_golden_script_error_contract(repo_root: pathlib.Path) -> None:
    """Verify Script.execute() against the pinned script error golden contract."""
    import httpx

    from maestro import BasicAuth, MaestroClient, MaestroConfig, MaestroScriptError, Script

    fixture = json.loads(
        (repo_root / "tests" / "fixtures" / "script_error_contract.json").read_text(
            encoding="utf-8"
        )
    )

    cfg = MaestroConfig(base_url="https://maestro.example.com", auth=BasicAuth("u", "p"))
    with (
        MaestroClient(
            cfg,
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json=fixture["response"])
            ),
        ) as client,
        pytest.raises(MaestroScriptError) as exc_info,
    ):
        Script(client, fixture["script_name"], scope=fixture["script_scope"]).execute()

    assert exc_info.value.code == fixture["expected_code"]
    assert exc_info.value.error_location == fixture["expected_location"]


def test_version_is_defined(repo_root: pathlib.Path) -> None:
    import tomllib

    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]


def test_logging_utils_formats_and_appends_utc_jsonl(tmp_path: pathlib.Path) -> None:
    fixed = datetime.datetime(2026, 12, 7, 12, 30, 0, tzinfo=datetime.UTC)
    log_file = tmp_path / "logs" / "events.jsonl"
    written = logging_utils.append_event(log_file, "startup", now=fixed, ok=True, count=3)

    record = json.loads(written)
    assert record == {
        "count": 3,
        "event": "startup",
        "level": "INFO",
        "ok": True,
        "ts": "2026-12-07T12:30:00Z",
    }
    assert log_file.read_text(encoding="utf-8").splitlines() == [written]


def test_public_api_all_contains_expected_symbols() -> None:
    import maestro

    expected = {
        "__version__",
        "ALL_PARTS_FILTER",
        "ALL_SITES",
        "AuthStrategy",
        "BasicAuth",
        "BulkOperationResult",
        "Cell",
        "ColumnSchema",
        "DataModel",
        "DataRow",
        "DataTable",
        "ENTERPRISE_DATA_SCENARIO",
        "FilterRef",
        "MaestroAuthError",
        "MaestroClient",
        "MaestroConfig",
        "MaestroConfigError",
        "MaestroDataError",
        "MaestroError",
        "MaestroHTTPError",
        "MaestroModelError",
        "MaestroScriptError",
        "OAuth2ClientCredentialsAuth",
        "ScenarioRef",
        "Script",
        "ScriptResult",
        "TableRef",
        "TableSchema",
        "Workbook",
        "WorkbookRef",
        "Worksheet",
        "WorksheetColumn",
        "WorksheetImportResult",
        "WorksheetRow",
        "calc_optimal_page_size",
        "normalize_handle_id",
        "redact_url",
        "run_script",
    }
    exported = set(maestro.__all__)
    assert expected.issubset(exported)
    for name in maestro.__all__:
        assert hasattr(maestro, name), f"Missing exported symbol: {name}"


def test_public_facade_imports_cleanly_in_fresh_interpreter(repo_root: pathlib.Path) -> None:
    """Importing top-level maestro and accessing every __all__ symbol has zero side effects."""
    script = (
        "import maestro; "
        "missing = [n for n in maestro.__all__ if not hasattr(maestro, n)]; "
        "assert not missing, missing"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    assert proc.stderr == ""
