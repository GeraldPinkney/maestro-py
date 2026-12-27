# maestro-py

Modern, strictly typed Python 3.12+ client library and offline metadata CLI for **Kinaxis Maestro** (formerly RapidResponse).

## Highlights

- **Single runtime dependency (`httpx`):** Lightweight install with stdlib frozen dataclasses (`py.typed` / `mypy --strict`).
- **Sync-first, leak-free HTTP lifecycle:** Context-managed `MaestroClient` backed by one thread-safe `httpx.Client`, with `BasicAuth` and thread-safe cached `OAuth2ClientCredentialsAuth` (plus single automatic `401` refresh retry).
- **Explicit writes by default:** In-memory row and cell edits stay local until you call `.upload()` or `.delete()`—no surprise live writes to Maestro scenarios.
- **Fast O(N) offline & live `DataModel`:** Load table/column metadata from the packaged snapshot (`DataModel.from_package()`), a local TSV directory (`from_directory()`), or a live helper workbook (`from_workbook()`), and cache snapshots locally (`to_directory()`).
- **Safe pagination & cancellation:** Bounded concurrent bulk export with `finishExport=true` cleanup, sequential per-`queryId` worksheet paging, parallel multi-worksheet refresh, and `DELETE /worksheet/{id}` cancellation.
- **Secret-safe errors & logging:** Passwords, client secrets, bearer tokens, `Authorization` headers, and sensitive query parameters are redacted from `__repr__`, exceptions, and logs; library loggers use `NullHandler` without modifying root logging.

## Installation

Requires **Python 3.12+**.

> **Note:** `maestro-py` is not yet published to PyPI. Until an initial PyPI release is published, install directly from GitHub or a local checkout/wheel using `pip` or `uv`.

```bash
# With pip (from GitHub)
pip install git+https://github.com/GeraldPinkney/maestro-py

# With uv (from GitHub)
uv add git+https://github.com/GeraldPinkney/maestro-py

# From a local checkout or built wheel
pip install -e .                        # editable install with pip
uv add ../path/to/maestro-py            # add local checkout in another uv project
uv sync                                 # set up .venv inside this repo for development
```

By default, both `pip` and `uv` fetch packages from PyPI (`https://pypi.org/simple`). To point `uv` at a private package index (e.g. Artifactory or Azure Artifacts), configure `[[tool.uv.index]]` in `pyproject.toml` or set `UV_DEFAULT_INDEX` / `--default-index`.

## Quickstart

### 1. Configure and Open a Client

Prefer environment-driven configuration via `MaestroConfig.from_env()` (see [.env.example](.env.example)), or construct `MaestroConfig` explicitly with `BasicAuth` or `OAuth2ClientCredentialsAuth`:

```python
import os
from maestro import (
    BasicAuth,
    MaestroClient,
    MaestroConfig,
    OAuth2ClientCredentialsAuth,
    ScenarioRef,
)

# Option A: Load MAESTRO_URL, MAESTRO_AUTH_TYPE, and credentials from environment
config = MaestroConfig.from_env()

# Option B: Explicit BasicAuth (never hardcode real credentials in source)
config = MaestroConfig(
    base_url="https://maestro.example.com",
    auth=BasicAuth(
        username=os.environ["MAESTRO_USERNAME"],
        password=os.environ["MAESTRO_PASSWORD"],
    ),
    default_scenario=ScenarioRef("Enterprise Data", scope="Public"),
)

# Option C: Explicit OAuth2 client credentials
oauth_config = MaestroConfig(
    base_url="https://maestro.example.com",
    auth=OAuth2ClientCredentialsAuth(
        client_id=os.environ["MAESTRO_CLIENT_ID"],
        client_secret=os.environ["MAESTRO_CLIENT_SECRET"],
        token_url="https://maestro.example.com/oauth2/token",
    ),
)

with MaestroClient(config) as client:
    ...
```

### 2. Inspect Table Metadata (`DataModel`)

```python
from maestro import DataModel

# Offline packaged metadata snapshot (zero network calls)
model = DataModel.from_package()
part = model.get_table("Mfg::Part")
print(part.name, part.key_fields, model.validate_field("Mfg::Part", "Site.Value"))

# Or load live from a helper workbook and cache locally as Tables.tab / Fields.tab
# live_model = DataModel.from_workbook(client, workbook="KXSHelperREST")
# live_model.to_directory("./maestro_model_cache")
# cached_model = DataModel.from_directory("./maestro_model_cache")
```

### 3. Bulk Export, Upload, and Delete (`DataTable` & `DataRow`)

> **Filter syntax note:** Maestro `/integration/V1/bulk/export` filter expressions use single `=` (e.g. `Name = "PART-001"`), not `==`.

```python
from maestro import DataModel, DataRow, DataTable, MaestroClient, MaestroConfig, ScenarioRef

model = DataModel.from_package()

with MaestroClient(MaestroConfig.from_env()) as client:
    parts = DataTable(
        client,
        model,
        "Mfg::Part",
        columns=["Name", "Site.Value", "Description"],
        table_filter='Name = "PART-001"',
        scenario=ScenarioRef("Sandbox", scope="Public"),
    )

    # Explicit refresh (constructor defaults to refresh=False)
    rows = parts.refresh()
    records = [row.to_dict() for row in rows]

    # Explicit batched upload and delete
    new_row = DataRow.from_dict(
        {"Name": "PART-002", "Site.Value": "SITE-A", "Description": "Demo part"},
        parts.columns,
    )
    upload_results = parts.upload([new_row])
    delete_results = parts.delete([new_row])
```

### 4. Query and Import Workbooks & Worksheets (`Workbook` / `Worksheet`)

```python
from maestro import FilterRef, MaestroClient, MaestroConfig, ScenarioRef, Workbook, Worksheet

with MaestroClient(MaestroConfig.from_env()) as client:
    # Single worksheet refresh (sequential per-queryId paging)
    ws = Worksheet(
        client,
        workbook="Orders by Customer",
        name="Order Lines",
        scenario=ScenarioRef("Sandbox", scope="Public"),
        filter_ref=FilterRef("All Parts", scope="Public"),
    )
    rows = ws.refresh(page_size=5000, output_format="Raw")

    # Multi-worksheet parallel refresh
    wb = Workbook(
        client,
        workbook="Orders by Customer",
        worksheet_names=["Order Lines", "Summary"],
        scenario=ScenarioRef("Sandbox", scope="Public"),
    )
    data_by_sheet = wb.refresh()

    # Explicit chunked upload (rows are never uploaded on item assignment)
    import_results = ws.upload(rows[:10], chunk_size=5000)
```

### 5. Execute Maestro Scripts (`Script` & `run_script`)

```python
from maestro import MaestroClient, MaestroConfig, Script, run_script

with MaestroClient(MaestroConfig.from_env()) as client:
    # One-shot helper (raises MaestroScriptError on script error by default)
    result = run_script(client, "My.Helper.Script", parameters={"Limit": 50})
    print(result.status, result.value)

    # Reusable Script object with opt-in non-raising inspection
    script = Script(client, "My.Helper.Script", scope="Public")
    raw = script.execute(parameters={"Limit": 10}, raise_on_error=False)
```

## CLI (`maestro-py`)

`maestro-py` provides environment diagnostics (`doctor`), offline DataModel inspection (`model tables` / `model describe`), and live metadata cache synchronization (`model sync`):

```bash
maestro-py --version
maestro-py doctor
maestro-py doctor --live --json
maestro-py model tables --namespace Mfg --search Part
maestro-py model tables --namespace Mfg --json
maestro-py model describe Mfg::Part
maestro-py model describe Mfg::Part --json
maestro-py model describe Mfg::Part --data-dir ./maestro_model_cache
maestro-py model sync --out ./maestro_model_cache
```

## Error Handling

All library exceptions inherit from `MaestroError`:

- `MaestroConfigError` — missing or invalid configuration/environment variables.
- `MaestroAuthError` — authentication or OAuth2 token acquisition/refresh failures (`.status_code`, `.response_excerpt`).
- `MaestroHTTPError` — non-2xx HTTP responses (`.status_code`, `.method`, `.url`, `.response_excerpt`) and transport errors.
- `MaestroScriptError` — Maestro script execution errors returned by `Script.execute()` / `run_script()` (`.code`, `.script_name`, `.script_scope`, `.console`, `.error_location`).
- `MaestroModelError` — unknown table, column, or reference path during `DataModel` lookup/validation (`.table`, `.field`).
- `MaestroDataError` — malformed payloads, failed bulk jobs, or invalid row/upload inputs (`.details`).

```python
from maestro import (
    MaestroAuthError,
    MaestroDataError,
    MaestroError,
    MaestroHTTPError,
    MaestroScriptError,
)

try:
    rows = parts.refresh()
except MaestroAuthError as exc:
    print(f"Authentication failed: {exc}")
except MaestroHTTPError as exc:
    print(f"HTTP {exc.status_code} at {exc.url}: {exc}")
except MaestroScriptError as exc:
    print(f"Script {exc.script_name} failed ({exc.code}): {exc.message}")
except MaestroDataError as exc:
    print(f"Maestro data error: {exc} ({exc.details})")
except MaestroError as exc:
    print(f"Unexpected Maestro error: {exc}")
```

## Logging & Retries

`maestro-py` emits structured debug/diagnostic logs under the `"maestro"` logger hierarchy (`maestro.client`, `maestro.tables`, `maestro.workbooks`, `maestro.data_model`) using a `NullHandler` by default so it never alters your application's root logging configuration. Enable debug output explicitly when diagnosing requests:

```python
import logging

logging.basicConfig(level=logging.INFO)
logging.getLogger("maestro.client").setLevel(logging.DEBUG)
```

Transient `429` responses (plus `503` and transport errors on idempotent `GET`/`HEAD`/`OPTIONS`/`DELETE` requests) can be retried automatically with exponential backoff and `Retry-After` support by setting `max_retries` (defaults to `0`):

```python
config = MaestroConfig.from_env()  # honors MAESTRO_MAX_RETRIES, MAESTRO_TIMEOUT, MAESTRO_VERIFY_SSL, etc.
# Or explicitly:
# config = MaestroConfig(..., max_retries=3, retry_backoff_seconds=0.5)
```

## Packaged Maestro Helper Assets & Custom Namespaces

The package ships optional Kinaxis Maestro helper artifacts under `src/maestro/data/` (accessible at runtime via `importlib.resources.files("maestro.data")`):

- `KXSHelperREST.wwb` — helper workbook used by `DataModel.from_workbook(client, workbook="KXSHelperREST")` to export live table and field metadata.
- `GP.GetWorkbook.Worksheets.spt` — helper script used by `Workbook` when discovering worksheets via script execution.
- `GP.GetWorkbook.Variables.spt` — helper script used for inspecting workbook variable definitions.
- `Tables.tab` and `Fields.tab` — bundled offline metadata snapshot used by `DataModel.from_package()` and `maestro-py model ...`.

Import `KXSHelperREST.wwb` and the `.spt` scripts into your Maestro environment (e.g. Public scope) if you want to use live `DataModel.from_workbook()` discovery or script-backed workbook introspection.

> **Custom & cross-namespace fields:** Reference tables with explicit namespaces (e.g. `Mfg::Part`, `Custom::MyTable`). When exporting fields that belong to a different namespace than their owning table, `DataTable` automatically emits the namespace-qualified `fieldName` required by Maestro `/integration/V1/bulk/export`.

## Security & Operational Hygiene

- **Never commit `.env` or live credentials.** Copy [.env.example](.env.example) to a git-ignored `.env` for local opt-in integration tests (`MAESTRO_URL`, `MAESTRO_USERNAME`, `MAESTRO_PASSWORD`, etc.).
- **Automatic redaction:** `BasicAuth`, `OAuth2ClientCredentialsAuth`, `MaestroClient`, and `redact_url()` strip passwords, client secrets, bearer tokens, `Authorization` headers, and sensitive query parameters from representations, exceptions, and logs.
- **No implicit writes or global logging side effects:** Library imports perform zero network or file I/O, never call `logging.basicConfig()`, and never write to Maestro until you call `.upload()`, `.delete()`, or `.execute()`.
- See [SECURITY.md](SECURITY.md) for vulnerability reporting.

## Migrating from Legacy `RapidResponse`

| Area | Legacy `RapidResponse` | `maestro-py` |
| :--- | :--- | :--- |
| Config & client | `Environment({...})` dict; mixed `requests` + `httpx.AsyncClient` + `asyncio.run()` | `MaestroConfig` / `MaestroConfig.from_env()` + context-managed sync `MaestroClient` |
| Auth & secrets | Shared mutable `global_headers`; credentials leaked in error strings | `BasicAuth` / thread-safe `OAuth2ClientCredentialsAuth` with automatic `401` retry and redaction |
| DataModel | Single `DataModel(...)` constructor; O(N²) indexing; Windows `\\` joins | `DataModel.from_package()` / `from_directory()` / `from_workbook()` + `to_directory()`, O(N) indexed, cycle-safe |
| DataTable writes | Default `refresh=True`, `sync=True` (writes inside `__setitem__` / `append`) | Default `refresh=False`; local mutations + explicit `refresh()`, `upload()`, `delete()` |
| Workbooks | `Scope=` param; broken concurrent cursor paging; duplicate chunk uploads | Official `workbookScope`/`outputFormat`; sequential per-`queryId` paging; parallel sheet refresh; `cancel_query()` |
| Scripts | `Script.execute()` swallowed `ScriptError` and returned `None` | `Script.execute()` / `run_script()` return immutable `ScriptResult` and raise `MaestroScriptError` by default |
| Exceptions | Skipped `super().__init__()`, logged raw payloads inside `__init__` | Typed `MaestroError` hierarchy with contextual diagnostics and zero side-effect logging |

For the complete per-module migration reference, see [docs/migration-from-legacy.md](docs/migration-from-legacy.md).

## Local Development

This repository uses **[uv](https://docs.astral.sh/uv/)** (`pyproject.toml` + `uv.lock`) to manage `.venv` and pinned dependencies deterministically:

| `pip` / `venv` workflow | `uv` equivalent |
| :--- | :--- |
| `python -m venv .venv` + `pip install -e ".[dev]"` | `uv sync` |
| `pip install <pkg>` + update requirements | `uv add <pkg>` |
| `pip install --require-hashes -r requirements.lock` | `uv sync --locked` (used in CI) |
| Activate `.venv` then run `pytest` | `uv run pytest` |
| Drop-in `pip` CLI | `uv pip install ...` |

```bash
uv sync
uv run python tests/test_fixture_integrity.py
uv run python tests/test_repo_boundary.py
uv run ruff check src tests .agents/hooks
uv run ruff format --check src tests .agents/hooks
uv run mypy src
uv run pytest
```

To run opt-in live integration tests against a configured local/dev Maestro instance (requires a local `.env` with `MAESTRO_*` variables):

```bash
uv run pytest -m integration
```

## Documentation

- [Architecture Overview](docs/architecture.md)
- [Architecture Decision Records (ADRs)](docs/adr/README.md)
- [Legacy Migration Guide](docs/migration-from-legacy.md)
- [Changelog](CHANGELOG.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
