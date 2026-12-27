"""Unit tests for the maestro-py CLI offline metadata diagnostics."""

from __future__ import annotations

import json
import pathlib

import pytest

from maestro import __version__, cli


def _write_custom_data_dir(directory: pathlib.Path) -> pathlib.Path:
    directory.mkdir(parents=True, exist_ok=True)
    tables_tsv = (
        "Table\tNamespace\tType\tKeyed\tIdentification Fields\n"
        "Part\tMfg\tInput\tY\tName, Site\n"
        "Site\tCore\tInput\tY\tValue\n"
    )
    fields_tsv = (
        "Table\tNamespace\tField\tFieldNameSpace\tKey\tType\treferencedTable\t"
        "Related Namespace\tCorresponding Field\tCorresponding Namespace\n"
        "Part\tMfg\tName\t\tY\tString\t\t\t\t\n"
        "Part\tMfg\tSite\t\tY\tReference\tSite\tCore\t\t\n"
        "Part\tMfg\tParentPart\t\tN\tReference\tPart\t\t\t\n"
        "Part\tMfg\tDescription\t\tN\tString\t\t\t\t\n"
        "Site\tCore\tValue\t\tY\tString\t\t\t\t\n"
    )
    (directory / "Tables.tab").write_text(tables_tsv, encoding="utf-8")
    (directory / "Fields.tab").write_text(fields_tsv, encoding="utf-8")
    return directory


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == f"maestro-py {__version__}"
    assert captured.err == ""


def test_cli_model_no_subcommand_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "tables" in captured.out
    assert "describe" in captured.out


def test_cli_model_tables_lists_packaged_tables(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "tables"])
    assert rc == 0
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert "Mfg::Part" in lines
    assert lines == sorted(lines)
    assert captured.err == ""


def test_cli_model_tables_namespace_and_search_filters(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "tables", "--namespace", "Mfg", "--search", "part"])
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert "Mfg::Part" in lines
    assert all(line.startswith("Mfg::") for line in lines)
    assert all("part" in line.lower() for line in lines)


def test_cli_model_tables_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "tables", "--namespace", "Mfg", "--search", "Part", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    part_entries = [entry for entry in payload if entry["name"] == "Mfg::Part"]
    assert len(part_entries) == 1
    entry = part_entries[0]
    assert entry["namespace"] == "Mfg"
    assert entry["table"] == "Part"
    assert isinstance(entry["is_keyed"], bool)
    assert isinstance(entry["field_count"], int)
    assert entry["field_count"] > 0


def test_cli_model_tables_no_matches(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "tables", "--namespace", "NoSuchNamespace"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == ""

    rc_json = cli.main(["model", "tables", "--namespace", "NoSuchNamespace", "--json"])
    assert rc_json == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_model_describe_valid_table(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "describe", "Mfg::Part"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "Mfg::Part" in captured.out
    assert "Type:" in captured.out
    assert "Keyed:" in captured.out
    assert "Name" in captured.out
    assert "Site" in captured.out
    assert captured.err == ""


def test_cli_model_describe_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["model", "describe", "Mfg::Part", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["name"] == "Mfg::Part"
    assert payload["namespace"] == "Mfg"
    assert payload["table"] == "Part"
    assert isinstance(payload["fields"], list)
    field_names = {col["name"] for col in payload["fields"]}
    assert "Name" in field_names
    assert "Site" in field_names


@pytest.mark.parametrize("bad_table", ["Mfg::DoesNotExist", "Part", "A::B::C"])
def test_cli_model_describe_invalid_table_returns_error(
    capsys: pytest.CaptureFixture[str],
    bad_table: str,
) -> None:
    rc = cli.main(["model", "describe", bad_table])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() != ""


def test_cli_model_custom_data_dir_both_positions(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = _write_custom_data_dir(tmp_path / "model_cache")

    rc1 = cli.main(["model", "--data-dir", str(data_dir), "tables"])
    assert rc1 == 0
    assert capsys.readouterr().out.strip().splitlines() == ["Core::Site", "Mfg::Part"]

    rc2 = cli.main(["model", "describe", "Mfg::Part", "--data-dir", str(data_dir)])
    assert rc2 == 0
    out = capsys.readouterr().out
    assert "Mfg::Part" in out
    assert "Core::Site" in out
    assert "Description" in out


def test_cli_model_missing_data_dir_returns_error(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does_not_exist"
    rc = cli.main(["model", "tables", "--data-dir", str(missing)])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error:" in captured.err.lower()


def test_cli_hello_subcommand_removed(capsys: pytest.CaptureFixture[str]) -> None:
    """Issue #43: starter hello subcommand is removed from the CLI."""
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["hello"])
    assert exc_info.value.code != 0
    captured = capsys.readouterr()
    assert "invalid choice" in captured.err.lower()


def test_cli_doctor_offline_valid_config_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Issue #43: maestro-py doctor validates env config without leaking secrets."""
    monkeypatch.setenv("MAESTRO_URL", "https://maestro.example.com")
    monkeypatch.setenv("MAESTRO_AUTH_TYPE", "basic")
    monkeypatch.setenv("MAESTRO_USERNAME", "svc_user")
    monkeypatch.setenv("MAESTRO_PASSWORD", "super-secret-password-999")
    monkeypatch.setenv("MAESTRO_DEFAULT_SCENARIO", "Sandbox")

    rc = cli.main(["doctor", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "super-secret-password-999" not in captured.out
    assert "super-secret-password-999" not in captured.err
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["base_url"] == "https://maestro.example.com"
    assert payload["auth_type"] == "BasicAuth"
    assert payload["default_scenario"] == "Public::Sandbox"
    assert payload["packaged_model_tables"] > 0
    assert payload["live_checked"] is False


def test_cli_doctor_offline_missing_config_returns_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["doctor"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err.lower()


def test_cli_doctor_live_probe_success_and_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Issue #43: maestro-py doctor --live probes GET /integration/V1/bulk/tableorder."""
    import httpx

    from maestro.client import MaestroClient, MaestroConfig

    monkeypatch.setenv("MAESTRO_URL", "https://maestro.example.com")
    monkeypatch.setenv("MAESTRO_AUTH_TYPE", "basic")
    monkeypatch.setenv("MAESTRO_USERNAME", "svc_user")
    monkeypatch.setenv("MAESTRO_PASSWORD", "live-secret-token")

    probed_paths: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        probed_paths.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={"Tables": [{"Namespace": "Mfg", "Table": "Part"}]})

    def _ok_client_factory(cfg: MaestroConfig) -> MaestroClient:
        return MaestroClient(cfg, transport=httpx.MockTransport(ok_handler))

    monkeypatch.setattr(cli, "_create_client", _ok_client_factory)
    rc = cli.main(["doctor", "--live", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "live-secret-token" not in captured.out
    assert probed_paths == ["GET /integration/V1/bulk/tableorder"]
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["live_checked"] is True
    assert payload["live_ok"] is True

    rc_text = cli.main(["doctor", "--live"])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "doctor: OK" in text_out
    assert "Live Probe: OK" in text_out
    assert "live-secret-token" not in text_out

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    def _fail_client_factory(cfg: MaestroConfig) -> MaestroClient:
        return MaestroClient(cfg, transport=httpx.MockTransport(fail_handler))

    monkeypatch.setattr(cli, "_create_client", _fail_client_factory)
    rc_fail = cli.main(["doctor", "--live"])
    assert rc_fail == 1
    captured_fail = capsys.readouterr()
    assert "live-secret-token" not in captured_fail.err
    assert "error:" in captured_fail.err.lower()


def test_cli_model_sync_exports_live_workbook_to_directory(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Issue #43: maestro-py model sync --out <dir> fetches live DataModel and writes TSVs."""
    import httpx

    from maestro.client import MaestroClient
    from maestro.data_model import DataModel

    monkeypatch.setenv("MAESTRO_URL", "https://maestro.example.com")
    monkeypatch.setenv("MAESTRO_AUTH_TYPE", "basic")
    monkeypatch.setenv("MAESTRO_USERNAME", "svc_user")
    monkeypatch.setenv("MAESTRO_PASSWORD", "sync-secret-pw")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/integration/V1/data/workbook"):
            body = json.loads(request.read().decode("utf-8"))
            ws_name = body["WorkbookParameters"]["WorksheetNames"][0]
            if ws_name == "DataModel_Tables":
                cols = [
                    {"Id": "Name"},
                    {"Id": "Namespace"},
                    {"Id": "Type"},
                    {"Id": "KeyIsOptional"},
                    {"Id": "IdentificationFields"},
                ]
                total = 1
            else:
                cols = [
                    {"Id": "Table"},
                    {"Id": "Namespace"},
                    {"Id": "Name"},
                    {"Id": "Type"},
                    {"Id": "IsKey"},
                ]
                total = 1
            return httpx.Response(
                200,
                json={
                    "Worksheets": [
                        {
                            "Name": ws_name,
                            "QueryHandle": {"QueryID": f"#q_{ws_name}"},
                            "TotalRowCount": total,
                            "Columns": cols,
                        }
                    ]
                },
            )
        ws_name = request.url.params["worksheetName"]
        if ws_name == "DataModel_Tables":
            rows = [{"Values": ["Part", "Mfg", "Input", "N", "Name"]}]
        else:
            rows = [{"Values": ["Part", "Mfg", "Name", "String", "Y"]}]
        return httpx.Response(200, json={"Rows": rows})

    monkeypatch.setattr(
        cli,
        "_create_client",
        lambda cfg: MaestroClient(cfg, transport=httpx.MockTransport(handler)),
    )

    out_dir = tmp_path / "synced_model"
    rc = cli.main(["model", "sync", "--out", str(out_dir), "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "sync-secret-pw" not in captured.out
    payload = json.loads(captured.out)
    assert payload["table_count"] == 1
    assert payload["namespace_count"] == 1
    assert pathlib.Path(payload["output_dir"]) == out_dir

    reloaded = DataModel.from_directory(out_dir)
    assert "Mfg::Part" in reloaded

    out_dir2 = tmp_path / "synced_model_text"
    rc_text = cli.main(["model", "sync", "--out", str(out_dir2), "--scenario", "Sandbox"])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "Synced 1 tables (1 namespaces)" in text_out
    assert "sync-secret-pw" not in text_out
