"""Tests for Antigravity workspace lifecycle hooks (`.agents/hooks.json` & guard script)."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
HOOKS_JSON = REPO_ROOT / ".agents" / "hooks.json"
GUARD_SCRIPT = REPO_ROOT / ".agents" / "hooks" / "guard_pretool.py"


def _load_guard_module() -> Any:
    assert GUARD_SCRIPT.is_file(), f"missing guard script at {GUARD_SCRIPT}"
    spec = importlib.util.spec_from_file_location("guard_pretool", GUARD_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hooks_json_schema_and_matchers() -> None:
    assert HOOKS_JSON.is_file()
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data

    pre_tool_matchers: list[str] = []
    commands: list[str] = []
    for hook_def in data.values():
        for entry in hook_def.get("PreToolUse", []):
            pre_tool_matchers.append(entry["matcher"])
            for handler in entry.get("hooks", []):
                commands.append(handler["command"])

    for tool_name in (
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "run_command",
    ):
        assert any(re.search(pattern, tool_name) for pattern in pre_tool_matchers), (
            f"no PreToolUse matcher covers tool {tool_name!r}"
        )
    assert any("guard_pretool.py" in cmd for cmd in commands)


@pytest.mark.parametrize(
    ("tool_name", "arg_key", "target_path"),
    [
        ("write_file", "Path", "/repo/tests/fixtures/sample_golden.json"),
        ("edit_file", "Path", "tests/fixtures/nested/data.json"),
        ("write_to_file", "TargetFile", r"C:\work\project\tests\fixtures\sample_golden.json"),
        ("replace_file_content", "TargetFile", "/repo/tests/fixtures/sample_golden.json"),
    ],
)
def test_guard_denies_fixture_edits_by_default(
    tool_name: str,
    arg_key: str,
    target_path: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALLOW_FIXTURE_EDIT", raising=False)
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": tool_name, "args": {arg_key: target_path}}})
    assert result["decision"] == "deny"


def test_guard_allows_fixture_edit_with_explicit_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOW_FIXTURE_EDIT", "1")
    guard = _load_guard_module()
    result = guard.evaluate(
        {"toolCall": {"name": "edit_file", "args": {"Path": "tests/fixtures/sample_golden.json"}}}
    )
    assert result["decision"] == "allow"


@pytest.mark.parametrize(
    "secret_path",
    [".env", ".env.local", "/etc/app/.service.env", r"C:\repo\.secrets.env"],
)
def test_guard_denies_env_secret_file_edits(secret_path: str) -> None:
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "write_file", "args": {"Path": secret_path}}})
    assert result["decision"] == "deny"


def test_guard_allows_env_example_and_normal_files() -> None:
    guard = _load_guard_module()
    for path in (".env.example", "src/my_package/cli.py", "tests/test_smoke.py"):
        result = guard.evaluate({"toolCall": {"name": "edit_file", "args": {"Path": path}}})
        assert result == {"decision": "allow"}


@pytest.mark.parametrize(
    "cmd",
    [
        "git push --force origin main",
        "git push -f origin master",
        "git push --force-with-lease origin main",
    ],
)
def test_guard_denies_force_push_to_main(cmd: str) -> None:
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
    assert result["decision"] == "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "git push -u origin issue-1-feature",
        "git reset --hard HEAD~1",
        "gh pr create --base main --head issue-1",
        "gh pr merge 2 --rebase --delete-branch",
        "gh issue close 1",
    ],
)
def test_guard_forces_approval_on_remote_or_destructive_commands(
    cmd: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALLOW_AUTONOMOUS_SHIP", raising=False)
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
    assert result["decision"] == "force_ask"


@pytest.mark.parametrize(
    "cmd",
    [
        "git push -u origin issue-1-feature",
        "gh pr create --base main --head issue-1",
        "gh pr merge 2 --rebase --delete-branch",
        "gh issue close 1",
    ],
)
def test_guard_allows_non_destructive_shipping_when_autonomous_session_enabled(
    cmd: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOW_AUTONOMOUS_SHIP", "1")
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
    assert result == {"decision": "allow"}


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("git push --force origin main", "deny"),
        ("git push -f origin master", "deny"),
        ("git push --force-with-lease origin issue-1-feature", "force_ask"),
        ("git push --force origin issue-1-feature", "force_ask"),
        ("git push -f origin issue-1-feature", "force_ask"),
        ("git reset --hard HEAD~1", "force_ask"),
    ],
)
def test_guard_still_blocks_force_push_and_reset_hard_in_autonomous_mode(
    cmd: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOW_AUTONOMOUS_SHIP", "1")
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
    assert result["decision"] == expected


@pytest.mark.parametrize(
    "cmd",
    [
        "uv run pytest",
        "uv run ruff check src tests",
        "git status --short",
        "git commit -m 'feat: starter'",
        "gh issue list --state open",
    ],
)
def test_guard_allows_safe_commands(cmd: str) -> None:
    guard = _load_guard_module()
    result = guard.evaluate({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
    assert result == {"decision": "allow"}


def test_guard_cli_stdin_stdout_contract() -> None:
    payload = json.dumps(
        {"toolCall": {"name": "write_file", "args": {"Path": "tests/fixtures/sample_golden.json"}}}
    )
    proc = subprocess.run(
        [sys.executable, str(GUARD_SCRIPT)],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["decision"] == "deny"


def test_guard_cli_handles_malformed_stdin_safely() -> None:
    proc = subprocess.run(
        [sys.executable, str(GUARD_SCRIPT)],
        input="not-valid-json",
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["decision"] == "allow"
