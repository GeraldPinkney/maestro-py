---
trigger: glob
globs: "**/tests/**, **/tests/fixtures/**"
description: "TDD, test isolation, ResourceWarning hygiene, repo boundary, and golden fixture integrity rules."
---

# Testing & Golden Fixture Invariants

## Test Discipline
- **TDD (Red → Green → Refactor):** Write failing test(s) first and verify they fail for the expected assertion reason before implementing the fix.
- **Never weaken tests:** Never skip, `xfail`, delete, or loosen existing assertions to get green. A failing test is a finding to investigate or report.
- **Isolation:** Offline tests must never read or mutate ambient user state or external networks. Use `tmp_path`, `monkeypatch`, and fixtures in `tests/conftest.py`.
- **Resource hygiene:** `tests/conftest.py` fails the pytest session on any `ResourceWarning` leak. Always close files, sockets, subprocess pipes, and database connections cleanly.
- **Boundary manifest:** Every tracked `.py`/`.sh` file must be classified in `tests/repo_boundary_allowlist.json` in the same commit (`tests/test_repo_boundary.py`).

## Golden Fixtures (`tests/fixtures/`)
- Files listed in `tests/fixture_checksums.sha256` are **contracts, not output artefacts** (verified by `tests/test_fixture_integrity.py` and `.agents/hooks/guard_pretool.py`).
- Never edit or regenerate a golden fixture to make a red test green. Stop, report the diff, and obtain explicit owner approval first.
- When a fixture change is intentionally approved, update `tests/fixture_checksums.sha256` in the same commit and paste the fixture diff into the PR description.
