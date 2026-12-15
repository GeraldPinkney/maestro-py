# 0001 — Library Architecture and Public API Design

- **Status:** Accepted
- **Date:** 2026-12-15
- **Related Issue / PR:** #6

## Context

`maestro-py` is a ground-up rebuild of the legacy `GeraldPinkney/Maestro` (`RapidResponse`) Python library. Auditing the legacy codebase identified several structural issues that made maintenance, testing, and safe production usage difficult:

1. **Mixed HTTP stacks & resource leaks:** Modules mixed `requests.Session` and `httpx.AsyncClient` per resource, invoked `asyncio.run()` inside synchronous methods (breaking inside Jupyter / running event loops), called unawaited `aclose()`, and closed clients after a single refresh.
2. **Unsafe mutation defaults:** `DataTable` and `Worksheet` defaulted to `sync=True`, firing live HTTP uploads or deletions directly inside `__setitem__`, `__delitem__`, `append()`, and `extend()`.
3. **Security & logging hazards:** `BaseEnvironment.__init__()` called `logging.basicConfig(filename="logging.log", filemode="w")`, and several `RequestsError` paths interpolated `environment.global_headers` (containing `Authorization` tokens) into exception messages and logs.
4. **Silent errors & O(N²) startup:** Exceptions omitted `super().__init__()` and discarded status strings; `Script.execute()` swallowed `ScriptError`; `DataModel._add_fields_to_tables()` ran an O(N²) nested scan over `Fields.tab` with Windows-only `\\` path concatenation.
5. **Pagination & chunking bugs:** Multi-page exports dropped the final full page when `TotalRows` was an exact multiple of `page_size`, and `Worksheet.add_rows()` re-uploaded all rows on every loop iteration.

## Decision

We adopt the following foundational design decisions for `maestro-py`:

1. **Clean modern Pythonic API (clean break):** Use idiomatic `snake_case` naming (`refresh()`, `upload()`, `delete()`, `run_script()`, `site_group`, `variable_values`), typed domain value objects (`ScenarioRef`, `FilterRef`, `WorkbookRef`, `TableRef`), and strict `mypy` typing under package `maestro`, rather than carrying forward legacy `RapidResponse` naming quirks.
2. **Minimal runtime dependency footprint (`httpx` only):** Depend solely on `httpx` at runtime, using Python 3.12+ stdlib `dataclasses`, `pathlib`, `csv`, `urllib.parse`, and `importlib.resources` for domain models and metadata parsing.
3. **Sync-first `MaestroClient` with bounded concurrent page fetching:** Expose a single context-managed `MaestroClient` backed by one thread-safe `httpx.Client`. Perform multi-page export retrieval via bounded `concurrent.futures.ThreadPoolExecutor` workers over the shared client, preserving deterministic row order and avoiding `asyncio.run()` inside synchronous code. Defer an idiomatic `AsyncMaestroClient` until the sync surface stabilizes.
4. **Explicit writes by default:** Keep all in-memory row/cell mutations local until the caller explicitly invokes `.upload()` or `.delete()`.
5. **Fail-loud, secret-safe error handling:** Build a typed `MaestroError` hierarchy that always calls `super().__init__()` with contextual diagnostics while strictly redacting credentials, tokens, and `Authorization` headers from `__repr__`, exceptions, and logs.

## Consequences

- **Positive:**
  - Single, predictable HTTP lifecycle with zero unclosed sessions or `ResourceWarning` leaks.
  - 100% deterministic offline test suite via `httpx.MockTransport` and injected clocks (`clock=` / `today=`).
  - Safe inside scripts, notebooks, CLIs, and existing asyncio applications without event-loop conflicts.
  - Minimal install size and low supply-chain surface (`httpx` only at runtime).
  - Accidental live writes to Kinaxis Maestro cannot happen via casual list/cell mutations.
- **Negative / Trade-offs:**
  - Existing scripts written against the legacy `RapidResponse` package require small call-site updates when migrating (mitigated by a migration table in `README.md`).
  - Manual validation helpers are written with stdlib `dataclasses` rather than automatic schema coercion from Pydantic.
  - Native `async`/`await` callers must wait for a follow-up `AsyncMaestroClient` issue.
- **Rollback / Reversal:**
  - A thin legacy compatibility shim module (`maestro.compat`) can be added later without disturbing core modules if existing callers need drop-in migration.
  - `AsyncMaestroClient` can be added additively alongside `MaestroClient` reusing the pure `models`, `exceptions`, and `data_model` layers.
  - Optional write-through (`auto_sync=True`) could be introduced as an explicit opt-in flag later if a concrete workflow requires it.

## Alternatives Considered

- **Legacy-compatible public API:** Rejected because preserving PascalCase parameters (`SiteGroup`, `VariableValues`), `RefreshData_async`, and dict-based configs would cement legacy ergonomics and typing issues into the new codebase.
- **`httpx` + Pydantic v2:** Rejected to keep the library lightweight and avoid imposing a Pydantic major-version constraint on downstream data engineering environments; stdlib frozen dataclasses + strict `mypy` cover our validation needs cleanly.
- **Dual sync + async clients from day one:** Rejected to avoid doubling initial surface area and test maintenance before core Maestro REST contracts are validated end-to-end.
- **Live write-through (`sync=True`) by default:** Rejected because implicit network mutations during item assignment are surprising, hard to batch, and risky against production Maestro scenarios.
