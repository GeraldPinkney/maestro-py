# Dated Full Repository Review — 2026-12-25

- **Date:** 2026-12-25
- **Audited Commit:** `6d15ac0` (`main`, post-PR `#34`)
- **Scope:** Full static audit of `src/maestro/`, `tests/`, `.github/`, `.agents/`, `pyproject.toml`, `.pre-commit-config.yaml`, `README.md`, `CONTRIBUTING.md`, `docs/`, packaged data assets (`src/maestro/data/`), official Kinaxis Maestro REST contract reference (`docs/reference/RR_Web.txt`), and wheel build packaging (`uv build --wheel`).
- **Verdict:** `healthy baseline with actionable P0/P1 follow-ups` (all CI/quality gates green; concrete protocol, handle-lifecycle, security, tooling, and documentation defects logged below).

---

## Verified Baseline

- **Quality gates:** `test_fixture_integrity.py` (1 checksum verified), `test_repo_boundary.py` (31 tracked scripts classified), `ruff check`, `ruff format --check`, and `mypy src` (0 errors across 11 source files) all passed.
- **Test suite:** `187 passed, 12 skipped` (opt-in live integration), `0 ResourceWarning` leaks, `95.98%` combined statement/branch coverage (`fail_under = 80`).
- **Wheel packaging:** `uv build --wheel` produced `maestro_py-0.1.0-py3-none-any.whl` including `maestro/py.typed` and all 5 assets under `maestro/data/` (`Tables.tab`, `Fields.tab`, `KXSHelperREST.wwb`, `GP.GetWorkbook.Worksheets.spt`, `GP.GetWorkbook.Variables.spt`).
- **Type-checking gap observed:** Running `uv run mypy tests .agents/hooks` surfaced 6 type errors across `tests/test_smoke.py`, `tests/test_tables.py`, and `tests/test_client.py`.

---

## Findings

### Major (P0 — Correctness, Protocol & Security)

1. **Bulk export drops cross-namespace field qualification (`Namespace::Field`)** — `src/maestro/tables.py:346` vs `src/maestro/tables.py:325-334`
   - `DataTable.refresh()` sends bare `[col.name for col in self._columns]` while `upload()`/`delete()` use `_qualified_write_fields()`. Official Maestro Web Services Guide (`docs/reference/RR_Web.txt:13473-13475`, `13542-13543`) requires `Namespace::Field` (e.g., `OrderOpt::DateAdjustment`) on `/integration/V1/bulk/export`.
   - **Follow-up:** `#35`
2. **Bulk export breaks on backslash-escaped delimiters** — `src/maestro/tables.py:394`
   - `raw_line.rstrip("\r\n").split("\t")` fails when exported string/Note fields contain literal tabs escaped by Maestro as `\<tab>` (`docs/reference/RR_Web.txt:13370-13372`, `13412-13419`), and `rstrip("\r\n")` can strip legitimate trailing newlines from the final column.
   - **Follow-up:** `#35`
3. **`None` silently coerced to literal `"None"` in row/cell models** — `src/maestro/tables.py:66, 118-120`, `src/maestro/workbooks.py:87, 106, 151, 203-205`
   - `str(v)` converts `None` into `"None"`, risking literal `"None"` values uploaded into Maestro scenarios.
   - **Follow-up:** `#35`
4. **Server-side `ExportId` / `QueryID` handles leak on mid-pagination failure; `Worksheet.upload()` skips `WorksheetRow` validation** — `src/maestro/tables.py:398-419`, `src/maestro/workbooks.py:467-490, 519-520`, `src/maestro/data_model.py:792-795`
   - Mid-pagination errors do not issue best-effort `DELETE` handle cancellation; `DataTable` has no `cancel_export()` method (`docs/reference/RR_Web.txt:13427-13442`); `Worksheet.upload()` does not check column alignment when given `WorksheetRow` instances.
   - **Follow-up:** `#36`
5. **Security & OAuth2 hardening gaps** — `src/maestro/exceptions.py:39-57`, `src/maestro/client.py:78-87, 330-338`, `src/maestro/auth.py:120-158`
   - `redact_url()` does not mask embedded URL userinfo (`https://user:pass@host/...`) and `MaestroConfig` accepts userinfo in `base_url`.
   - `OAuth2ClientCredentialsAuth._fetch_token()` drops `status_code`/`response_excerpt` on `MaestroAuthError` and skips `redact_url(self._token_url)`.
   - Concurrent `401` retries across worker threads can unconditionally invalidate a freshly acquired OAuth2 token.
   - **Follow-up:** `#37`
6. **Multi-batch bulk upload/delete commits per chunk instead of staging onto a single handle** — `src/maestro/tables.py:488-529`
   - Maestro's Bulk API supports staging multiple chunks onto one `UploadId`/`RemovalId` (`POST /bulk/upload/{id}`) with a single `/complete` and `DELETE` rollback on error (`docs/reference/RR_Web.txt:14393-14417`, `14664-14682`).
   - **Follow-up:** `#38`

### Minor (P1 — Reliability, Workbooks, Docs, CI & CLI)

7. **Transport resilience & env config gaps** — `src/maestro/client.py:97-151, 271-358`
   - No opt-in retry/backoff or `Retry-After` handling for `429`/`503`/transient transport errors; no `User-Agent` header; missing `MAESTRO_TOKEN_URL`, `MAESTRO_DEFAULT_SCENARIO`, and `MAESTRO_DEFAULT_SCENARIO_SCOPE` env vars.
   - **Follow-up:** `#39`
8. **Workbook helper-script parsing, duplicate worksheet names, and date formatting** — `src/maestro/workbooks.py:36, 108-126, 620, 642, 666, 784-788`
   - Naive comma split in `_discover_worksheets()`, double-bracket wrapping in `_discover_variables()` if JSON array returned, duplicate `worksheet_names` silent collision, O(W²) future scan in `Workbook.refresh()`, and hardcoded `%d-%m-%y` / `19xx|20xx` regex in `Cell.formatted_value()`.
   - **Follow-up:** `#40`
9. **Stale docs & incomplete PyPI packaging metadata** — `CONTRIBUTING.md:14-15`, `docs/architecture.md:67, 76`, `pyproject.toml:1-14`, `README.md`
   - `CONTRIBUTING.md` (and two skill docs) reference a non-existent `scripts` path in `ruff` commands.
   - `docs/architecture.md` still references `Scope` instead of `workbookScope`, claims concurrent worksheet page `GET`s, and omits `DELETE /worksheet/{QueryId}`.
   - `pyproject.toml` lacks `authors`, `keywords`, `classifiers`, and `[project.urls]`; `__version__` is duplicated without a sync test.
   - **Follow-up:** `#41`
10. **CI wheel check, pre-commit Ruff drift, and test harness hardening** — `.github/workflows/ci.yml`, `.pre-commit-config.yaml:16`, `tests/conftest.py:82, 116-120`, `tests/fixtures/`
    - CI does not run `uv build` / wheel verification.
    - `.pre-commit-config.yaml` pins `ruff-pre-commit` `v0.9.6` vs `uv.lock` `ruff 0.17.8`.
    - `tests/conftest.py` isolates unused `APP_DATA_DIR`/`APP_LOG_PATH` instead of ambient `MAESTRO_*` vars, and silently coerces invalid `MAESTRO_TEST_SCENARIO_SCOPE` to `"Public"`.
    - `tests/fixtures/` contains only starter `sample_golden.json` rather than sanitized Maestro API contract fixtures; 6 mypy errors exist in `tests/`.
    - **Follow-up:** `#42`
11. **Starter CLI command & `DataModel` convenience gaps** — `src/maestro/cli.py:41-42`, `src/maestro/data_model.py:183-385`
    - Template `maestro-py hello` subcommand remains in CLI; `DataModel` lacks `namespaces`, `find_tables()`, optional package caching, and CLI `doctor` / `model sync`.
    - **Follow-up:** `#43`

### Roadmap Enhancements (P2)

12. Streaming `DataTable.iter_pages()`/`iter_rows()`, `Currency`/`UnitOfMeasure`, and single-call small export — `#44`
13. Async script execution (`/integration/V1/async/script`) with polling and cancellation — `#45`
14. Bulk Table Update Order (`/bulk/tableorder`) and Full Data Update (`/bulk/dataupdate`) — `#46`
15. Workflow execution, status polling, and cancellation (`/integration/V1/workflow`) — `#47`
16. Additive `AsyncMaestroClient` backed by `httpx.AsyncClient` (per ADR-0001) — `#48`

---

## Follow-up Issues Raised

- `#35` — `fix(tables): qualify cross-namespace fields on bulk export and parse escaped delimiters`
- `#36` — `fix(lifecycle): cancel server-side ExportId and QueryID handles on mid-pagination errors`
- `#37` — `fix(security): redact URL userinfo credentials, preserve OAuth2 error details, and guard concurrent 401 refresh`
- `#38` — `fix(tables): stage multi-batch bulk upload/delete onto a single handle with cancel-on-error`
- `#39` — `feat(client): add configurable retry/backoff for 429/503, Retry-After, User-Agent, and extended env config`
- `#40` — `fix(workbooks): harden helper-script parsing, duplicate worksheet validation, and configurable date formats`
- `#41` — `docs: fix stale architecture/contributing docs and prepare v0.1.0 packaging metadata`
- `#42` — `chore(ci): add wheel build verification, align pre-commit ruff version, and harden test isolation`
- `#43` — `refactor(cli): remove starter hello command and add doctor, model sync, and DataModel helpers`
- `#44` — `feat(tables): add streaming iter_pages()/iter_rows(), Currency/UnitOfMeasure, and single-call small export`
- `#45` — `feat(scripts): add AsyncScript support (/integration/V1/async/script) with polling and cancellation`
- `#46` — `feat(bulk): support Bulk Table Update Order (/bulk/tableorder) and Full Data Update (/bulk/dataupdate)`
- `#47` — `feat(workflows): add Workflow execution, status polling, and cancellation (/integration/V1/workflow)`
- `#48` — `feat(async): add AsyncMaestroClient backed by httpx.AsyncClient`
- `#49` — `docs(reviews): record 2026-12-25 full repository review in docs/reviews` *(this review)*
