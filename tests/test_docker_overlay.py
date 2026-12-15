"""Static contract tests for the optional Docker packaging overlay."""

from __future__ import annotations

import pathlib


def test_dockerfile_uses_multistage_locked_uv_and_non_root_user(repo_root: pathlib.Path) -> None:
    dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.count("FROM ") >= 2, "expected multi-stage Dockerfile"
    assert "uv sync --locked" in dockerfile
    assert "--no-dev" in dockerfile
    assert "USER appuser" in dockerfile
    assert 'ENTRYPOINT ["my-project"]' in dockerfile


def test_dockerignore_excludes_git_secrets_and_tests(repo_root: pathlib.Path) -> None:
    lines = set((repo_root / ".dockerignore").read_text(encoding="utf-8").splitlines())
    for required in (".git/", ".venv/", ".env", ".env.*", "tests/", ".agents/"):
        assert required in lines, f"{required!r} must be listed in .dockerignore"


def test_docker_compose_hardens_runtime(repo_root: pathlib.Path) -> None:
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "image: my-project:local" in compose
