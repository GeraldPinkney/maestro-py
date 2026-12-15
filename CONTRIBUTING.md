# Contributing

Thank you for contributing! Both human contributors and coding agents follow the
same quality gates and git conventions.

## Development Setup

1. Install [`uv`](https://docs.astral.sh/uv/).
2. Sync dependencies and verify the baseline:
   ```bash
   uv sync
   uv run python tests/test_fixture_integrity.py
   uv run python tests/test_repo_boundary.py
   uv run ruff check src tests scripts .agents/hooks
   uv run ruff format --check src tests scripts .agents/hooks
   uv run mypy src
   uv run pytest
   ```
3. (Optional) Enable local git hooks:
   ```bash
   uvx pre-commit install
   ```

## Workflow

1. Start from a GitHub Issue using `.github/ISSUE_TEMPLATE/task.md` or `bug.md`.
2. Cut a dedicated branch from clean `main`: `git checkout -b issue-<N>-<short-slug>`.
3. Follow TDD (Red → Green → Refactor) and check *"Where could this go wrong?"* before opening a PR.
4. Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`) with `Closes #<N>` in the commit/PR body.
5. Ensure all local gates and the CI `check` job pass before merging (`--rebase --delete-branch`).

See [AGENTS.md](AGENTS.md) for the complete set of project invariants and approval gates.
