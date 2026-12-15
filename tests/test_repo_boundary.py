#!/usr/bin/env python3
"""Gate: enforce repository script membership and a clean repository root.

Every tracked `.py`/`.sh` file must:
  1. Live inside an organized directory (no stray scripts at repo root), and
  2. Be classified in `tests/repo_boundary_allowlist.json` with a valid role,
     non-empty owner, and reason.

Stale entries in `tests/repo_boundary_allowlist.json` also fail the gate.

Run via pytest or directly:

    uv run python tests/test_repo_boundary.py
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
ALLOWLIST = HERE / "repo_boundary_allowlist.json"

TRACKED_SUFFIXES = (".py", ".sh")
VALID_ROLES = {
    "package",
    "cli_entry",
    "script",
    "hook",
    "test",
    "ops",
}


def tracked_files(root: pathlib.Path = ROOT) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise SystemExit(f"git ls-files failed: {out.stderr.strip()}")
    return [p for p in out.stdout.splitlines() if p.endswith(TRACKED_SUFFIXES)]


def load_allowlist(path: pathlib.Path = ALLOWLIST) -> dict[str, dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def check(
    root: pathlib.Path = ROOT,
    allowlist: dict[str, dict[str, Any]] | None = None,
    files: list[str] | None = None,
) -> list[str]:
    """Return boundary errors for tracked scripts in `root`."""
    mapping = load_allowlist() if allowlist is None else allowlist
    tracked = tracked_files(root) if files is None else list(files)
    errors: list[str] = []

    for path in tracked:
        if "/" not in path:
            errors.append(
                f"ROOT_SCRIPT {path}: stray script at repository root — move under src/, "
                "scripts/, or tests/"
            )
        meta = mapping.get(path)
        if meta is None:
            errors.append(
                f"UNCLASSIFIED {path}: not in tests/repo_boundary_allowlist.json — "
                "classify it (role + owner + reason) or remove it"
            )
            continue
        role = meta.get("role")
        if role not in VALID_ROLES:
            errors.append(f"BAD_ROLE {path}: role {role!r} is not one of {sorted(VALID_ROLES)}")
        if not meta.get("owner"):
            errors.append(f"NO_OWNER {path}: classification must name an owner")
        if not meta.get("reason"):
            errors.append(f"NO_REASON {path}: classification must explain why the file exists")

    tracked_set = set(tracked)
    for path in mapping:
        if path not in tracked_set:
            errors.append(f"STALE_ALLOWLIST {path}: classified but not tracked — remove the entry")

    return errors


def main() -> int:
    files = tracked_files()
    errors = check(files=files)
    print(f"{len(files)} tracked script(s) checked against repo_boundary_allowlist.json")
    for err in errors:
        print("FAIL " + err)
    status = "ALL BOUNDARY CHECKS PASSED" if not errors else f"{len(errors)} BOUNDARY FAILURE(S)"
    print(f"=== {status} ===")
    return 1 if errors else 0


# --- gate self-tests on synthetic repos --------------------------------------------


def test_clean_repo_passes() -> None:
    errors = check(
        files=["src/app/main.py"],
        allowlist={"src/app/main.py": {"role": "package", "owner": "core", "reason": "main"}},
    )
    assert errors == []


def test_unclassified_script_fails() -> None:
    errors = check(files=["scripts/stray.py"], allowlist={})
    assert any(e.startswith("UNCLASSIFIED scripts/stray.py") for e in errors)


def test_stray_root_script_fails() -> None:
    errors = check(
        files=["stray.py"],
        allowlist={"stray.py": {"role": "script", "owner": "core", "reason": "temp"}},
    )
    assert any(e.startswith("ROOT_SCRIPT stray.py") for e in errors)


def test_bad_role_missing_owner_and_reason_fail() -> None:
    errors = check(
        files=["src/app/a.py"],
        allowlist={"src/app/a.py": {"role": "wizard", "owner": "", "reason": ""}},
    )
    assert any(e.startswith("BAD_ROLE src/app/a.py") for e in errors)
    assert any(e.startswith("NO_OWNER src/app/a.py") for e in errors)
    assert any(e.startswith("NO_REASON src/app/a.py") for e in errors)


def test_stale_allowlist_entry_fails() -> None:
    errors = check(
        files=[],
        allowlist={"src/app/gone.py": {"role": "package", "owner": "core", "reason": "removed"}},
    )
    assert any(e.startswith("STALE_ALLOWLIST src/app/gone.py") for e in errors)


def test_repo_passes_its_own_boundary_check() -> None:
    assert check() == []


if __name__ == "__main__":
    sys.exit(main())
