---
name: Bug Report
about: Report a reproducible defect for TDD bug fixing
title: "fix(<scope>): "
labels: "bug"
assignees: ""
---

## Summary
<!-- Concise description of the defect and affected module/command -->

## Reproduction
<!-- Exact command, input, timestamp/timezone, or failing test case -->
```bash
```

## Expected vs. Actual Behaviour
- **Expected:**
- **Actual:**

## Acceptance Criteria
- [ ] Failing regression test written first (Red) and passing after fix (Green)
- [ ] `uv run python tests/test_fixture_integrity.py` and `uv run python tests/test_repo_boundary.py` pass
- [ ] `uv run ruff check`, `uv run ruff format --check`, `uv run mypy src`, and `uv run pytest` pass with zero `ResourceWarning` leaks
