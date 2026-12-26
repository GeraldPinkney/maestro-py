"""Shared pytest fixtures and session-level quality gates."""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterator
from typing import Any

import pytest

from maestro.client import MaestroClient, MaestroConfig
from maestro.exceptions import MaestroConfigError
from maestro.models import ScenarioRef, Scope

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


def resolve_live_write_scenario(environ: dict[str, str]) -> ScenarioRef | None:
    """Return a validated non-Enterprise test scenario when live writes are enabled.

    Returns ``None`` when ``MAESTRO_ALLOW_LIVE_WRITES`` is not enabled.
    Raises ``ValueError`` if the configured scenario targets ``Enterprise Data``.
    """
    raw_allow = environ.get("MAESTRO_ALLOW_LIVE_WRITES", "").strip().lower()
    if raw_allow not in {"1", "true", "yes", "on"}:
        return None
    name = environ.get("MAESTRO_TEST_SCENARIO", "Integration").strip() or "Integration"
    if name.lower() == "enterprise data":
        raise ValueError(
            "Refusing live write integration tests against 'Enterprise Data'; "
            "configure a non-production MAESTRO_TEST_SCENARIO (e.g. 'Integration')."
        )
    raw_scope = environ.get("MAESTRO_TEST_SCENARIO_SCOPE", "Public").strip() or "Public"
    if raw_scope not in {"Public", "Private"}:
        raise ValueError(
            f"Invalid MAESTRO_TEST_SCENARIO_SCOPE {raw_scope!r}; expected 'Public' or 'Private'."
        )
    scope: Scope = "Private" if raw_scope == "Private" else "Public"
    return ScenarioRef(name=name, scope=scope)


@pytest.fixture
def live_write_scenario() -> ScenarioRef:
    """Return a validated non-Enterprise ScenarioRef for opt-in live write tests."""
    merged = _read_dotenv(ROOT / ".env")
    merged.update(os.environ)
    try:
        scenario = resolve_live_write_scenario(merged)
    except ValueError as exc:
        pytest.fail(str(exc))
    if scenario is None:
        pytest.skip(
            "Set MAESTRO_ALLOW_LIVE_WRITES=1 (with non-Enterprise MAESTRO_TEST_SCENARIO) "
            "to run live write/delete integration tests"
        )
    return scenario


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


def scrub_ambient_maestro_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remove ambient MAESTRO_* env vars for offline unit tests (keep for integration)."""
    if "integration" in request.node.keywords:
        return
    for key in list(os.environ):
        if key.startswith("MAESTRO_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def isolated_runtime_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolate offline unit tests from ambient MAESTRO_* environment variables."""
    scrub_ambient_maestro_env(request, monkeypatch)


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
