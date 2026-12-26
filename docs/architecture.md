# Architecture Overview — `maestro-py`

`maestro-py` (importable package `maestro`) is a modern, strictly typed Python client library for interacting with **Kinaxis Maestro** (formerly RapidResponse) via its REST Web Services API. It rebuilds the legacy `RapidResponse` / `Maestro` library with clean separation of concerns, deterministic offline testability, safe default write semantics, and minimal runtime dependencies.

## Package Layout

```text
src/maestro/
├── __init__.py        # Curated public facade (__all__); zero import side effects
├── exceptions.py      # Typed MaestroError hierarchy with redacted, structured context
├── models.py          # Frozen stdlib dataclasses & Literal types (Scope, Refs, Results)
├── auth.py            # BasicAuth & OAuth2ClientCredentialsAuth (clock-injected caching)
├── client.py          # MaestroConfig & sync-first MaestroClient (single httpx.Client)
├── data_model.py      # O(N)-indexed DataModel, TableSchema, ColumnSchema & ref resolver
├── scripts.py         # Script execution resource (/integration/V1/script/...)
├── tables.py          # DataTable & DataRow (bulk export, upload, delete)
├── workbooks.py       # Workbook, Worksheet, WorksheetRow & Cell
├── logging_utils.py   # Structured UTC JSONL logging helpers
├── cli.py             # Thin console entrypoint (`maestro-py`)
├── py.typed           # PEP 561 type marker
└── data/              # Packaged metadata assets (Tables.tab, Fields.tab, helper templates)
```

Supporting directories:
- `tests/` — TDD pytest suites (`httpx.MockTransport`, `conftest.py` isolation & `ResourceWarning` gate), SHA-256 golden fixture verification (`tests/test_fixture_integrity.py`), and tracked script ownership (`tests/test_repo_boundary.py`).
- `docs/adr/` — Architecture Decision Records (`0001+`).
- `docs/reviews/` — Dated, immutable code reviews linked to follow-up issues.
- `.agents/` — Agentic rules (`rules/`), skills (`skills/`), and deterministic `PreToolUse` safety hooks (`hooks.json`, `hooks/guard_pretool.py`).

## Layered Dependency Graph

Dependencies flow strictly downward (acyclic) so lower layers remain pure and independently testable:

```text
  cli.py  ──▶  __init__.py (public facade)
                     │
       ┌─────────────┼─────────────┬─────────────┐
       ▼             ▼             ▼             ▼
   tables.py    workbooks.py   scripts.py   data_model.py
       │             │             │             │
       └─────────────┴──────┬──────┴─────────────┘
                            ▼
                        client.py  ──▶  auth.py
                            │              │
                            └──────┬───────┘
                                   ▼
                      models.py  &  exceptions.py
                                   │
                                   ▼
                           logging_utils.py
```

- **Pure domain layer (`exceptions.py`, `models.py`):** Zero HTTP or filesystem dependencies; stdlib dataclasses and `Literal` types only.
- **Transport & auth layer (`auth.py`, `client.py`):** Sole owner of the `httpx.Client` lifecycle, connection pooling, timeouts, URL construction, auth headers, and HTTP-to-domain error mapping.
- **Metadata & resource layer (`data_model.py`, `scripts.py`, `tables.py`, `workbooks.py`):** Composes `MaestroClient` rather than creating per-resource HTTP clients or mutating global headers.

## Kinaxis Maestro REST Endpoint Boundaries

| Capability | HTTP Endpoint | Request / Response Notes |
| :--- | :--- | :--- |
| OAuth2 Token | `POST /oauth2/token` | `Basic` client credentials, `application/x-www-form-urlencoded`, `grant_type=client_credentials` -> `access_token` |
| Bulk Export Init | `POST /integration/V1/bulk/export` | JSON `Scenario`, `Table`, cross-namespace-qualified `Fields`, `Filter` -> `ExportId`, `TotalRows` |
| Bulk Export Page & Cancel | `GET` / `DELETE /integration/V1/bulk/export/{export_id}` | Query params `startRow`, `pageSize`, `delimiter=%09`, `finishExport`; returns backslash-escaped tab-delimited `Rows`; `DELETE` cancels open exports on error |
| Bulk Upload | `POST /integration/V1/bulk/upload` (+ `/{id}`, `/{id}/complete`, `DELETE /{id}`) | Single-handle sequential chunk staging (`Rows: [{"Values": [...]}]`) with cross-namespace field qualification (`Namespace::Field`), atomic `/complete`, and `DELETE` rollback on staging failure |
| Bulk Remove | `POST /integration/V1/bulk/remove` (+ `/{id}`, `/{id}/complete`, `DELETE /{id}`) | Same single-handle staging and rollback contract as bulk upload -> `RemovalId` + `Results` counts |
| Workbook Export Init | `POST /integration/V1/data/workbook` | JSON `Scenario`, `WorkbookParameters` -> per-worksheet `QueryHandle.QueryID`, `TotalRowCount`, `Columns` |
| Worksheet Page & Cancel | `GET /integration/V1/data/worksheet` & `DELETE /integration/V1/data/worksheet/{query_id}` | Query params `queryId`, `workbookName`, `workbookScope`, `worksheetName`, `startRow`, `pageSize`, optional `outputFormat` (`Raw`\|`Worksheet`); strictly sequential per-handle paging with `DELETE` cancellation |
| Worksheet Import | `POST /integration/V1/data/workbook/import` | Chunked `Rows` import (`PreserveDataOrigin`, optional `Columns`) -> `Success`, per-worksheet counts & `Errors` |
| Script Execution | `POST /integration/V1/script/{scope}/{name}` | URL-encoded script name, JSON parameters body -> `Console`, `Value`, optional `ScriptError` |

> **Wire-format note:** Maestro handle identifiers (`ExportId`, `UploadId`, `RemovalId`, `QueryID`) carry a leading prefix character (`#`) that is normalized cleanly in one dedicated helper (`normalize_handle_id()`) before constructing follow-up URLs.

## Concurrency, Pagination & Resource Hygiene

1. **Single client lifecycle:** `MaestroClient` is a context manager (`with MaestroClient(...) as client:`) owning one thread-safe `httpx.Client` with optional retry/backoff (`429`/`503` + `Retry-After`) and token-aware concurrent `401` refresh. Resources (`DataTable`, `Workbook`, `Worksheet`, `Script`) borrow the client and never instantiate hidden `requests.Session` or `httpx.AsyncClient` instances.
2. **Safe pagination & bounded concurrency:**
   - **Bulk table export (`DataTable.refresh()`):** Fans out non-final pages over `concurrent.futures.ThreadPoolExecutor(max_workers=config.max_connections)` with `finishExport=false`, then fetches the final page last with `finishExport=true` so the handle stays open for all in-flight workers and closes cleanly (canceling via `DELETE` on mid-pagination failure).
   - **Worksheet export (`Worksheet.refresh()` / `Workbook.refresh()`):** Pages each single `queryId` cursor **strictly sequentially** (required by Maestro's worksheet cursor contract), while `Workbook.refresh()` and `DataModel.from_workbook()` parallelize across distinct worksheet handles. Open queries are canceled via `DELETE /integration/V1/data/worksheet/{query_id}` on error.
3. **Exact pagination boundaries:** Page offset math handles `0`, `< page_size`, exact multiples of `page_size`, and trailing partial pages without dropping or duplicating rows, skipping `GET` when `TotalRows == 0` / `TotalRowCount == 0`.
4. **Future async path:** Once the sync surface stabilizes, an idiomatic `AsyncMaestroClient` can share the exact same `models.py`, `exceptions.py`, `data_model.py`, and request/response builders.

## Write Semantics & Security Invariants

1. **Explicit writes by default:** Mutating rows or cells in Python (`DataTable`, `DataRow`, `Worksheet`, `WorksheetRow`, `Cell`) stays local until the caller explicitly invokes `.upload()` or `.delete()`. No implicit HTTP side effects occur on `__setitem__` or `__delitem__`.
2. **Zero secret leakage:** Credentials (`password`, `client_secret`, access tokens, `Authorization` headers) are never emitted in `__repr__`, exception messages, or structured logs.
3. **No global logging hijack:** Library code never calls `logging.basicConfig()` or writes stray `logging.log` files; it uses `maestro.logging_utils` / namespaced `maestro.*` loggers with `NullHandler`.
4. **Deterministic core:** All time-dependent logic (OAuth2 token expiry, `Cell` `"Today"` date formatting) accepts injected clocks (`clock=` / `today=`).
5. **Clean imports & strict typing:** Importing `maestro` performs zero network calls, zero file I/O, and zero stderr output. All `src/maestro/` modules pass `mypy --strict` and `ruff`.

## Verification Strategy

- **Offline-first unit & contract tests:** Every HTTP interaction is tested deterministically using `httpx.MockTransport` with zero live network access.
- **Executable governance:** `tests/conftest.py` fails on any `ResourceWarning`; `tests/test_fixture_integrity.py` pins golden fixture SHA-256 digests; `tests/test_repo_boundary.py` verifies every tracked `.py`/`.sh` file is classified in `tests/repo_boundary_allowlist.json`.
- **Opt-in live integration tests:** Marked `@pytest.mark.integration`, configured strictly via environment variables (documented in `.env.example`), and skipped automatically during offline runs.
