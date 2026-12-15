---
name: Agent Task
about: Scoped task structured for clean agentic delegation and TDD
title: ""
labels: ""
assignees: ""
---

## Context
<!-- Brief background and why this task matters -->

## In Scope
- [ ] <!-- Specific deliverable 1 -->
- [ ] <!-- Specific deliverable 2 -->

## Out of Scope
- <!-- Explicitly call out adjacent work or refactors NOT to do here -->

## Safety & Invariants Check
- [ ] No secrets or `.env*` files committed
- [ ] Golden fixtures remain byte-identical (`tests/test_fixture_integrity.py`)
- [ ] Every new tracked `.py`/`.sh` file is classified in `tests/repo_boundary_allowlist.json`

## Acceptance Criteria
- [ ] <!-- Concrete, verifiable condition 1 -->
- [ ] <!-- Concrete, verifiable condition 2 -->
- [ ] TDD tests added/updated (`uv run pytest` passes with zero `ResourceWarning` leaks; mark N/A for docs/config-only tasks)
- [ ] Fixture integrity and repo boundary checks pass
- [ ] `ruff check`, `ruff format --check`, and `mypy src` pass cleanly

## Test / Verification Notes
<!-- Edge cases, injected clocks, timezone/OS hazards, or fixtures to exercise -->
