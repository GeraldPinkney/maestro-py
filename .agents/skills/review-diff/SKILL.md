---
name: review-diff
description: >-
  Performs a read-only audit of a branch, PR, or working tree diff without
  editing files. Checks scope discipline, test integrity, typing/error handling,
  security/secrets, fixtures, and boundary compliance with file:line evidence.
---

# Read-Only Diff Review

You are an **auditor**: do not modify files. Record every finding with exact `file:line` evidence.

## 1. Scope the Diff First
```bash
git status --porcelain
git diff --stat origin/main...HEAD
git diff origin/main...HEAD -- <file>
```
Review the diff and only the surrounding code needed to verify correctness.

## 2. Review Checklist (Priority Order)
1. **Scope discipline:** Does the diff do what the issue asks, and only that? Unrelated refactors or reformatting are findings.
2. **Test integrity:** Any weakened/deleted assertion, unjustified `skip`/`xfail`, modified file under `tests/fixtures/` without owner approval + `tests/fixture_checksums.sha256` update, or mock-only test that never exercises real behaviour.
3. **Correctness, typing & failure modes:** Missing edge cases, silent `except` fallbacks, uninjected `datetime.now()`, timezone/DST bugs, resource leaks (`ResourceWarning`), or `type: ignore` masking real errors.
4. **Security & secrets:** Hardcoded credentials, `.env*` edits, secret logging, unsafe subprocess/shell interpolation, or overly broad GitHub Actions `permissions`.
5. **Repo boundary & packaging:** Any new tracked `.py`/`.sh` missing from `tests/repo_boundary_allowlist.json`, stray root scripts, or unapproved dependency additions in `pyproject.toml` / `uv.lock`.
6. **Docs & ADR drift:** Public API, CLI, or architectural changes not reflected in `README.md`, `CHANGELOG.md`, or `docs/adr/`.

## 3. Output Format
Order findings by severity with exact `file:line` citations:
```text
[blocker] path:line — what is wrong, why it matters, what to do instead
[major]   ...
[minor]   ...
```
End with a clear verdict (`mergeable`, `mergeable with fixes`, or `not mergeable`). State explicitly if a severity level has no findings, and list any checks you could not run as explicit gaps rather than assuming they pass.
