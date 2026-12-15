"""Shared pytest fixtures and session-level quality gates."""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterator
from typing import Any

import pytest

from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import MaestroConfigError

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _read_dotenv(path: pathlib.Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines from an optional local .env file."""
    if not path.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


@pytest.fixture(scope="session")
def repo_root() -> pathlib.Path:
    return ROOT


@pytest.fixture
def live_maestro_config() -> MaestroConfig:
    """Load live Maestro config from env / local .env, skipping if unconfigured."""
    merged = _read_dotenv(ROOT / ".env")
    merged.update(os.environ)
    if not merged.get("MAESTRO_URL", "").strip():
        pytest.skip(
            "Set MAESTRO_URL and credentials in environment or local .env "
            "(see .env.example) to run live integration tests"
        )
    try:
        return MaestroConfig.from_env(merged)
    except MaestroConfigError as exc:
        pytest.skip(f"Incomplete live Maestro configuration: {exc}")


@pytest.fixture
def live_maestro_client(live_maestro_config: MaestroConfig) -> Iterator[MaestroClient]:
    """Yield a context-managed MaestroClient connected to the configured live instance."""
    with MaestroClient(live_maestro_config) as client:
        yield client


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip @pytest.mark.integration tests unless explicitly requested via `-m integration`."""
    markexpr = str(config.getoption("-m") or "")
    if "integration" in markexpr:
        return
    skip_live = pytest.mark.skip(
        reason="Live Maestro integration test (run with `pytest -m integration`)"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_live)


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
