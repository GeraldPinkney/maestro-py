"""Context-managed asynchronous HTTP client for Kinaxis Maestro REST endpoints."""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Self
from urllib.parse import quote

import httpx

from maestro.client import (
    _ASYNC_SCRIPT_PATH,
    _BULK_PATH,
    _IDEMPOTENT_METHODS,
    _OAUTH2_PATH,
    _SCRIPT_PATH,
    _WORKBOOK_PATH,
    _WORKFLOW_PATH,
    _WORKSHEET_PATH,
    MaestroClient,
    MaestroConfig,
    _parse_retry_after,
    _resolve_default_user_agent,
)
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import (
    MaestroAuthError,
    MaestroConfigError,
    MaestroDataError,
    MaestroHTTPError,
    redact_url,
)
from maestro.logging_utils import format_event
from maestro.models import (
    ALL_PARTS_FILTER,
    ALL_SITES,
    SCOPE_PUBLIC,
    BulkOperationResult,
    FilterRef,
    ScenarioRef,
    Scope,
    ScriptResult,
    TableRef,
    WorkbookRef,
    normalize_handle_id,
)
from maestro.scripts import _parse_script_response, _validate_name, _validate_scope
from maestro.tables import (
    DataRow,
    _extract_bulk_errors,
    _normalize_optional_code,
    _split_escaped_delimited_row,
    calc_optimal_page_size,
)
from maestro.workbooks import OutputFormat, WorksheetColumn, WorksheetRow

_LOGGER = logging.getLogger("maestro.async_client")
_LOGGER.addHandler(logging.NullHandler())


def _resolve_table_columns(
    data_model: DataModel,
    schema: TableSchema,
    requested: Sequence[str] | None,
) -> tuple[ColumnSchema, ...]:
    resolved: list[ColumnSchema] = []
    seen_names: set[str] = set()

    def _append_unique(col: ColumnSchema) -> None:
        if col.name not in seen_names:
            seen_names.add(col.name)
            resolved.append(col)

    if requested is None:
        for col in schema.fields:
            if col.datatype == "CompoundVector":
                continue
            if col.is_reference and not col.is_key:
                continue
            if col.is_reference and col.is_key:
                for exploded in data_model.explode_reference_field(schema.ref, col):
                    _append_unique(exploded)
            else:
                _append_unique(col)
    else:
        for field_path in requested:
            col = data_model.get_field(schema.ref, field_path)
            if col.datatype == "CompoundVector":
                continue
            if col.is_reference and col.is_key:
                for exploded in data_model.explode_reference_field(schema.ref, col):
                    _append_unique(exploded)
            else:
                _append_unique(col)

    if not resolved:
        raise MaestroDataError(f"No exportable columns resolved for table {schema.name}")
    return tuple(resolved)


def _qualify_fields(schema: TableSchema, columns: Sequence[ColumnSchema]) -> list[str]:
    table_ns = schema.ref.namespace
    qualified: list[str] = []
    for col in columns:
        field_ns = col.field_namespace or table_ns
        if field_ns == table_ns:
            qualified.append(col.name)
        else:
            qualified.append(f"{field_ns}::{col.name}")
    return qualified


class AsyncMaestroClient:
    """Context-managed asynchronous HTTP client backed by one ``httpx.AsyncClient``."""

    def __init__(
        self,
        config: MaestroConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self._config = config
        self._sleep = sleep
        self._now = now or (lambda: datetime.datetime.now(datetime.UTC))
        self._user_agent = config.user_agent or _resolve_default_user_agent()
        limits = httpx.Limits(
            max_connections=config.max_connections,
            max_keepalive_connections=config.max_connections,
        )
        timeout = httpx.Timeout(
            timeout=config.read_timeout,
            connect=config.connect_timeout,
        )
        self._http = httpx.AsyncClient(
            limits=limits,
            timeout=timeout,
            verify=config.verify_ssl,
            transport=transport,
        )

    @property
    def config(self) -> MaestroConfig:
        return self._config

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def default_scenario(self) -> ScenarioRef:
        return self._config.default_scenario

    @property
    def max_connections(self) -> int:
        return self._config.max_connections

    @property
    def oauth2_url(self) -> str:
        return f"{self._config.base_url}{_OAUTH2_PATH}"

    @property
    def bulk_export_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/export"

    @property
    def bulk_upload_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/upload"

    @property
    def bulk_remove_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/remove"

    @property
    def bulk_dataupdate_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/dataupdate"

    @property
    def bulk_tableorder_url(self) -> str:
        return f"{self._config.base_url}{_BULK_PATH}/tableorder"

    @property
    def workbook_url(self) -> str:
        return f"{self._config.base_url}{_WORKBOOK_PATH}"

    @property
    def workbook_import_url(self) -> str:
        return f"{self._config.base_url}{_WORKBOOK_PATH}/import"

    @property
    def worksheet_url(self) -> str:
        return f"{self._config.base_url}{_WORKSHEET_PATH}"

    @property
    def script_url(self) -> str:
        return f"{self._config.base_url}{_SCRIPT_PATH}"

    @property
    def async_script_url(self) -> str:
        return f"{self._config.base_url}{_ASYNC_SCRIPT_PATH}"

    @property
    def workflow_url(self) -> str:
        return f"{self._config.base_url}{_WORKFLOW_PATH}"

    @property
    def is_closed(self) -> bool:
        return self._http.is_closed

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` connection pool."""
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"AsyncMaestroClient(base_url={self.base_url!r}, auth={self._config.auth!r})"

    def _ensure_open(self) -> None:
        if self._http.is_closed:
            raise MaestroConfigError("AsyncMaestroClient is closed and cannot send requests")

    async def _get_auth_header(self) -> str:
        aget = getattr(self._config.auth, "aget_auth_header", None)
        if not callable(aget):
            raise MaestroConfigError(
                f"Auth strategy {type(self._config.auth).__name__} does not support async HTTP"
            )
        header: str = await aget(self._http)
        return header

    async def authenticate(self) -> None:
        """Ensure credentials are ready (e.g. acquire/cache an OAuth2 token)."""
        self._ensure_open()
        await self._get_auth_header()

    def _compute_retry_delay(
        self,
        *,
        attempt: int,
        retry_after_header: str | None = None,
    ) -> float:
        now_utc = self._now().astimezone(datetime.UTC)
        parsed = _parse_retry_after(retry_after_header, now_utc=now_utc)
        if parsed is not None:
            return min(parsed, self._config.retry_max_backoff_seconds)
        backoff = self._config.retry_backoff_seconds * (2**attempt)
        return min(backoff, self._config.retry_max_backoff_seconds)

    @staticmethod
    def _can_retry_status(method: str, status_code: int) -> bool:
        if status_code == 429:
            return True
        return status_code == 503 and method.upper() in _IDEMPOTENT_METHODS

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: Any | None = None,
    ) -> httpx.Response:
        """Send an authenticated async HTTP request with 401 refresh and optional retries."""
        self._ensure_open()
        return await self._send_with_auth(
            method=method,
            url=url,
            params=params,
            json_body=json_body,
            auth_retried=False,
            attempt=0,
        )

    async def _send_with_auth(
        self,
        *,
        method: str,
        url: str,
        params: Mapping[str, str | int] | None,
        json_body: Any | None,
        auth_retried: bool,
        attempt: int,
    ) -> httpx.Response:
        auth_header = await self._get_auth_header()
        headers: dict[str, str] = {
            "Authorization": auth_header,
            "Accept": "application/json",
            "User-Agent": self._user_agent,
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        safe_url = redact_url(url) or url
        started = time.monotonic()
        try:
            response = await self._http.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            _LOGGER.error(
                "%s",
                format_event(
                    "async_http_transport_error",
                    level="ERROR",
                    method=method,
                    url=safe_url,
                    error_type=type(exc).__name__,
                    duration_ms=elapsed_ms,
                ),
            )
            if (
                isinstance(exc, httpx.TransportError)
                and method.upper() in _IDEMPOTENT_METHODS
                and attempt < self._config.max_retries
            ):
                delay = self._compute_retry_delay(attempt=attempt)
                await self._sleep(delay)
                return await self._send_with_auth(
                    method=method,
                    url=url,
                    params=params,
                    json_body=json_body,
                    auth_retried=auth_retried,
                    attempt=attempt + 1,
                )
            raise MaestroHTTPError(
                f"HTTP transport error ({type(exc).__name__})",
                method=method,
                url=safe_url,
            ) from exc

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        _LOGGER.debug(
            "%s",
            format_event(
                "async_http_response",
                level="DEBUG",
                method=method,
                url=safe_url,
                status_code=response.status_code,
                duration_ms=elapsed_ms,
            ),
        )

        if response.status_code == 401 and not auth_retried and self._config.auth.supports_refresh:
            self._config.auth.invalidate(failed_header=auth_header)
            return await self._send_with_auth(
                method=method,
                url=url,
                params=params,
                json_body=json_body,
                auth_retried=True,
                attempt=attempt,
            )

        if attempt < self._config.max_retries and self._can_retry_status(
            method, response.status_code
        ):
            delay = self._compute_retry_delay(
                attempt=attempt,
                retry_after_header=response.headers.get("Retry-After"),
            )
            await self._sleep(delay)
            return await self._send_with_auth(
                method=method,
                url=url,
                params=params,
                json_body=json_body,
                auth_retried=auth_retried,
                attempt=attempt + 1,
            )

        if response.status_code in {401, 403}:
            raise MaestroAuthError(
                f"Authentication/authorization failed with HTTP {response.status_code} "
                f"for {method} {safe_url}",
                status_code=response.status_code,
                response_excerpt=response.text,
            )

        if response.status_code < 200 or response.status_code >= 300:
            raise MaestroHTTPError(
                f"Maestro API returned HTTP {response.status_code}",
                status_code=response.status_code,
                method=method,
                url=url,
                response_excerpt=response.text,
            )

        return response

    async def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any]:
        """Perform an authenticated async ``GET`` request and decode a JSON object."""
        response = await self.request("GET", url, params=params)
        return MaestroClient._decode_json_object(response, method="GET", url=url)

    async def post_json(
        self,
        url: str,
        *,
        json_body: Any | None = None,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any]:
        """Perform an authenticated async ``POST`` request and decode a JSON object."""
        response = await self.request("POST", url, params=params, json_body=json_body)
        return MaestroClient._decode_json_object(response, method="POST", url=url)

    # --- High-level Async Operations ----------------------------------------------

    async def run_script(
        self,
        name: str,
        *,
        scope: Scope = SCOPE_PUBLIC,
        parameters: Mapping[str, Any] | None = None,
        raise_on_error: bool = True,
    ) -> ScriptResult:
        """Asynchronously execute a script via ``POST /integration/V1/script/{scope}/{name}``."""
        valid_name = _validate_name(name)
        valid_scope = _validate_scope(scope)
        encoded_name = quote(valid_name, safe="")
        payload = dict(parameters) if parameters is not None else {}
        response_dict = await self.post_json(
            f"{self.script_url}/{valid_scope}/{encoded_name}",
            json_body=payload,
        )
        result, script_err = _parse_script_response(
            response_dict,
            script_name=valid_name,
            script_scope=valid_scope,
        )
        if script_err is not None and raise_on_error:
            raise script_err
        return result

    async def export_table(
        self,
        data_model: DataModel,
        table: TableRef | str,
        *,
        columns: Sequence[str] | None = None,
        table_filter: str = "",
        scenario: ScenarioRef | None = None,
        currency: str | None = None,
        unit_of_measure: str | None = None,
        page_size: int | None = None,
    ) -> list[DataRow]:
        """Asynchronously export rows via ``POST/GET /integration/V1/bulk/export``."""
        if page_size is not None and page_size < 1:
            raise MaestroDataError(f"page_size must be >= 1, got {page_size}")

        schema = data_model.get_table(table)
        resolved_cols = _resolve_table_columns(data_model, schema, columns)
        target_scenario = scenario or self.default_scenario

        init_payload: dict[str, Any] = {
            "Scenario": target_scenario.to_api_dict(),
            "Table": schema.ref.to_api_dict(),
            "Fields": _qualify_fields(schema, resolved_cols),
            "Filter": str(table_filter),
        }
        norm_currency = _normalize_optional_code(currency)
        norm_uom = _normalize_optional_code(unit_of_measure)
        if norm_currency is not None:
            init_payload["Currency"] = norm_currency
        if norm_uom is not None:
            init_payload["UnitOfMeasure"] = norm_uom

        init_resp = await self.post_json(self.bulk_export_url, json_body=init_payload)
        raw_total = init_resp.get("TotalRows")
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise MaestroDataError(f"Bulk export returned invalid TotalRows: {raw_total!r}")
        if raw_total == 0:
            return []

        raw_export_id = init_resp.get("ExportId")
        if not isinstance(raw_export_id, str):
            raise MaestroDataError("Bulk export response missing string 'ExportId'")
        export_id = normalize_handle_id(raw_export_id)

        effective_page_size = (
            page_size if page_size is not None else calc_optimal_page_size(resolved_cols)
        )
        offsets = list(range(0, raw_total, effective_page_size))
        sem = asyncio.Semaphore(self._config.max_connections)

        async def _fetch_page(start_row: int, *, finish_export: bool) -> list[DataRow]:
            async with sem:
                page_resp = await self.get_json(
                    f"{self.bulk_export_url}/{export_id}",
                    params={
                        "startRow": start_row,
                        "pageSize": effective_page_size,
                        "delimiter": "\t",
                        "finishExport": "true" if finish_export else "false",
                    },
                )
            raw_rows = page_resp.get("Rows")
            if not isinstance(raw_rows, list):
                raise MaestroDataError(
                    f"Bulk export page missing 'Rows' list at startRow={start_row}"
                )
            parsed: list[DataRow] = []
            for raw_line in raw_rows:
                if not isinstance(raw_line, str):
                    raise MaestroDataError(
                        f"Expected tab-delimited string row, got {type(raw_line).__name__}"
                    )
                parsed.append(DataRow(_split_escaped_delimited_row(raw_line, "\t"), resolved_cols))
            return parsed

        fetched: list[DataRow] = []
        try:
            if len(offsets) == 1:
                fetched.extend(await _fetch_page(offsets[0], finish_export=True))
            else:
                leading_pages = await asyncio.gather(
                    *(_fetch_page(start, finish_export=False) for start in offsets[:-1])
                )
                for page in leading_pages:
                    fetched.extend(page)
                fetched.extend(await _fetch_page(offsets[-1], finish_export=True))
        except BaseException:
            try:
                await self.request("DELETE", f"{self.bulk_export_url}/{export_id}")
            except Exception as exc:
                _LOGGER.debug(
                    "%s",
                    format_event(
                        "async_bulk_export_cancel_failed",
                        level="DEBUG",
                        table=schema.name,
                        export_id=export_id,
                        error_type=type(exc).__name__,
                    ),
                )
            raise

        return fetched

    async def upload_table(
        self,
        data_model: DataModel,
        table: TableRef | str,
        rows: Sequence[DataRow | Sequence[Any]],
        *,
        columns: Sequence[str] | None = None,
        scenario: ScenarioRef | None = None,
        batch_size: int | None = None,
        max_error_rows: int = 0,
    ) -> list[BulkOperationResult]:
        """Asynchronously upload rows via ``/integration/V1/bulk/upload``."""
        return await self._bulk_write(
            data_model=data_model,
            table=table,
            rows=rows,
            columns=columns,
            scenario=scenario,
            endpoint_url=self.bulk_upload_url,
            handle_key="UploadId",
            operation_name="upload",
            batch_size=batch_size,
            max_error_rows=max_error_rows,
        )

    async def delete_table_rows(
        self,
        data_model: DataModel,
        table: TableRef | str,
        rows: Sequence[DataRow | Sequence[Any]],
        *,
        columns: Sequence[str] | None = None,
        scenario: ScenarioRef | None = None,
        batch_size: int | None = None,
        max_error_rows: int = 0,
    ) -> list[BulkOperationResult]:
        """Asynchronously delete rows via ``/integration/V1/bulk/remove``."""
        return await self._bulk_write(
            data_model=data_model,
            table=table,
            rows=rows,
            columns=columns,
            scenario=scenario,
            endpoint_url=self.bulk_remove_url,
            handle_key="RemovalId",
            operation_name="delete",
            batch_size=batch_size,
            max_error_rows=max_error_rows,
        )

    async def _bulk_write(
        self,
        *,
        data_model: DataModel,
        table: TableRef | str,
        rows: Sequence[DataRow | Sequence[Any]],
        columns: Sequence[str] | None,
        scenario: ScenarioRef | None,
        endpoint_url: str,
        handle_key: str,
        operation_name: str,
        batch_size: int | None,
        max_error_rows: int,
    ) -> list[BulkOperationResult]:
        if batch_size is not None and batch_size < 1:
            raise MaestroDataError(f"batch_size must be >= 1, got {batch_size}")
        if max_error_rows < 0:
            raise MaestroDataError(f"max_error_rows must be >= 0, got {max_error_rows}")

        schema = data_model.get_table(table)
        resolved_cols = _resolve_table_columns(data_model, schema, columns)
        target_rows = [r if isinstance(r, DataRow) else DataRow(r, resolved_cols) for r in rows]
        if not target_rows:
            return []

        effective_batch = (
            batch_size
            if batch_size is not None
            else calc_optimal_page_size(resolved_cols, suggested=100_000)
        )
        target_scenario = scenario or self.default_scenario
        create_payload: dict[str, Any] = {
            "Scenario": target_scenario.to_api_dict(),
            "Table": schema.ref.to_api_dict(),
            "Fields": _qualify_fields(schema, resolved_cols),
            "Rows": [{"Values": r.to_list()} for r in target_rows[:effective_batch]],
        }
        create_resp = await self.post_json(endpoint_url, json_body=create_payload)
        raw_handle = create_resp.get(handle_key)
        if not isinstance(raw_handle, str):
            raise MaestroDataError(f"Bulk {operation_name} response missing string {handle_key!r}")
        handle_id = normalize_handle_id(raw_handle)

        try:
            for start in range(effective_batch, len(target_rows), effective_batch):
                chunk = target_rows[start : start + effective_batch]
                await self.post_json(
                    f"{endpoint_url}/{handle_id}",
                    json_body={"Rows": [{"Values": r.to_list()} for r in chunk]},
                )
            complete_resp = await self.post_json(f"{endpoint_url}/{handle_id}/complete")
        except BaseException:
            try:
                await self.request("DELETE", f"{endpoint_url}/{handle_id}")
            except Exception as exc:
                _LOGGER.debug(
                    "%s",
                    format_event(
                        "async_bulk_write_cancel_failed",
                        level="DEBUG",
                        table=schema.name,
                        operation=operation_name,
                        handle_id=handle_id,
                        error_type=type(exc).__name__,
                    ),
                )
            raise

        op_result = BulkOperationResult.from_api_dict(complete_resp)
        row_errors = _extract_bulk_errors(complete_resp)
        if op_result.status == "Failure" or op_result.errors > max_error_rows:
            raise MaestroDataError(
                f"Bulk {operation_name} on {schema.name} failed "
                f"(status={op_result.status!r}, errors={op_result.errors})",
                details={
                    "status": op_result.status,
                    "errors": op_result.errors,
                    "row_errors": row_errors,
                },
            )
        return [op_result]

    async def refresh_worksheet(
        self,
        workbook: WorkbookRef | str,
        worksheet_name: str,
        *,
        scenario: ScenarioRef | None = None,
        filter_ref: FilterRef | None = None,
        site_group: str = ALL_SITES,
        page_size: int = 5000,
        output_format: OutputFormat | None = None,
        workbook_scope: Scope = SCOPE_PUBLIC,
    ) -> list[WorksheetRow]:
        """Asynchronously export a single worksheet with sequential per-``queryId`` paging."""
        if page_size < 1:
            raise MaestroDataError(f"page_size must be >= 1, got {page_size}")
        wb_ref = (
            WorkbookRef(name=workbook, scope=workbook_scope)
            if isinstance(workbook, str)
            else workbook
        )
        target_scenario = scenario or self.default_scenario
        target_filter = filter_ref or ALL_PARTS_FILTER

        init_payload: dict[str, Any] = {
            "Scenario": target_scenario.to_api_dict(),
            "WorkbookParameters": {
                "Workbook": wb_ref.to_api_dict(),
                "WorksheetNames": [worksheet_name],
                "Filter": target_filter.to_api_dict(),
                "SiteGroup": site_group,
                "Variables": {},
            },
        }
        init_resp = await self.post_json(self.workbook_url, json_body=init_payload)
        worksheets = init_resp.get("Worksheets")
        if not isinstance(worksheets, list):
            raise MaestroDataError("Workbook export response missing 'Worksheets' list")
        meta = next(
            (w for w in worksheets if isinstance(w, Mapping) and w.get("Name") == worksheet_name),
            None,
        )
        if meta is None:
            raise MaestroDataError(
                f"Worksheet {worksheet_name!r} not returned by workbook {wb_ref.name!r}"
            )
        raw_cols = meta.get("Columns") or []
        columns = tuple(
            WorksheetColumn.from_api_dict(c) for c in raw_cols if isinstance(c, Mapping)
        )
        total_rows = meta.get("TotalRowCount")
        if isinstance(total_rows, bool) or not isinstance(total_rows, int) or total_rows < 0:
            raise MaestroDataError(f"Worksheet {worksheet_name!r} invalid TotalRowCount")
        if total_rows == 0:
            return []

        handle = meta.get("QueryHandle")
        raw_qid = handle.get("QueryID") if isinstance(handle, Mapping) else None
        if not isinstance(raw_qid, str) or not raw_qid.strip():
            raise MaestroDataError(f"Worksheet {worksheet_name!r} missing QueryHandle.QueryID")
        query_id = normalize_handle_id(raw_qid)

        rows_out: list[WorksheetRow] = []
        try:
            for start_row in range(0, total_rows, page_size):
                params: dict[str, str | int] = {
                    "queryId": query_id,
                    "workbookName": wb_ref.name,
                    "workbookScope": wb_ref.scope,
                    "worksheetName": worksheet_name,
                    "startRow": start_row,
                    "pageSize": page_size,
                }
                if output_format is not None:
                    params["outputFormat"] = output_format
                page_resp = await self.get_json(self.worksheet_url, params=params)
                raw_rows = page_resp.get("Rows")
                if not isinstance(raw_rows, list):
                    raise MaestroDataError(
                        f"Worksheet page missing 'Rows' list at startRow={start_row}"
                    )
                for entry in raw_rows:
                    if not isinstance(entry, Mapping) or not isinstance(entry.get("Values"), list):
                        raise MaestroDataError("Worksheet row missing 'Values' list")
                    rows_out.append(WorksheetRow(entry["Values"], columns))
        except BaseException:
            try:
                await self.request("DELETE", f"{self.worksheet_url}/{query_id}")
            except Exception as exc:
                _LOGGER.debug(
                    "%s",
                    format_event(
                        "async_worksheet_cancel_failed",
                        level="DEBUG",
                        workbook=wb_ref.name,
                        worksheet=worksheet_name,
                        query_id=query_id,
                        error_type=type(exc).__name__,
                    ),
                )
            raise

        return rows_out

    async def refresh_workbook(
        self,
        workbook: WorkbookRef | str,
        worksheet_names: Sequence[str],
        *,
        scenario: ScenarioRef | None = None,
        filter_ref: FilterRef | None = None,
        site_group: str = ALL_SITES,
        page_size: int = 5000,
        output_format: OutputFormat | None = None,
        workbook_scope: Scope = SCOPE_PUBLIC,
    ) -> dict[str, list[WorksheetRow]]:
        """Asynchronously refresh multiple worksheets concurrently (bounded by max_connections)."""
        sem = asyncio.Semaphore(self._config.max_connections)

        async def _refresh_one(ws_name: str) -> tuple[str, list[WorksheetRow]]:
            async with sem:
                data = await self.refresh_worksheet(
                    workbook,
                    ws_name,
                    scenario=scenario,
                    filter_ref=filter_ref,
                    site_group=site_group,
                    page_size=page_size,
                    output_format=output_format,
                    workbook_scope=workbook_scope,
                )
            return ws_name, data

        results = await asyncio.gather(*(_refresh_one(name) for name in worksheet_names))
        return dict(results)
