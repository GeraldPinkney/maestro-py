"""End-to-end tests for scripts/bootstrap.py renaming and optional overlay toggles."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap.py"

_COPY_IGNORE = shutil.ignore_patterns(
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "htmlcov",
    ".coverage*",
)


def _load_bootstrap() -> Any:
    spec = importlib.util.spec_from_file_location("bootstrap", BOOTSTRAP_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_template(tmp_path: pathlib.Path) -> pathlib.Path:
    dest = tmp_path / "demo-service"
    shutil.copytree(REPO_ROOT, dest, ignore=_COPY_IGNORE)
    return dest


def test_bootstrap_renames_project_and_updates_allowlist(tmp_path: pathlib.Path) -> None:
    dest = _copy_template(tmp_path)
    mod = _load_bootstrap()

    mod.bootstrap(
        dest,
        project_name="demo-service",
        package_name="demo_service",
        github_owner="acme-org",
        description="Demo telemetry service.",
        cleanup_template_files=True,
    )

    assert not (dest / "src" / "my_package").exists()
    assert (dest / "src" / "demo_service" / "cli.py").is_file()
    assert not (dest / "copier.yml").exists()
    assert not (dest / "scripts" / "bootstrap.py").exists()
    assert not (dest / "tests" / "test_bootstrap.py").exists()

    pyproject = (dest / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "demo-service"' in pyproject
    assert 'demo-service = "demo_service.cli:main"' in pyproject
    assert 'packages = ["src/demo_service"]' in pyproject
    assert "my_package" not in pyproject
    assert "my-project" not in pyproject

    dockerfile = (dest / "Dockerfile").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["demo-service"]' in dockerfile

    allowlist = json.loads(
        (dest / "tests" / "repo_boundary_allowlist.json").read_text(encoding="utf-8")
    )
    assert "src/demo_service/cli.py" in allowlist
    assert "src/my_package/cli.py" not in allowlist
    assert "scripts/bootstrap.py" not in allowlist
    assert "tests/test_bootstrap.py" not in allowlist


def test_bootstrap_can_disable_all_optional_overlays(tmp_path: pathlib.Path) -> None:
    dest = _copy_template(tmp_path)
    mod = _load_bootstrap()

    mod.bootstrap(
        dest,
        project_name="minimal-lib",
        package_name="minimal_lib",
        github_owner="acme-org",
        description="Minimal library.",
        include_docker=False,
        include_repo_boundary=False,
        include_golden_fixtures=False,
        include_agent_hooks=False,
        cleanup_template_files=True,
    )

    for removed in (
        "Dockerfile",
        ".dockerignore",
        "docker-compose.yml",
        "tests/test_docker_overlay.py",
        "tests/fixture_checksums.sha256",
        "tests/test_fixture_integrity.py",
        "tests/fixtures",
        "tests/test_repo_boundary.py",
        "tests/repo_boundary_allowlist.json",
        ".agents/hooks.json",
        ".agents/hooks",
        "tests/test_agent_hooks.py",
        "copier.yml",
    ):
        assert not (dest / removed).exists(), f"{removed} should have been removed"

    ci_text = (dest / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "test_fixture_integrity.py" not in ci_text
    assert "test_repo_boundary.py" not in ci_text
    assert ".agents/hooks" not in ci_text
    assert "--cov=minimal_lib" in ci_text


def test_bootstrap_rejects_invalid_names(tmp_path: pathlib.Path) -> None:
    mod = _load_bootstrap()
    with pytest.raises(ValueError, match="project-name"):
        mod.bootstrap(
            tmp_path,
            project_name="Bad_Name!",
            package_name="bad_name",
            github_owner="acme",
            description="x",
        )
    with pytest.raises(ValueError, match="package-name"):
        mod.bootstrap(
            tmp_path,
            project_name="good-name",
            package_name="123-bad",
            github_owner="acme",
            description="x",
        )
