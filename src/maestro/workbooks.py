"""Kinaxis Maestro Workbook and Worksheet REST export, import, and cell models.

Aligned with Chapters 18 & 19 of the Kinaxis Maestro Web Services Guide:
- ``POST /integration/V1/data/workbook`` to initialize worksheet query handles
- ``GET  /integration/V1/data/worksheet`` with ``workbookScope`` & sequential per-handle paging
- ``DELETE /integration/V1/data/worksheet/{QueryId}`` to cancel open worksheet queries
- ``POST /integration/V1/data/workbook/import`` for explicit chunked worksheet imports
"""

from __future__ import annotations

import concurrent.futures
import csv
import datetime
import io
import json
import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, overload

from maestro.client import MaestroClient
from maestro.exceptions import MaestroConfigError, MaestroDataError
from maestro.logging_utils import format_event
from maestro.models import (
    ALL_PARTS_FILTER,
    ALL_SITES,
    SCOPE_PUBLIC,
    FilterRef,
    ScenarioRef,
    WorkbookRef,
    WorksheetImportResult,
    normalize_handle_id,
)
from maestro.scripts import run_script

_LOGGER = logging.getLogger("maestro.workbooks")
_LOGGER.addHandler(logging.NullHandler())

OutputFormat = Literal["Raw", "Worksheet"]

_ISO_DATE_RE = re.compile(r"\b(\d{4})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])\b")
_FUTURE_SENTINEL_DATE = datetime.date(2099, 12, 31)
_PAST_SENTINEL_DATE = datetime.date(1970, 1, 1)

DEFAULT_WORKSHEET_PAGE_SIZE = 5_000
DEFAULT_WORKSHEET_IMPORT_CHUNK = 50_000


@dataclass(frozen=True, slots=True)
class WorksheetColumn:
    """Immutable metadata for a column returned by a Maestro worksheet."""

    id: str
    header: str
    datatype: str
    is_editable: bool
    is_money: bool = False
    currency: str | None = None

    @classmethod
    def from_api_dict(cls, data: Mapping[str, Any]) -> WorksheetColumn:
        """Parse a Maestro ``Columns`` entry returned by ``/integration/V1/data/workbook``."""
        col_id = data.get("Id")
        if not isinstance(col_id, str) or not col_id:
            raise MaestroDataError(f"Worksheet column missing non-empty 'Id': {data!r}")
        header = str(data.get("Header") or col_id)
        datatype = str(data.get("DataType") or "String")
        is_editable = bool(data.get("IsEditable", False))
        is_money = bool(data.get("IsMoney", False))
        raw_currency = data.get("Currency")
        currency = str(raw_currency) if raw_currency is not None and str(raw_currency) else None
        return cls(
            id=col_id,
            header=header,
            datatype=datatype,
            is_editable=is_editable,
            is_money=is_money,
            currency=currency,
        )


def _stringify_value(value: Any) -> str:
    return "" if value is None else str(value)


class Cell:
    """Typed wrapper around a single worksheet cell with editability & date formatting."""

    def __init__(
        self,
        value: Any,
        datatype: str,
        column_id: str,
        header: str,
        is_editable: bool,
    ) -> None:
        self._is_editable = bool(is_editable)
        self._value = _stringify_value(value)
        self.datatype = str(datatype)
        self.column_id = str(column_id)
        self.header = str(header)

    @property
    def is_editable(self) -> bool:
        return self._is_editable

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, new_value: Any) -> None:
        if not self._is_editable:
            raise MaestroDataError(
                f"Cannot modify read-only cell for column {self.column_id!r} ({self.header!r})"
            )
        self._value = _stringify_value(new_value)

    def formatted_value(
        self,
        *,
        today: datetime.date | None = None,
        date_format: str = "%d-%m-%y",
    ) -> str:
        """Format cell values for Maestro worksheet upload rules (clock-injectable)."""
        if self.datatype != "Date":
            return self._value
        if self._value == "Undefined":
            return ""
        if self._value == "Future":
            return _FUTURE_SENTINEL_DATE.strftime(date_format)
        if self._value == "Past":
            return _PAST_SENTINEL_DATE.strftime(date_format)
        if self._value == "Today":
            ref_today = today or datetime.datetime.now(datetime.UTC).date()
            return ref_today.strftime(date_format)

        match = _ISO_DATE_RE.search(self._value)
        if match is not None:
            try:
                parsed = datetime.date(
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3)),
                )
            except ValueError:
                return self._value
            return parsed.strftime(date_format)
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __str__(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return (
            f"Cell(value={self._value!r}, datatype={self.datatype!r}, "
            f"column_id={self.column_id!r}, header={self.header!r}, "
            f"is_editable={self._is_editable!r})"
        )


class WorksheetRow:
    """Mutable in-memory row aligned with a :class:`Worksheet`'s columns."""

    def __init__(
        self,
        values: Iterable[Any],
        columns: Sequence[WorksheetColumn],
    ) -> None:
        cols = tuple(columns)
        vals = [_stringify_value(v) for v in values]
        if len(vals) != len(cols):
            raise MaestroDataError(
                f"Worksheet row length ({len(vals)}) does not match column count ({len(cols)})",
                details={"expected": len(cols), "actual": len(vals)},
            )
        self._columns = cols
        self._values = vals
        self._col_index = {col.id: idx for idx, col in enumerate(cols)}

    @property
    def columns(self) -> tuple[WorksheetColumn, ...]:
        return self._columns

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, WorksheetRow):
            return self._values == other._values and self._columns == other._columns
        if isinstance(other, list):
            return self._values == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"WorksheetRow({self._values!r})"

    @overload
    def __getitem__(self, key: int) -> str: ...

    @overload
    def __getitem__(self, key: slice) -> list[str]: ...

    @overload
    def __getitem__(self, key: str) -> str: ...

    def __getitem__(self, key: int | slice | str) -> str | list[str]:
        if isinstance(key, str):
            idx = self._col_index.get(key)
            if idx is None:
                raise KeyError(key)
            return self._values[idx]
        return self._values[key]

    def __setitem__(self, key: int | str, value: Any) -> None:
        if isinstance(key, str):
            idx = self._col_index.get(key)
            if idx is None:
                raise KeyError(key)
            self._values[idx] = _stringify_value(value)
        else:
            self._values[key] = _stringify_value(value)

    def __getattr__(self, name: str) -> str:
        idx = self._col_index.get(name)
        if idx is not None:
            return self._values[idx]
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def to_list(self) -> list[str]:
        return list(self._values)

    def to_dict(self) -> dict[str, str]:
        return {col.id: val for col, val in zip(self._columns, self._values, strict=True)}

    def cells(self) -> tuple[Cell, ...]:
        """Return typed :class:`Cell` wrappers for each column in this row."""
        return tuple(
            Cell(
                value=val,
                datatype=col.datatype,
                column_id=col.id,
                header=col.header,
                is_editable=col.is_editable,
            )
            for col, val in zip(self._columns, self._values, strict=True)
        )


class Worksheet:
    """Typed client for a single Kinaxis Maestro worksheet (export, import, cancel)."""

    def __init__(
        self,
        client: MaestroClient,
        workbook: WorkbookRef | str,
        name: str,
        *,
        scenario: ScenarioRef | None = None,
        site_group: str = ALL_SITES,
        filter_ref: FilterRef | None = ALL_PARTS_FILTER,
        filter_expression: str | None = None,
        variable_values: Mapping[str, Any] | None = None,
        refresh: bool = False,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise MaestroDataError("Worksheet name must be a non-empty string")
        self._client = client
        self._workbook = WorkbookRef(name=workbook) if isinstance(workbook, str) else workbook
        self._name = name
        self._scenario = scenario or client.default_scenario
        self._site_group = str(site_group) if site_group else ALL_SITES
        self._filter_ref = filter_ref
        self._filter_expression = filter_expression
        self._variable_values: dict[str, Any] | None = (
            dict(variable_values) if variable_values is not None else None
        )

        self._columns: tuple[WorksheetColumn, ...] = ()
        self._rows: list[WorksheetRow] = []
        self._total_row_count = 0
        self._last_import_results: list[WorksheetImportResult] = []

        if refresh:
            self.refresh()

    @property
    def client(self) -> MaestroClient:
        return self._client

    @property
    def workbook(self) -> WorkbookRef:
        return self._workbook

    @property
    def name(self) -> str:
        return self._name

    @property
    def scenario(self) -> ScenarioRef:
        return self._scenario

    @scenario.setter
    def scenario(self, new_scenario: ScenarioRef) -> None:
        self._scenario = new_scenario

    @property
    def site_group(self) -> str:
        return self._site_group

    @site_group.setter
    def site_group(self, new_site_group: str) -> None:
        self._site_group = str(new_site_group)

    @property
    def filter_ref(self) -> FilterRef | None:
        return self._filter_ref

    @filter_ref.setter
    def filter_ref(self, new_filter: FilterRef | None) -> None:
        self._filter_ref = new_filter

    @property
    def filter_expression(self) -> str | None:
        return self._filter_expression

    @filter_expression.setter
    def filter_expression(self, expr: str | None) -> None:
        self._filter_expression = expr

    @property
    def variable_values(self) -> dict[str, Any] | None:
        return dict(self._variable_values) if self._variable_values is not None else None

    @variable_values.setter
    def variable_values(self, values: Mapping[str, Any] | None) -> None:
        self._variable_values = dict(values) if values is not None else None

    @property
    def columns(self) -> tuple[WorksheetColumn, ...]:
        return self._columns

    @property
    def rows(self) -> tuple[WorksheetRow, ...]:
        return tuple(self._rows)

    @property
    def total_row_count(self) -> int:
        return self._total_row_count

    @property
    def last_import_results(self) -> tuple[WorksheetImportResult, ...]:
        return tuple(self._last_import_results)

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return len(self._rows) > 0

    def __iter__(self) -> Iterator[WorksheetRow]:
        return iter(self._rows)

    @overload
    def __getitem__(self, position: int) -> WorksheetRow: ...

    @overload
    def __getitem__(self, position: slice) -> list[WorksheetRow]: ...

    def __getitem__(self, position: int | slice) -> WorksheetRow | list[WorksheetRow]:
        return self._rows[position]

    def __setitem__(self, index: int, value: WorksheetRow | Sequence[Any]) -> None:
        self._rows[index] = self._coerce_row(value)

    def __delitem__(self, index: int) -> None:
        del self._rows[index]
        self._total_row_count = len(self._rows)

    def __repr__(self) -> str:
        return (
            f"Worksheet(workbook={self._workbook.name!r}, name={self._name!r}, "
            f"site_group={self._site_group!r}, rows={len(self._rows)})"
        )

    def _coerce_row(self, row: WorksheetRow | Sequence[Any]) -> WorksheetRow:
        if isinstance(row, WorksheetRow):
            if self._columns and row.columns != self._columns:
                raise MaestroDataError("WorksheetRow columns do not match Worksheet columns")
            return row
        if not self._columns:
            raise MaestroDataError(
                "Worksheet has no column schema yet; call refresh() before appending local rows"
            )
        return WorksheetRow(row, self._columns)

    def append(self, row: WorksheetRow | Sequence[Any]) -> WorksheetRow:
        """Append a row in memory (does not import until :meth:`upload`)."""
        coerced = self._coerce_row(row)
        self._rows.append(coerced)
        self._total_row_count = len(self._rows)
        return coerced

    def extend(self, rows: Iterable[WorksheetRow | Sequence[Any]]) -> None:
        """Extend the worksheet with rows in memory (does not import until :meth:`upload`)."""
        coerced = [self._coerce_row(r) for r in rows]
        self._rows.extend(coerced)
        self._total_row_count = len(self._rows)

    def _build_workbook_parameters(self) -> dict[str, Any]:
        params: dict[str, Any] = {
            "Workbook": self._workbook.to_api_dict(),
            "SiteGroup": self._site_group,
            "WorksheetNames": [self._name],
        }
        if self._filter_ref is not None:
            params["Filter"] = self._filter_ref.to_api_dict()
        if self._filter_expression is not None:
            params["FilterExpression"] = self._filter_expression
        if self._variable_values is not None:
            params["VariableValues"] = dict(self._variable_values)
        return params

    def refresh(
        self,
        *,
        page_size: int = DEFAULT_WORKSHEET_PAGE_SIZE,
        output_format: OutputFormat | None = None,
    ) -> list[WorksheetRow]:
        """Fetch all rows sequentially from Maestro ``/integration/V1/data/workbook|worksheet``."""
        if page_size < 1:
            raise MaestroDataError(f"page_size must be >= 1, got {page_size}")

        init_payload: dict[str, Any] = {
            "Scenario": self._scenario.to_api_dict(),
            "WorkbookParameters": self._build_workbook_parameters(),
        }
        init_resp = self._client.post_json(self._client.workbook_url, json_body=init_payload)

        worksheets = init_resp.get("Worksheets")
        if not isinstance(worksheets, list):
            raise MaestroDataError(
                f"Workbook {self._workbook.name!r} response missing 'Worksheets' list"
            )

        target_ws: Mapping[str, Any] | None = None
        for entry in worksheets:
            if isinstance(entry, Mapping) and entry.get("Name") == self._name:
                target_ws = entry
                break
        if target_ws is None:
            raise MaestroDataError(
                f"Worksheet {self._name!r} not found in workbook {self._workbook.name!r} response"
            )

        raw_cols = target_ws.get("Columns")
        if isinstance(raw_cols, list):
            self._columns = tuple(
                WorksheetColumn.from_api_dict(c) for c in raw_cols if isinstance(c, Mapping)
            )
        else:
            self._columns = ()

        raw_total = target_ws.get("TotalRowCount")
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise MaestroDataError(
                f"Worksheet {self._name!r} returned invalid TotalRowCount: {raw_total!r}"
            )

        self._rows.clear()
        self._total_row_count = raw_total
        if raw_total == 0:
            return []

        query_handle = target_ws.get("QueryHandle")
        raw_query_id = query_handle.get("QueryID") if isinstance(query_handle, Mapping) else None
        if not isinstance(raw_query_id, str):
            raise MaestroDataError(f"Worksheet {self._name!r} response missing QueryHandle.QueryID")
        query_id = normalize_handle_id(raw_query_id)

        # Per Maestro Web Services Guide p.235 and live verification (#20), pages
        # on a single worksheet queryId must be fetched strictly sequentially.
        fetched: list[WorksheetRow] = []
        try:
            for start_row in range(0, raw_total, page_size):
                query_params: dict[str, str | int] = {
                    "queryId": query_id,
                    "workbookName": self._workbook.name,
                    "workbookScope": self._workbook.scope,
                    "worksheetName": self._name,
                    "startRow": start_row,
                    "pageSize": page_size,
                }
                if output_format is not None:
                    query_params["outputFormat"] = output_format

                page_resp = self._client.get_json(self._client.worksheet_url, params=query_params)
                raw_rows = page_resp.get("Rows")
                if not isinstance(raw_rows, list):
                    raise MaestroDataError(
                        f"Worksheet {self._name!r} page missing 'Rows' list at startRow={start_row}"
                    )
                for rec in raw_rows:
                    if not isinstance(rec, Mapping) or not isinstance(rec.get("Values"), list):
                        raise MaestroDataError(f"Malformed row in worksheet {self._name!r}")
                    fetched.append(WorksheetRow(rec["Values"], self._columns))
        except BaseException:
            self._try_cancel_query(query_id)
            raise

        self._rows = fetched
        return list(self._rows)

    def cancel_query(self, query_id: str) -> None:
        """Cancel an active worksheet query via ``DELETE /integration/V1/data/worksheet/{id}``."""
        normalized = normalize_handle_id(query_id)
        self._client.request("DELETE", f"{self._client.worksheet_url}/{normalized}")

    def _try_cancel_query(self, query_id: str) -> None:
        try:
            self.cancel_query(query_id)
        except Exception as exc:
            _LOGGER.debug(
                "%s",
                format_event(
                    "worksheet_query_cancel_failed",
                    level="DEBUG",
                    workbook=self._workbook.name,
                    worksheet=self._name,
                    query_id=query_id,
                    error_type=type(exc).__name__,
                ),
            )

    def upload(
        self,
        rows: Sequence[WorksheetRow | Sequence[Any]] | None = None,
        *,
        chunk_size: int = DEFAULT_WORKSHEET_IMPORT_CHUNK,
        max_error_rows: int = 0,
        preserve_data_origin: bool | None = None,
        columns_spec: Sequence[Mapping[str, Any]] | None = None,
    ) -> list[WorksheetImportResult]:
        """Explicitly import rows via ``POST /integration/V1/data/workbook/import``."""
        if chunk_size < 1:
            raise MaestroDataError(f"chunk_size must be >= 1, got {chunk_size}")
        if max_error_rows < 0:
            raise MaestroDataError(f"max_error_rows must be >= 0, got {max_error_rows}")

        raw_target: Sequence[WorksheetRow | Sequence[Any]] = self._rows if rows is None else rows
        if not raw_target:
            return []

        serialized_rows: list[list[str]] = []
        for item in raw_target:
            if isinstance(item, WorksheetRow):
                if self._columns and item.columns != self._columns:
                    raise MaestroDataError("WorksheetRow columns do not match Worksheet columns")
                serialized_rows.append(item.to_list())
            else:
                vals = [_stringify_value(v) for v in item]
                if self._columns and len(vals) != len(self._columns):
                    raise MaestroDataError(
                        f"Import row length ({len(vals)}) does not match worksheet column count "
                        f"({len(self._columns)})"
                    )
                serialized_rows.append(vals)

        results: list[WorksheetImportResult] = []
        wb_params = self._build_workbook_parameters()
        for start in range(0, len(serialized_rows), chunk_size):
            chunk = serialized_rows[start : start + chunk_size]
            payload: dict[str, Any] = {
                "Scenario": self._scenario.to_api_dict(),
                "WorkbookParameters": wb_params,
                "Rows": [{"Values": row_vals} for row_vals in chunk],
            }
            if preserve_data_origin is not None:
                payload["PreserveDataOrigin"] = preserve_data_origin
            if columns_spec is not None:
                payload["Columns"] = [dict(c) for c in columns_spec]

            resp = self._client.post_json(self._client.workbook_import_url, json_body=payload)
            result = WorksheetImportResult.from_api_dict(resp)
            if not result.success:
                raise MaestroDataError(
                    f"Worksheet import into {self._workbook.name}::{self._name} failed "
                    f"(error_count={result.error_count})",
                    details={"errors": list(result.errors)},
                )
            if result.error_count > max_error_rows:
                raise MaestroDataError(
                    f"Worksheet import into {self._workbook.name}::{self._name} reported "
                    f"{result.error_count} error row(s) (max_error_rows={max_error_rows})",
                    details={"errors": list(result.errors)},
                )
            results.append(result)

        self._last_import_results = results
        return results


class Workbook:
    """Orchestrates multiple Maestro :class:`Worksheet` instances under one workbook."""

    def __init__(
        self,
        client: MaestroClient,
        workbook: WorkbookRef | str,
        *,
        worksheet_names: Sequence[str] | None = None,
        scenario: ScenarioRef | None = None,
        site_group: str = ALL_SITES,
        filter_ref: FilterRef | None = ALL_PARTS_FILTER,
        filter_expression: str | None = None,
        variable_values: Mapping[str, Any] | None = None,
        refresh: bool = False,
    ) -> None:
        self._client = client
        self._workbook = WorkbookRef(name=workbook) if isinstance(workbook, str) else workbook
        self._scenario = scenario or client.default_scenario
        self._site_group = str(site_group) if site_group else ALL_SITES
        self._filter_ref = filter_ref
        self._filter_expression = filter_expression

        if variable_values is not None:
            self._variable_values: dict[str, Any] | None = dict(variable_values)
        elif client.config.variables_script:
            self._variable_values = self._discover_variables(client.config.variables_script)
        else:
            self._variable_values = None

        resolved_names: list[str]
        if worksheet_names is not None:
            resolved_names = [str(n) for n in worksheet_names]
            if not resolved_names:
                raise MaestroConfigError("worksheet_names must not be empty")
        elif client.config.worksheets_script:
            resolved_names = self._discover_worksheets(client.config.worksheets_script)
        else:
            raise MaestroConfigError(
                "worksheet_names must be provided when MaestroConfig.worksheets_script is not set"
            )

        seen_names: set[str] = set()
        duplicates: list[str] = []
        for ws_name in resolved_names:
            if ws_name in seen_names:
                duplicates.append(ws_name)
            else:
                seen_names.add(ws_name)
        if duplicates:
            raise MaestroConfigError(f"Duplicate worksheet names are not allowed: {duplicates}")

        self._worksheets: list[Worksheet] = [
            Worksheet(
                client=self._client,
                workbook=self._workbook,
                name=ws_name,
                scenario=self._scenario,
                site_group=self._site_group,
                filter_ref=self._filter_ref,
                filter_expression=self._filter_expression,
                variable_values=self._variable_values,
                refresh=False,
            )
            for ws_name in resolved_names
        ]
        self._worksheet_index: dict[str, Worksheet] = {ws.name: ws for ws in self._worksheets}

        if refresh:
            self.refresh()

    def _discover_worksheets(self, script_name: str) -> list[str]:
        result = run_script(
            self._client,
            script_name,
            scope=SCOPE_PUBLIC,
            parameters={
                "SharedWorkbookName": self._workbook.name,
                "IsIncludeHiddenWorksheet": False,
                "loggingLevel": "2",
            },
        )
        raw = str(result.value or "").strip()
        if not raw:
            raise MaestroDataError(
                f"Helper script {script_name!r} returned no worksheet names for "
                f"{self._workbook.name!r}"
            )
        cleaned: list[str] = []
        for row in csv.reader(io.StringIO(raw), skipinitialspace=True):
            for part in row:
                name = part.strip()
                if len(name) >= 2 and name[0] == name[-1] == "'":
                    name = name[1:-1].strip()
                if name:
                    cleaned.append(name)
        if not cleaned:
            raise MaestroDataError(
                f"Helper script {script_name!r} returned empty worksheet list for "
                f"{self._workbook.name!r}"
            )
        return cleaned

    def _discover_variables(self, script_name: str) -> dict[str, Any]:
        result = run_script(
            self._client,
            script_name,
            scope=SCOPE_PUBLIC,
            parameters={
                "SharedWorkbookName": self._workbook.name,
                "IsIncludeHiddenWorksheet": False,
                "loggingLevel": "2",
            },
        )
        raw = str(result.value or "").strip()
        if not raw:
            return {}
        try:
            parsed: Any = json.loads(raw) if raw.startswith("[") else json.loads(f"[{raw}]")
        except ValueError as exc:
            raise MaestroDataError(
                f"Helper script {script_name!r} returned invalid variable JSON for "
                f"{self._workbook.name!r}"
            ) from exc
        variables: dict[str, Any] = {}
        if isinstance(parsed, list):
            for entry in parsed:
                if isinstance(entry, Mapping) and "name" in entry:
                    variables[str(entry["name"])] = entry.get("defaultValue")
        return variables

    @property
    def workbook(self) -> WorkbookRef:
        return self._workbook

    @property
    def name(self) -> str:
        return self._workbook.name

    @property
    def worksheets(self) -> tuple[Worksheet, ...]:
        return tuple(self._worksheets)

    @property
    def variable_values(self) -> dict[str, Any] | None:
        return dict(self._variable_values) if self._variable_values is not None else None

    @property
    def scenario(self) -> ScenarioRef:
        return self._scenario

    @scenario.setter
    def scenario(self, new_scenario: ScenarioRef) -> None:
        self._scenario = new_scenario
        for ws in self._worksheets:
            ws.scenario = new_scenario

    @property
    def site_group(self) -> str:
        return self._site_group

    @site_group.setter
    def site_group(self, new_site_group: str) -> None:
        self._site_group = str(new_site_group)
        for ws in self._worksheets:
            ws.site_group = self._site_group

    @property
    def filter_ref(self) -> FilterRef | None:
        return self._filter_ref

    @filter_ref.setter
    def filter_ref(self, new_filter: FilterRef | None) -> None:
        self._filter_ref = new_filter
        for ws in self._worksheets:
            ws.filter_ref = new_filter

    def __len__(self) -> int:
        return len(self._worksheets)

    def __iter__(self) -> Iterator[Worksheet]:
        return iter(self._worksheets)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, str):
            return item in self._worksheet_index
        return item in self._worksheets

    @overload
    def __getitem__(self, key: int) -> Worksheet: ...

    @overload
    def __getitem__(self, key: str) -> Worksheet: ...

    def __getitem__(self, key: int | str) -> Worksheet:
        if isinstance(key, str):
            ws = self._worksheet_index.get(key)
            if ws is None:
                raise KeyError(key)
            return ws
        return self._worksheets[key]

    def __getattr__(self, name: str) -> Worksheet:
        ws = self._worksheet_index.get(name) or self._worksheet_index.get(name.replace("_", " "))
        if ws is not None:
            return ws
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __repr__(self) -> str:
        names = [ws.name for ws in self._worksheets]
        return f"Workbook(name={self._workbook.name!r}, worksheets={names!r})"

    def refresh(
        self,
        *,
        page_size: int = DEFAULT_WORKSHEET_PAGE_SIZE,
        output_format: OutputFormat | None = None,
    ) -> dict[str, list[WorksheetRow]]:
        """Refresh all child worksheets (parallelizing across distinct worksheet handles)."""
        if len(self._worksheets) == 1 or self._client.max_connections == 1:
            return {
                ws.name: ws.refresh(page_size=page_size, output_format=output_format)
                for ws in self._worksheets
            }

        workers = max(1, min(self._client.max_connections, len(self._worksheets)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                ws.name: pool.submit(
                    ws.refresh,
                    page_size=page_size,
                    output_format=output_format,
                )
                for ws in self._worksheets
            }
            return {ws.name: futures[ws.name].result() for ws in self._worksheets}
