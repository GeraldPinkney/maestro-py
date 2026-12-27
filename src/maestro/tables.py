"""Kinaxis Maestro DataTable bulk export, upload, and delete operations."""

from __future__ import annotations

import concurrent.futures
import logging
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from typing import Any, overload

from maestro.client import MaestroClient
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import MaestroDataError
from maestro.logging_utils import format_event
from maestro.models import BulkOperationResult, ScenarioRef, TableRef, normalize_handle_id

_LOGGER = logging.getLogger("maestro.tables")
_LOGGER.addHandler(logging.NullHandler())

_DATATYPE_PAGE_PENALTY: dict[str, int] = {
    "String": 90,
    "Blob": 120,
    "Note": 120,
    "DateTime": 75,
    "Date": 50,
    "Time": 50,
    "Money": 45,
    "Quantity": 45,
    "QuantitySingle": 45,
    "Integer": 45,
    "Boolean": 15,
    "Enum": 5,
}
_DEFAULT_DATATYPE_PENALTY = 50


def calc_optimal_page_size(
    columns: Sequence[ColumnSchema],
    suggested: int = 500_000,
    *,
    minimum: int = 5_000,
) -> int:
    """Estimate a safe bulk export/upload page size from column datatypes."""
    if suggested < 1:
        raise MaestroDataError(f"suggested page size must be >= 1, got {suggested}")
    if minimum < 1:
        raise MaestroDataError(f"minimum page size must be >= 1, got {minimum}")
    if suggested < minimum:
        return suggested

    factor = 1000
    for col in columns:
        factor -= _DATATYPE_PAGE_PENALTY.get(col.datatype, _DEFAULT_DATATYPE_PENALTY)

    if factor < 1:
        return minimum
    return max(minimum, round(suggested * (factor / 1000.0)))


def _stringify_value(value: Any) -> str:
    return "" if value is None else str(value)


def _normalize_optional_code(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _split_escaped_delimited_row(raw_line: str, delimiter: str = "\t") -> list[str]:
    """Split a Maestro bulk-export row, unescaping ``\\<delimiter>`` sequences.

    Per Chapter 25 of the Maestro Web Services Guide, literal occurrences of
    ``delimiter`` inside field values are escaped with a leading backslash.
    Ordinary backslashes (such as Windows or UNC paths) are preserved intact.
    """
    if raw_line.endswith("\r\n"):
        line = raw_line[:-2]
    elif raw_line.endswith("\n"):
        line = raw_line[:-1]
    else:
        line = raw_line

    escaped = "\\" + delimiter
    if escaped not in line:
        return line.split(delimiter)

    fields: list[str] = []
    buf: list[str] = []
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if ch == "\\" and i + 1 < length and line[i + 1] == delimiter:
            buf.append(delimiter)
            i += 2
            continue
        if ch == delimiter:
            fields.append("".join(buf))
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    fields.append("".join(buf))
    return fields


class DataRow:
    """Mutable in-memory row aligned with a :class:`DataTable`'s column schema.

    Mutations stay strictly local and never trigger implicit HTTP requests.
    """

    def __init__(
        self,
        values: Iterable[Any],
        columns: Sequence[ColumnSchema],
    ) -> None:
        cols = tuple(columns)
        vals = [_stringify_value(v) for v in values]
        if len(vals) != len(cols):
            raise MaestroDataError(
                f"Row value count ({len(vals)}) does not match column count ({len(cols)})",
                details={"expected": len(cols), "actual": len(vals)},
            )
        self._columns = cols
        self._values = vals
        self._col_index = {col.name: idx for idx, col in enumerate(cols)}

    @property
    def columns(self) -> tuple[ColumnSchema, ...]:
        return self._columns

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, DataRow):
            return self._values == other._values and self._columns == other._columns
        if isinstance(other, list):
            return self._values == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"DataRow({self._values!r})"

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
        if idx is None:
            idx = self._col_index.get(name.replace("_", "."))
        if idx is not None:
            return self._values[idx]
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def to_list(self) -> list[str]:
        """Return a shallow copy of the row values as a list of strings."""
        return list(self._values)

    def to_dict(self) -> dict[str, str]:
        """Return a ``{column_name: value}`` dictionary."""
        return {col.name: val for col, val in zip(self._columns, self._values, strict=True)}

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        columns: Sequence[ColumnSchema],
    ) -> DataRow:
        """Build a :class:`DataRow` from a mapping containing every column name."""
        cols = tuple(columns)
        missing = [col.name for col in cols if col.name not in data]
        if missing:
            raise MaestroDataError(
                f"Row dictionary missing required columns: {missing}",
                details={"missing": missing},
            )
        return cls([data[col.name] for col in cols], cols)


class DataTable:
    """Typed client for Kinaxis Maestro Bulk Export, Upload, and Remove APIs.

    All in-memory mutations stay local until :meth:`upload` or :meth:`delete` is
    explicitly called.
    """

    def __init__(
        self,
        client: MaestroClient,
        data_model: DataModel,
        table: TableRef | str,
        *,
        columns: Sequence[str] | None = None,
        table_filter: str = "",
        scenario: ScenarioRef | None = None,
        currency: str | None = None,
        unit_of_measure: str | None = None,
        refresh: bool = False,
    ) -> None:
        self._client = client
        self._data_model = data_model
        self._schema: TableSchema = data_model.get_table(table)
        self._scenario: ScenarioRef = scenario or client.default_scenario
        self._filter = str(table_filter)
        self._currency = _normalize_optional_code(currency)
        self._unit_of_measure = _normalize_optional_code(unit_of_measure)
        self._columns = self._resolve_columns(columns)

        self._rows: list[DataRow] = []
        self._total_row_count = 0
        self._refresh_count = 0

        if refresh:
            self.refresh()

    def _resolve_columns(self, requested: Sequence[str] | None) -> tuple[ColumnSchema, ...]:
        resolved: list[ColumnSchema] = []
        seen_names: set[str] = set()

        def _append_unique(col: ColumnSchema) -> None:
            if col.name not in seen_names:
                seen_names.add(col.name)
                resolved.append(col)

        if requested is None:
            for col in self._schema.fields:
                if col.datatype == "CompoundVector":
                    continue
                if col.is_reference and not col.is_key:
                    continue
                if col.is_reference and col.is_key:
                    for exploded in self._data_model.explode_reference_field(self._schema.ref, col):
                        _append_unique(exploded)
                else:
                    _append_unique(col)
        else:
            for field_path in requested:
                col = self._data_model.get_field(self._schema.ref, field_path)
                if col.datatype == "CompoundVector":
                    continue
                if col.is_reference and col.is_key:
                    for exploded in self._data_model.explode_reference_field(self._schema.ref, col):
                        _append_unique(exploded)
                else:
                    _append_unique(col)

        if not resolved:
            raise MaestroDataError(f"No exportable columns resolved for table {self._schema.name}")
        return tuple(resolved)

    @property
    def client(self) -> MaestroClient:
        return self._client

    @property
    def schema(self) -> TableSchema:
        return self._schema

    @property
    def ref(self) -> TableRef:
        return self._schema.ref

    @property
    def name(self) -> str:
        return self._schema.name

    @property
    def columns(self) -> tuple[ColumnSchema, ...]:
        return self._columns

    @property
    def scenario(self) -> ScenarioRef:
        return self._scenario

    @scenario.setter
    def scenario(self, new_scenario: ScenarioRef) -> None:
        self._scenario = new_scenario

    @property
    def table_filter(self) -> str:
        return self._filter

    @table_filter.setter
    def table_filter(self, new_filter: str) -> None:
        self._filter = str(new_filter)

    @property
    def currency(self) -> str | None:
        return self._currency

    @currency.setter
    def currency(self, value: str | None) -> None:
        self._currency = _normalize_optional_code(value)

    @property
    def unit_of_measure(self) -> str | None:
        return self._unit_of_measure

    @unit_of_measure.setter
    def unit_of_measure(self, value: str | None) -> None:
        self._unit_of_measure = _normalize_optional_code(value)

    @property
    def rows(self) -> tuple[DataRow, ...]:
        return tuple(self._rows)

    @property
    def total_row_count(self) -> int:
        return self._total_row_count

    @property
    def refresh_count(self) -> int:
        return self._refresh_count

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return len(self._rows) > 0

    def __iter__(self) -> Iterator[DataRow]:
        return iter(self._rows)

    @overload
    def __getitem__(self, position: int) -> DataRow: ...

    @overload
    def __getitem__(self, position: slice) -> list[DataRow]: ...

    def __getitem__(self, position: int | slice) -> DataRow | list[DataRow]:
        return self._rows[position]

    def __setitem__(self, index: int, value: DataRow | Sequence[Any]) -> None:
        self._rows[index] = self._coerce_row(value)

    def __delitem__(self, index: int) -> None:
        del self._rows[index]
        self._total_row_count = len(self._rows)

    def __repr__(self) -> str:
        col_names = [c.name for c in self._columns]
        return (
            f"DataTable(table={self.name!r}, columns={col_names!r}, "
            f"filter={self._filter!r}, rows={len(self._rows)})"
        )

    def _coerce_row(self, row: DataRow | Sequence[Any]) -> DataRow:
        if isinstance(row, DataRow):
            if row.columns != self._columns:
                raise MaestroDataError(
                    f"DataRow columns {[c.name for c in row.columns]} do not match "
                    f"DataTable columns {[c.name for c in self._columns]}"
                )
            return row
        return DataRow(row, self._columns)

    def append(self, row: DataRow | Sequence[Any]) -> DataRow:
        """Append a single row in memory (does not upload until :meth:`upload`)."""
        coerced = self._coerce_row(row)
        self._rows.append(coerced)
        self._total_row_count = len(self._rows)
        return coerced

    def extend(self, rows: Iterable[DataRow | Sequence[Any]]) -> None:
        """Extend the table with rows in memory (does not upload until :meth:`upload`)."""
        coerced = [self._coerce_row(r) for r in rows]
        self._rows.extend(coerced)
        self._total_row_count = len(self._rows)

    def _qualified_fields(self) -> list[str]:
        table_ns = self._schema.ref.namespace
        qualified: list[str] = []
        for col in self._columns:
            field_ns = col.field_namespace or table_ns
            if field_ns == table_ns:
                qualified.append(col.name)
            else:
                qualified.append(f"{field_ns}::{col.name}")
        return qualified

    # --- Bulk Export --------------------------------------------------------------

    def _build_export_payload(
        self,
        *,
        currency: str | None = None,
        unit_of_measure: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "Scenario": self._scenario.to_api_dict(),
            "Table": self._schema.ref.to_api_dict(),
            "Fields": self._qualified_fields(),
            "Filter": self._filter,
        }
        effective_currency = (
            _normalize_optional_code(currency) if currency is not None else self._currency
        )
        effective_uom = (
            _normalize_optional_code(unit_of_measure)
            if unit_of_measure is not None
            else self._unit_of_measure
        )
        if effective_currency is not None:
            payload["Currency"] = effective_currency
        if effective_uom is not None:
            payload["UnitOfMeasure"] = effective_uom
        return payload

    def _parse_export_rows(self, raw_rows: Any, *, context: str) -> list[DataRow]:
        if not isinstance(raw_rows, list):
            raise MaestroDataError(f"Bulk export response missing 'Rows' list ({context})")
        parsed: list[DataRow] = []
        for raw_line in raw_rows:
            if not isinstance(raw_line, str):
                raise MaestroDataError(
                    f"Expected tab-delimited string row, got {type(raw_line).__name__}"
                )
            values = _split_escaped_delimited_row(raw_line, "\t")
            parsed.append(DataRow(values, self._columns))
        return parsed

    def _fetch_export_page(
        self,
        export_id: str,
        *,
        start_row: int,
        page_size: int,
        finish_export: bool,
    ) -> list[DataRow]:
        page_resp = self._client.get_json(
            f"{self._client.bulk_export_url}/{export_id}",
            params={
                "startRow": start_row,
                "pageSize": page_size,
                "delimiter": "\t",
                "finishExport": "true" if finish_export else "false",
            },
        )
        return self._parse_export_rows(page_resp.get("Rows"), context=f"startRow={start_row}")

    def export_page(
        self,
        *,
        page_size: int,
        start_row: int = 0,
        currency: str | None = None,
        unit_of_measure: str | None = None,
    ) -> list[DataRow]:
        """Fetch a single small slice in one ``POST /integration/V1/bulk/export`` call.

        Sets ``FinishExport: true`` so Maestro closes the export handle immediately
        without requiring follow-up ``GET`` or ``DELETE`` requests.
        """
        if page_size < 1 or page_size > 500_000:
            raise MaestroDataError(f"page_size must be between 1 and 500000, got {page_size}")
        if start_row < 0:
            raise MaestroDataError(f"start_row must be >= 0, got {start_row}")

        payload = self._build_export_payload(currency=currency, unit_of_measure=unit_of_measure)
        payload["PageSize"] = page_size
        payload["StartRow"] = start_row
        payload["Delimiter"] = "\t"
        payload["FinishExport"] = True

        resp = self._client.post_json(self._client.bulk_export_url, json_body=payload)
        raw_total = resp.get("TotalRows")
        if raw_total == 0 and resp.get("Rows") is None:
            return []
        return self._parse_export_rows(resp.get("Rows"), context=f"inline startRow={start_row}")

    def iter_pages(
        self,
        *,
        page_size: int | None = None,
        currency: str | None = None,
        unit_of_measure: str | None = None,
    ) -> Generator[list[DataRow], None, None]:
        """Stream matching rows page by page without materializing the full table in memory.

        Sends ``finishExport=true`` on the final page and cancels the server export handle
        via ``DELETE`` if iteration exits early (e.g. ``break`` / ``close()``) or fails.
        """
        if page_size is not None and page_size < 1:
            raise MaestroDataError(f"page_size must be >= 1, got {page_size}")

        init_payload = self._build_export_payload(
            currency=currency,
            unit_of_measure=unit_of_measure,
        )
        init_resp = self._client.post_json(self._client.bulk_export_url, json_body=init_payload)

        raw_total = init_resp.get("TotalRows")
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise MaestroDataError(f"Bulk export returned invalid TotalRows: {raw_total!r}")

        if raw_total == 0:
            return

        raw_export_id = init_resp.get("ExportId")
        if not isinstance(raw_export_id, str):
            raise MaestroDataError("Bulk export response missing string 'ExportId'")
        export_id = normalize_handle_id(raw_export_id)

        effective_page_size = (
            page_size if page_size is not None else calc_optimal_page_size(self._columns)
        )
        offsets = list(range(0, raw_total, effective_page_size))
        finished = False
        try:
            for idx, start_row in enumerate(offsets):
                is_last = idx == len(offsets) - 1
                page_rows = self._fetch_export_page(
                    export_id,
                    start_row=start_row,
                    page_size=effective_page_size,
                    finish_export=is_last,
                )
                if is_last:
                    finished = True
                yield page_rows
        finally:
            if not finished:
                self._try_cancel_export(export_id)

    def iter_rows(
        self,
        *,
        page_size: int | None = None,
        currency: str | None = None,
        unit_of_measure: str | None = None,
    ) -> Generator[DataRow, None, None]:
        """Stream matching :class:`DataRow` instances lazily with guaranteed handle cleanup."""
        pages = self.iter_pages(
            page_size=page_size,
            currency=currency,
            unit_of_measure=unit_of_measure,
        )
        try:
            for page in pages:
                yield from page
        finally:
            pages.close()

    def refresh(
        self,
        *,
        page_size: int | None = None,
        currency: str | None = None,
        unit_of_measure: str | None = None,
    ) -> list[DataRow]:
        """Fetch all matching rows via ``POST/GET /integration/V1/bulk/export``."""
        if page_size is not None and page_size < 1:
            raise MaestroDataError(f"page_size must be >= 1, got {page_size}")

        init_payload = self._build_export_payload(
            currency=currency,
            unit_of_measure=unit_of_measure,
        )
        init_resp = self._client.post_json(self._client.bulk_export_url, json_body=init_payload)

        raw_total = init_resp.get("TotalRows")
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise MaestroDataError(f"Bulk export returned invalid TotalRows: {raw_total!r}")

        self._rows.clear()
        self._total_row_count = raw_total
        self._refresh_count += 1

        # Maestro auto-closes the export handle immediately when TotalRows == 0.
        if raw_total == 0:
            return []

        raw_export_id = init_resp.get("ExportId")
        if not isinstance(raw_export_id, str):
            raise MaestroDataError("Bulk export response missing string 'ExportId'")
        export_id = normalize_handle_id(raw_export_id)

        effective_page_size = (
            page_size if page_size is not None else calc_optimal_page_size(self._columns)
        )
        offsets = list(range(0, raw_total, effective_page_size))

        fetched: list[DataRow] = []
        try:
            if len(offsets) == 1:
                fetched.extend(
                    self._fetch_export_page(
                        export_id,
                        start_row=offsets[0],
                        page_size=effective_page_size,
                        finish_export=True,
                    )
                )
            else:
                # Fetch non-final pages concurrently with finishExport=false, then
                # fetch the final page strictly last with finishExport=true so the
                # export handle stays open for all in-flight workers and closes cleanly.
                leading = offsets[:-1]
                final_offset = offsets[-1]
                if len(leading) == 1 or self._client.max_connections == 1:
                    for start in leading:
                        fetched.extend(
                            self._fetch_export_page(
                                export_id,
                                start_row=start,
                                page_size=effective_page_size,
                                finish_export=False,
                            )
                        )
                else:
                    workers = max(1, min(self._client.max_connections, len(leading)))
                    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                        for page_rows in pool.map(
                            lambda s: self._fetch_export_page(
                                export_id,
                                start_row=s,
                                page_size=effective_page_size,
                                finish_export=False,
                            ),
                            leading,
                        ):
                            fetched.extend(page_rows)
                fetched.extend(
                    self._fetch_export_page(
                        export_id,
                        start_row=final_offset,
                        page_size=effective_page_size,
                        finish_export=True,
                    )
                )
        except BaseException:
            self._try_cancel_export(export_id)
            raise

        self._rows = fetched
        return list(self._rows)

    def cancel_export(self, export_id: str) -> None:
        """Cancel an active bulk export via ``DELETE /integration/V1/bulk/export/{id}``."""
        normalized = normalize_handle_id(export_id)
        self._client.request("DELETE", f"{self._client.bulk_export_url}/{normalized}")

    def _try_cancel_export(self, export_id: str) -> None:
        try:
            self.cancel_export(export_id)
        except Exception as exc:
            _LOGGER.debug(
                "%s",
                format_event(
                    "bulk_export_cancel_failed",
                    level="DEBUG",
                    table=self.name,
                    export_id=export_id,
                    error_type=type(exc).__name__,
                ),
            )

    # --- Bulk Upload & Remove -----------------------------------------------------

    def upload(
        self,
        rows: Sequence[DataRow | Sequence[Any]] | None = None,
        *,
        batch_size: int | None = None,
        max_error_rows: int = 0,
    ) -> list[BulkOperationResult]:
        """Explicitly upload rows to Maestro via ``/integration/V1/bulk/upload``."""
        target_rows = self._rows if rows is None else [self._coerce_row(r) for r in rows]
        if not target_rows:
            return []
        return self._execute_bulk_write(
            rows=target_rows,
            endpoint_url=self._client.bulk_upload_url,
            handle_key="UploadId",
            operation_name="upload",
            batch_size=batch_size,
            max_error_rows=max_error_rows,
        )

    def delete(
        self,
        rows: Sequence[DataRow | Sequence[Any]],
        *,
        batch_size: int | None = None,
        max_error_rows: int = 0,
    ) -> list[BulkOperationResult]:
        """Explicitly delete specified rows via ``/integration/V1/bulk/remove``."""
        target_rows = [self._coerce_row(r) for r in rows]
        if not target_rows:
            return []
        return self._execute_bulk_write(
            rows=target_rows,
            endpoint_url=self._client.bulk_remove_url,
            handle_key="RemovalId",
            operation_name="delete",
            batch_size=batch_size,
            max_error_rows=max_error_rows,
        )

    def data_update(
        self,
        rows: Sequence[DataRow | Sequence[Any]] | None = None,
        *,
        data_source: str,
        data_file: str,
        batch_size: int | None = None,
        max_error_rows: int = 0,
    ) -> list[BulkOperationResult]:
        """Execute a full data update via ``/integration/V1/bulk/dataupdate``.

        Replaces all records belonging to ``(data_source, data_file)`` in this table
        with ``rows`` (an empty sequence deletes all matching records from that source).
        """
        if not isinstance(data_source, str) or not data_source.strip():
            raise MaestroDataError("data_source must be a non-empty string")
        if not isinstance(data_file, str) or not data_file.strip():
            raise MaestroDataError("data_file must be a non-empty string")

        target_rows = self._rows if rows is None else [self._coerce_row(r) for r in rows]
        return self._execute_bulk_write(
            rows=target_rows,
            endpoint_url=self._client.bulk_dataupdate_url,
            handle_key="DataUpdateId",
            operation_name="data_update",
            batch_size=batch_size,
            max_error_rows=max_error_rows,
            extra_create_fields={
                "DataUpdate": {
                    "DataSource": data_source.strip(),
                    "DataFile": data_file.strip(),
                }
            },
        )

    def _execute_bulk_write(
        self,
        *,
        rows: Sequence[DataRow],
        endpoint_url: str,
        handle_key: str,
        operation_name: str,
        batch_size: int | None,
        max_error_rows: int,
        extra_create_fields: Mapping[str, Any] | None = None,
    ) -> list[BulkOperationResult]:
        if batch_size is not None and batch_size < 1:
            raise MaestroDataError(f"batch_size must be >= 1, got {batch_size}")
        if max_error_rows < 0:
            raise MaestroDataError(f"max_error_rows must be >= 0, got {max_error_rows}")

        effective_batch = (
            batch_size
            if batch_size is not None
            else calc_optimal_page_size(self._columns, suggested=100_000)
        )
        qualified_fields = self._qualified_fields()

        # Initialize a single bulk upload/removal/dataupdate handle with the first chunk,
        # stage remaining chunks sequentially onto that same handle, and commit
        # atomically once via /complete (Maestro Web Services Guide Ch. 26).
        first_chunk = rows[:effective_batch]
        create_payload: dict[str, Any] = {
            "Scenario": self._scenario.to_api_dict(),
            "Table": self._schema.ref.to_api_dict(),
            "Fields": qualified_fields,
            "Rows": [{"Values": row.to_list()} for row in first_chunk],
        }
        if extra_create_fields:
            create_payload.update(extra_create_fields)
        create_resp = self._client.post_json(endpoint_url, json_body=create_payload)
        raw_handle = create_resp.get(handle_key)
        if not isinstance(raw_handle, str):
            raise MaestroDataError(f"Bulk {operation_name} response missing string {handle_key!r}")
        handle_id = normalize_handle_id(raw_handle)

        try:
            for start in range(effective_batch, len(rows), effective_batch):
                chunk = rows[start : start + effective_batch]
                stage_payload: dict[str, Any] = {
                    "Rows": [{"Values": row.to_list()} for row in chunk],
                }
                self._client.post_json(f"{endpoint_url}/{handle_id}", json_body=stage_payload)

            complete_resp = self._client.post_json(f"{endpoint_url}/{handle_id}/complete")
        except BaseException:
            self._try_cancel_write(endpoint_url, handle_id, operation_name)
            raise

        op_result = BulkOperationResult.from_api_dict(complete_resp)
        row_errors = _extract_bulk_errors(complete_resp)
        error_suffix = f": {row_errors[:5]}" if row_errors else ""
        if op_result.status == "Failure":
            raise MaestroDataError(
                f"Bulk {operation_name} on {self.name} reported Status='Failure' "
                f"(error_rows={op_result.errors}){error_suffix}",
                details={
                    "status": op_result.status,
                    "errors": op_result.errors,
                    "row_errors": row_errors,
                },
            )
        if op_result.errors > max_error_rows:
            raise MaestroDataError(
                f"Bulk {operation_name} on {self.name} had {op_result.errors} error row(s) "
                f"(max_error_rows={max_error_rows}){error_suffix}",
                details={
                    "status": op_result.status,
                    "errors": op_result.errors,
                    "row_errors": row_errors,
                },
            )
        return [op_result]

    def _try_cancel_write(
        self,
        endpoint_url: str,
        handle_id: str,
        operation_name: str,
    ) -> None:
        try:
            self._client.request("DELETE", f"{endpoint_url}/{handle_id}")
        except Exception as exc:
            _LOGGER.debug(
                "%s",
                format_event(
                    "bulk_write_cancel_failed",
                    level="DEBUG",
                    table=self.name,
                    operation=operation_name,
                    handle_id=handle_id,
                    error_type=type(exc).__name__,
                ),
            )


def get_bulk_table_order(client: MaestroClient) -> list[TableRef]:
    """Fetch parent-first table update order from ``GET /integration/V1/bulk/tableorder``.

    Per Chapter 26 of the Maestro Web Services Guide, the endpoint returns a JSON
    mapping of ``"Namespace::Table": order_int`` sorted ascending by dependency order.
    """
    payload = client.get_json(client.bulk_tableorder_url)
    ordered_entries: list[tuple[int, str, TableRef]] = []
    for raw_name, raw_order in payload.items():
        if isinstance(raw_order, bool) or not isinstance(raw_order, int):
            raise MaestroDataError(
                f"Invalid tableorder rank for {raw_name!r}: expected int, got {raw_order!r}"
            )
        ref = TableRef.parse(str(raw_name))
        ordered_entries.append((raw_order, ref.qualified_name, ref))
    ordered_entries.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ordered_entries]


def _extract_bulk_errors(complete_resp: Mapping[str, Any]) -> list[Any]:
    """Extract row-level ``Errors`` from a bulk ``/complete`` JSON payload."""
    inner = complete_resp.get("Results")
    container = inner if isinstance(inner, Mapping) else complete_resp
    raw_errors = container.get("Errors")
    if isinstance(raw_errors, list):
        return list(raw_errors)
    return []
