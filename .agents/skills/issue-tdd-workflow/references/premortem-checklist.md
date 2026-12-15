# Pre-Mortem Checklist ("Where Could This Go Wrong?")

Consult this checklist during **Step 1 (Planning)** and again during **Step 4 (Final Diff Verification)**. Report only concrete, code-backed failure modes relevant to the files being changed — skip items that do not apply.

## 1. Callers, Precedence & Imports
- Have you inspected concrete callers (including CLI entry points in `[project.scripts]`) for signature, return-value, or default-argument assumptions?
- Could a new import introduce a circular dependency or import-time side effect (tested by `tests/test_smoke.py`)?
- If configuration comes from multiple sources (CLI flags, env vars, files, defaults), is precedence unambiguous and covered by tests?

## 2. OS, Encoding & Line-Ending Hazards
- Does the change work on both `ubuntu-latest` and `windows-latest` CI (path separators, `tzdata` for `ZoneInfo`, explicit `encoding="utf-8"`, LF line endings)?
- Are subprocess or shell invocations free of OS-specific assumptions (`sys.executable` instead of `python3`, cross-platform stdin piping)?

## 3. Concurrency, Locking & Resource Hygiene
- Could concurrent processes race on shared files, caches, or databases?
- Is every file handle, socket, subprocess pipe, and connection closed deterministically so `tests/conftest.py` records zero `ResourceWarning` leaks?

## 4. Correctness, Time & Safety
- Are clocks injected (`now=`/`today=`) and stored timestamps in UTC? What happens at midnight, leap-day, or DST boundaries?
- Could any `except` block or default fallback silently fabricate a value instead of failing loudly?
- Are secrets, tokens, or PII excluded from logs, error messages, and fixtures?

## 5. Rollback, Fixtures & Hygiene
- Are files in `tests/fixture_checksums.sha256` untouched (`tests/test_fixture_integrity.py`)?
- Is every new tracked `.py`/`.sh` file classified in `tests/repo_boundary_allowlist.json`?
- If the commit is reverted, does it leave behind any irreversible schema or state mutation?
