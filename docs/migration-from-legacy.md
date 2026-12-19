# Migration Guide: Legacy `RapidResponse` → `maestro-py`

This document tracks every intentional API and behavioural change between the
legacy `GeraldPinkney/Maestro` (`RapidResponse`) library and `maestro-py`
(`import maestro`). It is updated incrementally in each feature PR so
documentation stays synchronized with implementation.

---

## Core Models & Exceptions (`#7`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Exception hierarchy | `Utils.Error`, `RequestsError`, `ScriptError`, `SetupError`, `TableError`, `DirectoryError`, `DataError` | `MaestroError` base + `MaestroConfigError`, `MaestroAuthError`, `MaestroHTTPError`, `MaestroScriptError`, `MaestroDataError`, `MaestroModelError` | Consistent naming, strict typing, and clear distinction between auth vs general HTTP failures. |
| Exception `str()` & logging | Subclasses skipped `super().__init__()`, discarded `self.msg + ...`, and logged raw responses/payloads inside `__init__` | Every exception calls `super().__init__(message)`, surfaces concise Maestro JSON `Message`/`Errors` snippets, redacts URL query secrets across both exceptions and client logs (`redact_url()`), preserves `status_code`/`response_excerpt` on `MaestroAuthError`, and never logs from `__init__` | Prevents empty `str(exc)` tracebacks, side-effect logging, and credential leaks while keeping API errors actionable. |
| Scoped refs (`Scenario`, `Filter`, `Workbook`) | Raw dicts (`{"Name": "...", "Scope": "..."}`) | Frozen dataclasses `ScenarioRef`, `FilterRef`, `WorkbookRef` with `.to_api_dict()` / `.from_api_dict()` | Validates non-empty names and valid `Public`\|`Private` scopes up front. |
| Table references | Raw `"Mfg::Part"` strings split ad hoc | Frozen `TableRef(namespace, name)` with `TableRef.parse("Mfg::Part")` and `.qualified_name` | Fails loudly with `MaestroDataError` on malformed strings (`"Part"`, `"Mfg::"`, `"A::B::C"`). |
| Maestro handle IDs (`ExportId`, `UploadId`, `RemovalId`, `QueryID`) | Unconditional `[1:]` slicing to strip leading `#` | `normalize_handle_id()` using `removeprefix("#")` with empty-value validation | Safe whether or not Maestro prefixes `#`; never silently produces `""` or corrupts unprefixed IDs. |

---

## Transport Client & Authentication (`#8`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Entry point & config | `Environment(dict_config)` with raw dict keys (`url`, `auth_type`, `clientID`, `client_secret`) | `MaestroConfig(base_url=..., auth=BasicAuth(...) \| OAuth2ClientCredentialsAuth(...))` + `MaestroConfig.from_env()` and context-managed `MaestroClient` | Strict typing, explicit validation (`MaestroConfigError`), trailing-slash normalization, and 12-factor env-var support. |
| HTTP stack & lifecycle | Mixed `requests.Session` + per-resource `httpx.AsyncClient`; `close()` called unawaited `aclose()`; `asyncio.run()` inside sync methods | Single thread-safe `httpx.Client` owned by `MaestroClient` (`with MaestroClient(...) as client:`) | Eliminates socket/`ResourceWarning` leaks and event-loop crashes in Jupyter / async hosts. |
| OAuth2 token handling | `refresh_auth()` fetched OAuth2 token twice (sync + `asyncio.run`) and mutated shared `global_headers` | `OAuth2ClientCredentialsAuth` caches tokens with a `threading.Lock`, clock-injected expiry check, and single automatic retry on `401` | Avoids duplicate token calls, thread races, and stale-token failures. |
| Global logging | `BaseEnvironment.__init__()` ran `logging.basicConfig(filename="logging.log", filemode="w")` | Namespaced `maestro.*` logger with `NullHandler` + structured UTC JSONL events (`maestro.logging_utils`) | Libraries must not hijack application logging or write stray files to CWD. |
| Secret redaction | `RequestsError` paths interpolated `environment.global_headers` (containing `Authorization`) into error strings | Passwords, client secrets, bearer tokens, and `Authorization` headers are excluded from `__repr__`, exceptions, and logs | Hard security boundary against accidental credential exposure. |

---

## DataModel & Metadata Assets (`#9`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Construction & loaders | Single `DataModel(dir, url, headers, workbook)` constructor; `Environment._configure_data_model()` ignored `data_model_directory`; hardcoded `'KXSHelperREST'` | Explicit classmethods `DataModel.from_package()`, `DataModel.from_directory(path)`, `DataModel.from_workbook(client, workbook=...)` | Clear intent, cross-platform `pathlib.Path` (no Windows `\\` joins), respects custom helper workbook names. |
| Startup indexing | O(N²) nested scan over `Fields.tab` + linear `Table` list scans; mutable `Table.add_fields()` | O(N) single-pass grouping into immutable `TableSchema` / `ColumnSchema` with O(1) dict lookup by `TableRef` and field name | Fast startup, no cross-namespace table-name collisions, immutable schema safety. |
| Key & boolean flags | String `'Y'`/`'N'` on `Column.key` and `Table.keyed` | Typed `bool` (`ColumnSchema.is_key`, `TableSchema.is_keyed`) | Eliminates stringly-typed flag checks under `mypy --strict`. |
| Nested field validation | `_validate_fully_qualified_field_name` could overwrite `isValid = False` back to `True` on a later segment | Strict step-by-step traversal in `get_field()` / `validate_field()` failing loudly on any invalid or non-reference intermediate segment | Eliminates false-positive field validation. |
| Reference key explosion | Recursive `DataTable.explode_reference_field()` with no cycle guard | `DataModel.explode_reference_field(table, column)` with `visited` set raising `MaestroModelError` on cycles | Prevents `RecursionError` on self-referential tables (e.g. `Part.ReferencePart`). |
| Live workbook column mapping & caching (`#20`) | Hardcoded positional row indices (`values[0..8]`), sequential page fetches, no export/cache helper | Maps columns by `Column.Id` (positional fallback), reconciles `is_keyed`/`has_keys` against `KeyIsOptional`, fetches pages concurrently via `ThreadPoolExecutor`, and supports `DataModel.to_directory(path)` local TSV caching | Resilient to helper-workbook column reordering, faster live loads, and consistent key semantics (`Mfg::OnHand`). |

---

## Script Execution (`#10`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Script error handling | `Script.execute()` caught and silently swallowed `ScriptError`, requiring callers to inspect `script.status` | `Script.execute()` and `run_script()` raise `MaestroScriptError` by default (`raise_on_error=True`), with opt-in `raise_on_error=False` for raw `ScriptResult(status="Error")` inspection | Fail-loud by default so failed Maestro scripts cannot silently pass downstream steps. |
| URL encoding | Manual `.replace('&', '%26').replace(' ', '%20')` missed `/`, `#`, `%`, and Unicode | Standard `urllib.parse.quote(name, safe="")` | Safely handles all valid Maestro script names in URL paths. |
| HTTP lifecycle | Each `Script` created and closed its own `requests.Session` | Borrows the shared context-managed `MaestroClient` | Zero per-resource session churn or `ResourceWarning` leaks. |
| Return value & state | `execute()` returned `None`; callers read mutable `.console`/`.value` | `execute()` returns immutable `ScriptResult(console, value, status)` and resets prior state before each run | Ergonomic one-shot `run_script()` support and no stale values leaking across runs. |

---

## DataTable Bulk Operations (`#11`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Initialization & refresh | `DataTable(env, 'Mfg::Part')` defaulted to `refresh=True` and `sync=True` | `DataTable(client, data_model, 'Mfg::Part')` defaults to `refresh=False` with explicit `table.refresh()` | Prevents surprise network I/O on construction and keeps write operations explicit. |
| Mutations & writes | `__setitem__`, `__delitem__`, `append()`, `extend()` fired immediate live uploads/deletions when `sync=True` | All row/table mutations stay local; call explicit `table.upload(...)` or `table.delete(rows)` returning `list[BulkOperationResult]` | Eliminates accidental live mutations to Maestro scenarios and enables predictable batching. |
| Pagination & `finishExport` | `RefreshData_async()` ran `asyncio.run()`, closed its own `AsyncClient` after one call, dropped the last full page when `TotalRows % page_size == 0`, and sent `finishExport=false` on every page | `refresh()` skips `GET` when `TotalRows == 0`, runs non-final pages concurrently via `ThreadPoolExecutor` with `finishExport=false`, and fetches the final page last with `finishExport=true` | Fixes exact-multiple pagination bug, supports repeated `refresh()`, works inside Jupyter/async apps, and closes server export handles cleanly. |
| Filter syntax | Undocumented string passed straight through | Documented Maestro filter expression syntax using single `=` (e.g. `Name = "PartA"`), not `==` | Matches live Maestro `/integration/V1/bulk/export` parser requirements. |
| `DataRow.to_dict()` | Returned `{"_data_table": self._data_table, "data": [...], "columns": [...]}` | Returns a clean `{column_name: value}` dict with round-trip `DataRow.from_dict()` | Ergonomic serialization and direct interoperability with pandas/JSON/CSV pipelines. |

---

## Workbook & Worksheet (`#12`)

| Area | Legacy `RapidResponse` | `maestro-py` | Rationale |
| :--- | :--- | :--- | :--- |
| Worksheet query params | Used `Scope=...` and manual `.replace('&', '%26').replace(' ', '%20')` string concatenation | Uses official `workbookScope` + optional `outputFormat` (`Raw`\|`Worksheet`) via `httpx` query encoding (Web Services Guide p.234–235) | Properly supports `Private` workbooks and arbitrary worksheet/workbook names (`&`, `#`, `%`, Unicode). |
| Worksheet paging & cancellation | Commented-out `RefreshData_async()` with broken concurrent cursor access; no cancel method | `Worksheet.refresh()` pages each `queryId` strictly sequentially (Web Services Guide p.235); `Workbook.refresh()` parallelizes across distinct worksheets; added `Worksheet.cancel_query()` (`DELETE /worksheet/{id}`, p.248) | Matches Maestro's single-cursor worksheet contract and prevents premature HTTP 400 handle-closed errors. |
| Worksheet upload chunking | `add_rows()` looped over chunks but re-uploaded `*rows` (all rows) on every iteration; expected `DeleteRowCount` and `Status` | `Worksheet.upload()` sends exact slices (`rows[start : start + chunk_size]`), supports `PreserveDataOrigin` and crosstab `Columns` (p.275), and parses official `DeletedRowCount` / optional `Status` (p.276) | Fixes duplicate-upload bug and aligns with official Maestro import responses. |
| Property setters & mutations | Setting `scenario`, `filter`, or `site_group` fired immediate hidden `RefreshData()`; `WorksheetRow.__setitem__` fired `upload()` when `sync=True` | Config setters and row mutations stay strictly local; call explicit `refresh()` / `upload()` | Predictable I/O with zero surprise network calls. |
| `Cell` initialization & dates | `Cell.__init__` crashed (`self.value` ran before `self.isEditable`); silent no-op on read-only assignment; hardcoded `date.today()` | Safe init order, raises `MaestroDataError` on read-only mutation, and `Cell.formatted_value(today=...)` injects clock deterministically | Fail-loud editability enforcement and deterministic testing across dates. |
