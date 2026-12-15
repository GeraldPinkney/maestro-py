"""Fresh-interpreter import smoke tests and starter package unit tests."""

from __future__ import annotations

import datetime
import json
import pathlib
import subprocess
import sys

from my_package import __version__, cli, logging_utils


def test_package_and_cli_import_cleanly_in_fresh_interpreter(repo_root: pathlib.Path) -> None:
    """Importing the package and CLI module must produce zero stderr output."""
    proc = subprocess.run(
        [sys.executable, "-c", "import my_package, my_package.cli, my_package.logging_utils"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""


def test_cli_hello_matches_golden_fixture(capsys, repo_root: pathlib.Path) -> None:
    rc = cli.main(["hello"])
    assert rc == 0
    captured = capsys.readouterr()
    expected_path = repo_root / "tests" / "fixtures" / "sample_golden.json"
    if expected_path.is_file():
        golden = json.loads(expected_path.read_text(encoding="utf-8"))
        assert captured.out.strip() == golden["greeting"]
    else:
        assert captured.out.strip() == "Hello, world!"


def test_cli_hello_custom_name(capsys) -> None:
    rc = cli.main(["hello", "--name", "Antigravity"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "Hello, Antigravity!"


def test_cli_no_subcommand_prints_help(capsys) -> None:
    rc = cli.main([])
    assert rc == 0
    assert "usage:" in capsys.readouterr().out.lower()


def test_version_is_defined() -> None:
    assert __version__ == "0.1.0"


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
