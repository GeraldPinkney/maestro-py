---
name: issue-tdd-workflow
description: >-
  Plans and implements a GitHub Issue using the Plan + Pre-mortem -> Branch ->
  TDD (Red/Green/Refactor) -> Verify -> Local Commit handoff workflow. Use when
  picking up a feature, bug fix, or refactor tracked in a GitHub Issue.
---

# Issue Planning & TDD Delivery Workflow

Follow this end-to-end procedure when implementing an issue in this repository.
Always obey `AGENTS.md` and the glob-scoped rules in `.agents/rules/`.

## 1. Context & Planning (Before Editing Code)
1. Read the full issue (`gh issue view <N>`), `AGENTS.md`, and only the relevant source/test files named by the issue.
2. Check approval gates before editing:
   - Fixture change under `tests/fixtures/`? **STOP — see `.agents/rules/tests-and-fixtures.md`.**
   - New dependency, new tracked `.py`/`.sh` file, public API/schema change, or file deletion? **Ask first.**
3. Present a concise plan covering:
   - Target files and minimal behaviour change.
   - Concrete TDD test cases and edge cases.
   - **"Where could this go wrong?" pre-mortem** (consult `references/premortem-checklist.md` and bake concrete mitigations into the plan).
   - Any ambiguities or approval gates to confirm.
4. Wait for user agreement before creating a branch or editing code — unless the user explicitly granted **session autonomous mode** for the current session and no non-bypassable approval gate applies (still perform the Pre-mortem and record it in the PR body).

## 2. Branch Setup
Cut a dedicated branch from clean `main`:
```bash
git checkout -b issue-<N>-<short-slug>
```

## 3. TDD Execution (Red -> Green -> Refactor)
*(For docs-, config-, or CI-only tasks with no runtime behaviour changes, mark TDD N/A and proceed directly to edits and Step 4.)*

1. **Red:** Write failing `pytest` test(s) in `tests/` covering the acceptance criteria and edge cases (`tmp_path` / `monkeypatch` — never ambient state or live network). Run the narrowest targeted suite and confirm it fails for the expected reason:
   ```bash
   uv run pytest tests/test_<target>.py
   ```
2. **Green:** Implement the minimal change under `src/` to make the tests pass while obeying `.agents/rules/python-style.md` and `.agents/rules/tests-and-fixtures.md`. Never weaken, skip, `xfail`, or delete existing assertions.
3. **Refactor:** Clean up only the code you touched while keeping tests green. Do not reformat unrelated files.

## 4. Verification
Stage any newly added `.py`/`.sh` files (with matching `tests/repo_boundary_allowlist.json` entries) and run all quality gates:
```bash
uv run python tests/test_fixture_integrity.py
uv run python tests/test_repo_boundary.py
uv run ruff check src tests .agents/hooks
uv run ruff format --check src tests .agents/hooks
uv run mypy src
uv run pytest
```
Also verify:
- Re-check **"Where could this go wrong?"** (`references/premortem-checklist.md`) against the final diff.
- `git status --short` shows only files scoped to `#<N>` (no stray logs, `.env*`, or scratch files).

## 5. Local Commit & Handoff
1. Commit locally on `issue-<N>-<short-slug>` using Conventional Commits with `Closes #<N>` in the commit body:
   ```bash
   git commit -m "<type>(<scope>): <concise summary>" -m "Closes #<N>"
   ```
2. Provide a concise handoff mapping changes to each Acceptance Criterion, pasting verbatim verification outputs, and listing any out-of-scope follow-up issues.
3. **Stop before pushing, opening a PR, merging, or closing the issue** until approved — unless **session autonomous mode** is explicitly enabled for this session (in which case proceed directly to `github-tracking` Step 4 and still stop if CI fails or any non-bypassable safety gate triggers).
