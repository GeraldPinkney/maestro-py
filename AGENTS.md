# AGENTS.md — maestro-py

Read this before editing anything here. It is the always-on brief for any coding
agent (Antigravity/agy, Codex, Claude Code, Cursor) working in this repository.

## Commands

```bash
uv sync
uv run python tests/test_fixture_integrity.py
uv run python tests/test_repo_boundary.py
uv run ruff check src tests .agents/hooks
uv run ruff format --check src tests .agents/hooks
uv run mypy src
uv run pytest
```

## Hard Boundaries (Always On)

1. **No secrets in code, logs, or commits.** Never edit `.env*` secret files (only `.env.example`), never print credential values, and never add literal tokens/passwords.
2. **Golden fixtures are byte-identical contracts.** Never modify files under `tests/fixtures/` without explicit owner approval. Integrity is pinned in `tests/fixture_checksums.sha256` and verified by `tests/test_fixture_integrity.py`.
3. **Every tracked `.py`/`.sh` file must be classified** in `tests/repo_boundary_allowlist.json` (role, owner, reason) in the same commit; no stray `.py`/`.sh` at the repository root.
4. **Never weaken tests.** Never skip, `xfail`, delete, or loosen existing assertions to get green. `0 failed` and `0 ResourceWarning` leaks (enforced by `tests/conftest.py`) are mandatory.
5. **Approval gates (always ask first):** New dependencies, breaking public API/schema/architecture changes, fixture checksum updates, file/data deletions, force-pushes, `git reset --hard`, and (unless session autonomous mode is explicitly granted) pushing branches, opening/merging PRs, or closing issues.

## Workflow

- **One issue per branch:** Scope every change to a single GitHub Issue on `issue-<N>-<slug>`. Log out-of-scope bugs or refactors as follow-up issues.
- **Plan + Pre-mortem first:** Before editing code on non-trivial tasks, present a concise plan (target files, TDD test cases, and a *"Where could this go wrong?"* pre-mortem) and wait for confirmation (skipped only when the user has explicitly granted **session autonomous mode** for the current conversation, in which case still run the pre-mortem internally and record it in the PR body).
- **TDD (Red → Green → Refactor):** Write failing `pytest` test(s) first, implement the minimal change to pass, then refactor while staying green. *(Mark TDD N/A for docs-, config-, or CI-only tasks.)*
- **Local commits & session autonomous mode:** Commit verified changes locally on the issue branch using Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`) with `Closes #<N>` in the body. Stop before pushing or opening a PR until approved — unless the user explicitly enabled **session autonomous mode** for the current session (reverts to normal gates on every new session; still stops for new dependencies, breaking API/schema changes, fixture edits, deletions, force-pushes, `git reset --hard`, or CI failures).

## Project Rules, Skills & Hooks

- `.agents/rules/python-style.md` (`glob: **/src/**/*.py`) — typing, error handling, time/units, and structured logging conventions.
- `.agents/rules/tests-and-fixtures.md` (`glob: **/tests/**`) — TDD, isolation, `ResourceWarning` hygiene, and golden fixture policy.
- `.agents/rules/ci-and-packaging.md` (`glob: **/.github/**, **/pyproject.toml, **/Dockerfile`) — packaging, Actions security, and container hygiene.
- `.agents/hooks.json` + `.agents/hooks/guard_pretool.py` — deterministic `PreToolUse` safety guards (blocks `.env*` & fixture edits and force-pushes to `main`; forces confirmation on `git push` / `gh pr create|merge` / `gh issue close`).
- `.agents/skills/issue-tdd-workflow/SKILL.md` — end-to-end delivery loop + pre-mortem checklist.
- `.agents/skills/github-tracking/SKILL.md` — OS-neutral `gh` CLI issue/PR/CI/rebase-merge workflow.
- `.agents/skills/review-diff/SKILL.md` — read-only diff auditor (`file:line` evidence).
- `.agents/skills/evolve-conventions/SKILL.md` — capture repeated mistakes into tests, hooks, rules, ADRs, or `AGENTS.md`.
- `docs/architecture.md` & `docs/adr/` — system boundaries and Architecture Decision Records.

## Definition of Done

1. `tests/test_fixture_integrity.py` and `tests/test_repo_boundary.py` pass.
2. `ruff check`, `ruff format --check`, and `mypy src` pass with zero errors.
3. `uv run pytest` passes with `0 failed` and `0 ResourceWarning` leaks.
4. Diff is scoped to the active issue, re-checked against *"Where could this go wrong?"*, committed locally with `Closes #<N>`, and handed off with verbatim command outputs.
