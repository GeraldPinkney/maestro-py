"""Shared pytest fixtures and session-level quality gates."""

from __future__ import annotations

import os
import pathlib
from typing import Any

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def repo_root() -> pathlib.Path:
    return ROOT


@pytest.fixture(autouse=True)
def isolated_runtime_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from writing logs or state into the repository working tree."""
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("APP_LOG_PATH", str(tmp_path / "app.log"))


# --- ResourceWarning session-fail gate ---------------------------------------------
# `-W error::ResourceWarning` misses unclosed files reported from `__del__` via the
# unraisable hook; collecting warnings here turns any leak into a hard test failure.

_LEAKS: list[tuple[str, str]] = []


def pytest_warning_recorded(
    warning_message: Any,
    when: str,
    nodeid: str,
    location: Any,
) -> None:
    if warning_message.category is ResourceWarning:
        where = f"{os.path.basename(warning_message.filename)}:{warning_message.lineno}"
        _LEAKS.append((where, str(warning_message.message)))


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _LEAKS:
        return
    counts: dict[str, int] = {}
    for where, _ in _LEAKS:
        counts[where] = counts.get(where, 0) + 1
    print(f"\n\nRESOURCE GATE: {len(_LEAKS)} ResourceWarning(s) over {len(counts)} site(s):")
    for where, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {where:34s} {n:4d}")
    session.exitstatus = 1
