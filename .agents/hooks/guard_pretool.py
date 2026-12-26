#!/usr/bin/env python3
"""Antigravity PreToolUse safety guard hook.

Reads Antigravity's JSON hook payload from stdin and outputs a JSON decision
(`allow`, `force_ask`, or `deny`) to stdout. Stdlib-only so it works identically
across Linux, macOS, and Windows.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from typing import Any

_FILE_EDIT_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
}

_FIXTURE_PATH_RE = re.compile(r"(?:^|/)tests/fixtures(?:/|$)", re.IGNORECASE)
_GIT_PUSH_RE = re.compile(r"(?:^|[;&|]\s*)git(?:\s+-\S+(?:\s+\S+)?)*\s+push\b", re.IGNORECASE)
_GIT_FORCE_ANY_RE = re.compile(
    r"(?:^|[;&|]\s*)git(?:\s+-\S+(?:\s+\S+)?)*\s+push\b[^\n;&|]*(?:--force(?:-with-lease)?|-f)\b",
    re.IGNORECASE,
)
_GIT_FORCE_MAIN_RE = re.compile(
    r"(?:^|[;&|]\s*)git(?:\s+-\S+(?:\s+\S+)?)*\s+push\b[^\n;&|]*(?:--force(?:-with-lease)?|-f)\b[^\n;&|]*\b(?:main|master)\b",
    re.IGNORECASE,
)
_GIT_RESET_HARD_RE = re.compile(
    r"(?:^|[;&|]\s*)git(?:\s+-\S+(?:\s+\S+)?)*\s+reset\b[^\n;&|]*--hard\b",
    re.IGNORECASE,
)
_GH_APPROVAL_GATE_RE = re.compile(
    r"(?:^|[;&|]\s*)gh\s+(?:pr\s+(?:create|merge)|issue\s+close)\b",
    re.IGNORECASE,
)


def _normalize_path(raw_path: str) -> str:
    return raw_path.replace("\\", "/").strip()


def _is_env_secret_file(norm_path: str) -> bool:
    name = posixpath.basename(norm_path).lower()
    if name in {".env.example", ".env.template", ".env.sample"}:
        return False
    return name == ".env" or name.startswith(".env.") or name.endswith(".env")


def _evaluate_file_edit(args: dict[str, Any]) -> dict[str, str]:
    raw_path = args.get("Path") or args.get("TargetFile") or ""
    if not isinstance(raw_path, str) or not raw_path:
        return {"decision": "allow"}

    norm_path = _normalize_path(raw_path)

    if _is_env_secret_file(norm_path):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked edit to credential/secret file {raw_path!r}. "
                "Never modify or commit .env* secret files (see AGENTS.md and SECURITY.md)."
            ),
        }

    if _FIXTURE_PATH_RE.search(norm_path) and os.environ.get("ALLOW_FIXTURE_EDIT") != "1":
        return {
            "decision": "deny",
            "reason": (
                f"Blocked edit to protected fixture {raw_path!r}. "
                "See .agents/rules/tests-and-fixtures.md — set ALLOW_FIXTURE_EDIT=1 only "
                "after explicit owner approval."
            ),
        }

    return {"decision": "allow"}


def _evaluate_command(args: dict[str, Any]) -> dict[str, str]:
    cmd = args.get("CommandLine") or ""
    if not isinstance(cmd, str) or not cmd.strip():
        return {"decision": "allow"}

    if _GIT_FORCE_MAIN_RE.search(cmd):
        return {
            "decision": "deny",
            "reason": "Blocked force-push targeting main/master.",
        }

    if _GIT_FORCE_ANY_RE.search(cmd) or _GIT_RESET_HARD_RE.search(cmd):
        return {
            "decision": "force_ask",
            "reason": (
                "Destructive git action (`git push --force/-f`, `git reset --hard`) "
                "always requires explicit confirmation (AGENTS.md approval gate)."
            ),
        }

    if (_GIT_PUSH_RE.search(cmd) or _GH_APPROVAL_GATE_RE.search(cmd)) and os.environ.get(
        "ALLOW_AUTONOMOUS_SHIP"
    ) != "1":
        return {
            "decision": "force_ask",
            "reason": (
                "Remote git/GitHub action (`git push`, `gh pr create/merge`, `gh issue close`) "
                "requires explicit confirmation unless session autonomous mode is enabled "
                "(ALLOW_AUTONOMOUS_SHIP=1; see AGENTS.md)."
            ),
        }

    return {"decision": "allow"}


def evaluate(payload: dict[str, Any]) -> dict[str, str]:
    """Evaluate a PreToolUse hook payload and return an Antigravity decision object."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}

    tool_name = tool_call.get("name")
    args = tool_call.get("args")
    if not isinstance(tool_name, str) or not isinstance(args, dict):
        return {"decision": "allow"}

    if tool_name in _FILE_EDIT_TOOLS:
        return _evaluate_file_edit(args)
    if tool_name == "run_command":
        return _evaluate_command(args)
    return {"decision": "allow"}


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    decision = evaluate(payload) if isinstance(payload, dict) else {"decision": "allow"}
    print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
