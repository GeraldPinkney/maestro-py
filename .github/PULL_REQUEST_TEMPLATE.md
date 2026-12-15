## Linked Issue
Closes #

## Summary of Changes
<!-- Map changes directly to the issue's Acceptance Criteria -->
- 

## Pre-Mortem Check ("Where Could This Go Wrong?")
<!-- Concrete failure modes re-checked against the final diff and their mitigations -->
- 

## Safety & Invariants
- [ ] Golden fixtures untouched (`tests/test_fixture_integrity.py` passes) — or explicit owner approval + diff attached
- [ ] Every new/removed tracked `.py`/`.sh` classified in `tests/repo_boundary_allowlist.json`
- [ ] No secrets, `.env*` files, or local runtime state committed
- [ ] No new dependencies added without prior approval

## Verification
- [ ] `uv run python tests/test_fixture_integrity.py`
- [ ] `uv run python tests/test_repo_boundary.py`
- [ ] `uv run ruff check src tests scripts .agents/hooks`
- [ ] `uv run ruff format --check src tests scripts .agents/hooks`
- [ ] `uv run mypy src`
- [ ] `uv run pytest` (0 failed, 0 `ResourceWarning` leaks)

## Follow-up Issues
<!-- Link any out-of-scope or follow-up issues logged, or write "None" -->
- None
