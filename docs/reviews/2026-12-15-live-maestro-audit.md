# Dated Code & Live Environment Review — 2026-12-15

- **Date:** 2026-12-15
- **Audited Commit:** `76a0f54` (`main`, post-PR `#18` / Issue `#9`)
- **Scope:** Static codebase review (`src/maestro/`, `tests/`, `pyproject.toml`, `.github/workflows/ci.yml`, `README.md`), wheel packaging inspection (`uv build --wheel`), and non-destructive live read-only probes against a local Kinaxis Maestro instance.
- **Verdict:** `mergeable` (zero blockers; all CI and live checks green, with concrete hardening and contract follow-ups logged below).

---

## Verified Baseline

- **Wheel packaging:** Built `maestro_py-0.1.0-py3-none-any.whl` includes `maestro/py.typed` and all 5 assets under `maestro/data/` (`Tables.tab`, `Fields.tab`, `KXSHelperREST.wwb`, `GP.GetWorkbook.Worksheets.spt`, `GP.GetWorkbook.Variables.spt`).
- **Offline DataModel performance:** `DataModel.from_package()` loaded and indexed 621 tables + 3,215 fields in `119.3 ms`.
- **Live Maestro contracts confirmed:**
  - `ScriptError` payload keys match `MaestroScriptError` 1-to-1: `['Character', 'Code', 'Console', 'Line', 'Message', 'ScriptName', 'ScriptScope']`.
  - Bulk export out-of-order paging with `finishExport=false` keeps the server export handle open (fetching the final page first still allowed page 0 to succeed); `finishExport=true` closes the handle cleanly (subsequent `GET` returns HTTP 404).
  - Live key-reference explosion verified on `Mfg::Part`, `Mfg::PartCustomer`, and `Mfg::IndependentDemand` (`Order` → `Order.Id`, `Order.Site.Value`, `Order.Type.ControlSet.Value`, `Order.Type.Value`).

---

## Findings

### Blocker
_(None.)_

### Major

1. **Unredacted URL in client structured logs** — `src/maestro/client.py:294-320`
   - `_send_with_auth()` logged raw `url=url` on `http_transport_error` and `http_response` events, bypassing URL query-secret redaction in `src/maestro/exceptions.py:36-54`.
   - **Action / Follow-up:** Logged and resolved in `#19` (merged via PR `#22`).
2. **Structured Maestro 400 error details hidden from `str(MaestroHTTPError)` and `MaestroAuthError` lacking status/excerpt** — `src/maestro/exceptions.py:85-106`, `src/maestro/client.py:334-347`
   - Live probe with an invalid filter returned `{"Message":"Invalid input.","Errors":{"input.Filter":["Enter an expression."]}}`, which was stored on `response_excerpt` but omitted from `str(exc)`. `401`/`403` dropped `status_code` and response detail on `MaestroAuthError`.
   - **Action / Follow-up:** Logged and resolved in `#19` (merged via PR `#22`).
3. **Positional column indexing and `KeyIsOptional` mismatch in `DataModel.from_workbook()`** — `src/maestro/data_model.py:418-456`
   - Live `KXSHelperREST` exposes stable column IDs (`Name`, `Namespace`, `Type`, `KeyIsOptional`, `IdentificationFields` for `DataModel_Tables`; `Table`, `Namespace`, `Name`, `Type`, `IsKey`, `RelatedTableName`, `RelatedTableName2`, `FieldNameSpace` for `DataModel_Fields`).
   - On live Maestro, `Mfg::OnHand` returned `KeyIsOptional == 'Y'` with `key_fields == ()`, setting `is_keyed=True` on a table without key columns (packaged `Tables.tab` reports `is_keyed=False`).
   - **Action / Follow-up:** Logged in `#20`.
4. **Live `TotalRows == 0` auto-closes bulk export handles; Maestro filter uses `=` (not `==`)** — live probe on `Mfg::Part`
   - When `POST /integration/V1/bulk/export` returns `TotalRows == 0`, Maestro closes the export handle immediately; any follow-up `GET` returns HTTP 404.
   - Maestro filter expressions require single `=` (`Name = "X"` / `Name = 'X'`), not `==`.
   - **Action / Follow-up:** Recorded in `#11` comment for `DataTable` implementation.

### Minor

5. **Packaged DataModel snapshot drift & sequential workbook fetch** — `src/maestro/data_model.py:592-614`
   - Packaged snapshot contains 621 tables vs 1,338 tables on live Maestro (758 live tables not in snapshot, plus `Blob` datatype).
   - Sequential fetch of 15 worksheet pages in `from_workbook()` took `3.56 s`; concurrent page fetching and local snapshot export (`DataModel.to_directory()`) tracked in `#20`.
6. **Template starter copy still in `README.md`** — `README.md:1-87`
   - Tracked in `#13`.
7. **Live OAuth2 path not yet exercised against local instance** — `tests/test_integration_client.py:19-56`
   - Local `.env` exercised `BasicAuth`; opt-in live OAuth2 verification remains a gap until an OAuth2 client is configured in the local test environment.
8. **Defensive branch coverage gaps** — `src/maestro/client.py:35-56`, `src/maestro/data_model.py:418-614`
   - Client env-parser branches addressed in `#19`; DataModel workbook malformed-payload branches tracked alongside `#20`.

---

## Follow-up Issues Raised / Updated

- `#19` — `fix(client): redact logged URLs and surface Maestro error details in exceptions` *(closed via PR `#22`)*
- `#20` — `feat(data-model): column-ID workbook mapping, concurrent fetch, and local snapshot export`
- `#21` — `docs: record 2026-12-15 repo and live Maestro audit in docs/reviews`
- `#11` — updated with live Maestro bulk-export `TotalRows == 0`, `finishExport` ordering, `=` filter syntax, and `Blob` datatype requirements
