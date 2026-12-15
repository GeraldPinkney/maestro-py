---
trigger: glob
globs: "**/.github/**, **/pyproject.toml, **/Dockerfile, **/docker-compose.yml"
description: "Packaging, dependency, GitHub Actions security, and container hygiene rules."
---

# CI, Packaging & Container Rules

- **Single source of truth:** Keep project metadata, `[project.scripts]`, `[dependency-groups]`, `ruff`, `mypy`, `pytest`, and `coverage` configuration consolidated in `pyproject.toml` and pinned in `uv.lock`.
- **Approval before new dependencies:** Never add runtime or dev dependencies without explicit owner confirmation.
- **GitHub Actions hardening:** Always declare least-privilege `permissions: contents: read`, use `concurrency:` cancellation, run `uv sync --locked`, and keep a single top-level `check` aggregator job for branch protection.
- **Container hygiene (`Dockerfile` / `docker-compose.yml`):** Use multi-stage builds with `uv sync --locked --no-dev`, run as a non-root `USER`, keep `.dockerignore` excluding `.git/`, `.env*`, and tests, and prefer read-only root filesystems with `no-new-privileges:true`.
