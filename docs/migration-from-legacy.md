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
| Exception `str()` & logging | Subclasses skipped `super().__init__()`, discarded `self.msg + ...`, and logged raw responses/payloads inside `__init__` | Every exception calls `super().__init__(message)`, truncates response excerpts, redacts URL query secrets, and never logs from `__init__` | Prevents empty `str(exc)` tracebacks, side-effect logging, and credential leaks. |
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
