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
