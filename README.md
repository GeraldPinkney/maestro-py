# agentic-python-template (`my-project`)

A reusable, opinionated Python project template built for **Antigravity (`agy`)** and modern agentic coding workflows. It works out of the box both as a **GitHub Template Repository** (*"Use this template"*) and as a **Copier template**.

## What Is Included

- **Agent Governance (`.agents/` + `AGENTS.md`):**
  - Lean always-on [AGENTS.md](AGENTS.md) following the open `AGENTS.md` standard.
  - Glob-scoped rules under `.agents/rules/` (`python-style.md`, `tests-and-fixtures.md`, `ci-and-packaging.md`).
  - Progressive-disclosure skills under `.agents/skills/` (`issue-tdd-workflow` + `references/premortem-checklist.md`, `github-tracking`, `review-diff`, `evolve-conventions`).
  - Deterministic Antigravity `PreToolUse` safety hook (`.agents/hooks.json` + `.agents/hooks/guard_pretool.py`) with full unit test coverage.
- **Executable Quality Engineering (`tests/`):**
  - `ResourceWarning` session-fail gate and temp-dir isolation in `tests/conftest.py`.
  - Fresh-interpreter package & CLI import smoke test (`tests/test_smoke.py`).
  - Single-source SHA-256 golden fixture integrity manifest (`tests/fixture_checksums.sha256` + `tests/test_fixture_integrity.py`).
  - Generalized repository boundary & root-cleanliness gate (`tests/repo_boundary_allowlist.json` + `tests/test_repo_boundary.py`).
- **Modern Python Packaging & Hardened CI:**
  - Single-source `pyproject.toml` (`uv`, `hatchling`, `[project.scripts]`, `ruff` check + format, `mypy --strict`, `pytest`, `coverage`, `pip-audit`).
  - Cross-OS GitHub Actions matrix (`ubuntu-latest` + `windows-latest`, Python 3.12 & 3.13) with least-privilege `permissions: contents: read`, `concurrency`, `pip-audit`, JUnit + coverage step summary, and a single `check` aggregator job for branch protection.
  - `.pre-commit-config.yaml`, `.editorconfig`, `.gitattributes`, `.github/dependabot.yml`, `docs/adr/`, `docs/reviews/`, and agent-ready issue/PR templates.
- **Optional Docker Overlay:**
  - Multi-stage `uv`-based `Dockerfile` running as non-root `appuser`, `.dockerignore`, `docker-compose.yml`, and static contract tests (`tests/test_docker_overlay.py`).

## Using This Template

### Option A — GitHub "Use this template"

1. Click **Use this template → Create a new repository** on GitHub and clone your new repo.
2. Run the one-shot bootstrapper to rename `my-project` / `my_package`, toggle optional overlays, and reset `CHANGELOG.md`:
   ```bash
   uv run python scripts/bootstrap.py \
     --project-name my-service \
     --package-name my_service \
     --github-owner your-handle \
     --description "Short description of your service." \
     --cleanup-template-files
   ```
   Optional flags: `--no-docker`, `--no-repo-boundary`, `--no-golden-fixtures`, `--no-agent-hooks`.
3. Refresh the lockfile and verify all gates:
   ```bash
   uv lock
   uv sync
   uv run pytest
   ```

### Option B — Copier

```bash
uvx copier copy --trust gh:GeraldPinkney/agentic-python-template my-service
```

Copier prompts for project metadata and optional overlays, then invokes `scripts/bootstrap.py` automatically.

## Local Development

```bash
uv sync
uv run my-project --help
uv run python tests/test_fixture_integrity.py
uv run python tests/test_repo_boundary.py
uv run ruff check src tests scripts .agents/hooks
uv run ruff format --check src tests scripts .agents/hooks
uv run mypy src
uv run pytest
```

### Pre-commit (Optional Local Hooks)

```bash
uvx pre-commit install
uvx pre-commit run --all-files
```

### Docker Overlay

```bash
docker compose build
docker compose run --rm app --help
```

## Documentation

- [Architecture Overview](docs/architecture.md)
- [Architecture Decision Records (ADRs)](docs/adr/README.md)
- [Dated Code Reviews](docs/reviews/README.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
