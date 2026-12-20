# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Initial project setup from `agentic-python-template`.
- Architecture overview (`docs/architecture.md`), ADR-0001 (`docs/adr/0001-library-architecture-and-api-design.md`), and incremental legacy migration guide (`docs/migration-from-legacy.md`).
- Typed `MaestroError` exception hierarchy (`src/maestro/exceptions.py`) and immutable core domain models (`src/maestro/models.py`).
- Sync-first `MaestroClient` and `MaestroConfig` (`src/maestro/client.py`) backed by `httpx`, with `BasicAuth` and thread-safe cached `OAuth2ClientCredentialsAuth` (`src/maestro/auth.py`).
- Opt-in live local Maestro integration test harness (`.env.example`, `live_maestro_client` fixture, `tests/test_integration_client.py`).
- Packaged Maestro metadata assets (`src/maestro/data/`) and O(N)-indexed `DataModel` parser with `from_package()`, `from_directory()`, `from_workbook()`, nested reference resolution, and cycle-safe key explosion (`src/maestro/data_model.py`).
- Kinaxis Maestro `Script` execution resource and `run_script()` helper with full path URL encoding and fail-loud `MaestroScriptError` handling (`src/maestro/scripts.py`).
- Column-ID workbook mapping, `TableSchema.has_keys`, bounded concurrent pagination in `DataModel.from_workbook()`, and `DataModel.to_directory()` local TSV snapshot export (`src/maestro/data_model.py`).
- `DataTable`, `DataRow`, and `calc_optimal_page_size()` for Maestro bulk export (with bounded concurrent pagination, `TotalRows == 0` guard, and `finishExport=true` cleanup) and explicit batched bulk upload/delete (`src/maestro/tables.py`).
- `Workbook`, `Worksheet`, `WorksheetColumn`, `WorksheetRow`, and `Cell` aligned with Chapters 18–19 of the Maestro Web Services Guide (`workbookScope`, `outputFormat`, `FilterExpression`, `PreserveDataOrigin`, `DELETE /worksheet/{id}` cancellation, sequential per-`queryId` paging, and parallel multi-worksheet refresh) (`src/maestro/workbooks.py`).
- Extracted searchable Maestro Web Services Guide reference text at `docs/reference/RR_Web.txt` (with `docs/reference/*.pdf` git-ignored).
- Scenario-scoped live read-write-delete integration tests (`live_write_scenario` fixture hard-blocking `Enterprise Data`), live `Worksheet.cancel_query()` verification, and `>= 90%` per-module branch coverage across all `src/maestro/` modules.
- Curated top-level public API facade via `__all__` in `src/maestro/__init__.py` (zero import side effects), offline `maestro-py model tables` / `maestro-py model describe` CLI diagnostics (`src/maestro/cli.py`, `tests/test_cli.py`), and complete `README.md` quickstart and migration documentation.
- Hardened CI and opt-in integration harness verification: placeholder-only `.env.example` contract test, offline integration skip/dotenv tests, branch-coverage reporting in GitHub Actions step summaries, and 100% branch coverage on `src/maestro/exceptions.py`.

### Fixed
- Use official `workbookScope` query parameter in `DataModel.from_workbook()` (Web Services Guide p.234).
- Surface row-level Maestro `Results.Errors` entries in `MaestroDataError` on failed `DataTable.upload()` / `DataTable.delete()` calls.
- Redact sensitive query parameters in `MaestroClient` structured logs and `MaestroAuthError` messages via `redact_url()`.
- Surface concise Maestro JSON `Message`/`Errors` diagnostics in `MaestroHTTPError` and `MaestroAuthError` (`status_code` and truncated `response_excerpt`).
