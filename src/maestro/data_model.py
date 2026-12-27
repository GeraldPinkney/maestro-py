"""O(N)-indexed Kinaxis Maestro DataModel schema parser and reference resolver.

Supports loading Maestro table and column metadata from three sources:
1. Packaged default snapshot (``DataModel.from_package()``)
2. Local directory containing ``Tables.tab`` and ``Fields.tab`` (``DataModel.from_directory()``)
3. Live Maestro helper workbook such as ``KXSHelperREST`` (``DataModel.from_workbook()``)
"""

from __future__ import annotations

import concurrent.futures
import csv
import functools
import importlib.resources
import logging
import pathlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from maestro.client import MaestroClient
from maestro.exceptions import MaestroDataError, MaestroModelError
from maestro.logging_utils import format_event
from maestro.models import (
    ALL_PARTS_FILTER,
    ALL_SITES,
    ScenarioRef,
    TableRef,
    WorkbookRef,
    normalize_handle_id,
)

_LOGGER = logging.getLogger("maestro.data_model")
_LOGGER.addHandler(logging.NullHandler())

_REQUIRED_TABLE_COLUMNS = frozenset({"Table", "Namespace", "Type", "Keyed"})
_REQUIRED_FIELD_COLUMNS = frozenset({"Table", "Namespace", "Field", "Type", "Key"})

_TABLES_EXPORT_HEADERS = ("Table", "Namespace", "Type", "Keyed", "Identification Fields")
_FIELDS_EXPORT_HEADERS = (
    "Table",
    "Namespace",
    "Field",
    "FieldNameSpace",
    "Key",
    "Type",
    "referencedTable",
    "Related Namespace",
    "Corresponding Field",
    "Corresponding Namespace",
)

_FALLBACK_TABLE_WORKBOOK_COLUMNS = (
    "Name",
    "Namespace",
    "Type",
    "KeyIsOptional",
    "IdentificationFields",
)
_FALLBACK_FIELD_WORKBOOK_COLUMNS = (
    "Table",
    "Namespace",
    "Name",
    "Type",
    "IsKey",
    "RelatedTableName",
    "RelatedTableIdentificationFields",
    "RelatedTableName2",
    "FieldNameSpace",
)

_DEFAULT_HELPER_VARIABLES: dict[str, str] = {
    "DataModel_IsHidden": "No",
    "DataModel_IsReadOnly": "All",
    "DataModel_IsIncludeDataTypeSet": "N",
    "FilterType": "All",
}


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _parse_yes_no(value: str | None) -> bool:
    return (value or "").strip().upper() == "Y"


def _parse_identification_fields(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _coerce_table_ref(table: TableRef | str) -> TableRef:
    if isinstance(table, TableRef):
        return table
    try:
        return TableRef.parse(table)
    except MaestroDataError as exc:
        raise MaestroModelError(str(exc), table=str(table)) from exc


@dataclass(frozen=True, slots=True)
class ColumnSchema:
    """Immutable metadata for a column on a Maestro table."""

    name: str
    datatype: str
    is_key: bool
    referenced_table: str | None = None
    referenced_namespace: str | None = None
    field_namespace: str | None = None
    corresponding_field: str | None = None
    corresponding_namespace: str | None = None

    @property
    def is_reference(self) -> bool:
        """Return True if this column is a reference to another Maestro table."""
        return self.datatype == "Reference"

    def to_dict(self) -> dict[str, str | bool | None]:
        """Serialize column metadata to a plain dictionary."""
        return {
            "name": self.name,
            "datatype": self.datatype,
            "is_key": self.is_key,
            "referenced_table": self.referenced_table,
            "referenced_namespace": self.referenced_namespace,
            "field_namespace": self.field_namespace,
            "corresponding_field": self.corresponding_field,
            "corresponding_namespace": self.corresponding_namespace,
        }


@dataclass(frozen=True, slots=True)
class TableSchema:
    """Immutable metadata for a Maestro table with O(1) field lookup."""

    ref: TableRef
    table_type: str = "Input"
    is_keyed: bool = False
    identification_fields: tuple[str, ...] = ()
    fields: tuple[ColumnSchema, ...] = ()
    _field_index: dict[str, ColumnSchema] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        index = {col.name: col for col in self.fields}
        object.__setattr__(self, "_field_index", index)

    @property
    def name(self) -> str:
        """Return the qualified ``Namespace::Table`` name."""
        return self.ref.qualified_name

    @property
    def key_fields(self) -> tuple[str, ...]:
        """Return names of all key fields on this table in declaration order."""
        return tuple(col.name for col in self.fields if col.is_key)

    @property
    def has_keys(self) -> bool:
        """Return True if this table declares at least one key column."""
        return any(col.is_key for col in self.fields)

    def has_field(self, name: str) -> bool:
        """Return True if a direct column named ``name`` exists on this table."""
        return name in self._field_index

    def get_field(self, name: str) -> ColumnSchema:
        """Return the direct column named ``name``, or raise :class:`MaestroModelError`."""
        col = self._field_index.get(name)
        if col is None:
            raise MaestroModelError(
                f"Field {name!r} not found on table {self.ref.qualified_name}",
                table=self.ref.qualified_name,
                field=name,
            )
        return col


class DataModel:
    """Immutable, O(N)-indexed Kinaxis Maestro DataModel."""

    def __init__(self, tables: Mapping[TableRef, TableSchema]) -> None:
        self._tables: dict[TableRef, TableSchema] = dict(tables)

    def __len__(self) -> int:
        return len(self._tables)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, TableRef):
            return item in self._tables
        if isinstance(item, str):
            try:
                return TableRef.parse(item) in self._tables
            except MaestroDataError:
                return False
        return False

    def __repr__(self) -> str:
        return f"DataModel(tables={len(self._tables)})"

    @property
    def tables(self) -> tuple[TableSchema, ...]:
        """Return all loaded table schemas."""
        return tuple(self._tables.values())

    @property
    def namespaces(self) -> tuple[str, ...]:
        """Return all unique table namespaces in sorted order."""
        return tuple(sorted({schema.ref.namespace for schema in self._tables.values()}))

    def find_tables(
        self,
        *,
        namespace: str | None = None,
        search: str | None = None,
    ) -> tuple[TableSchema, ...]:
        """Return tables sorted by qualified name, optionally filtered by namespace and search."""
        matched = sorted(self._tables.values(), key=lambda t: t.name)
        if namespace is not None:
            matched = [t for t in matched if t.ref.namespace == namespace]
        if search is not None:
            needle = search.lower()
            matched = [t for t in matched if needle in t.name.lower()]
        return tuple(matched)

    def references_to(self, table: TableRef | str) -> tuple[tuple[TableSchema, ColumnSchema], ...]:
        """Return sorted ``(source_table, column)`` pairs referencing ``table``."""
        target_ref = self.get_table(table).ref
        hits: list[tuple[TableSchema, ColumnSchema]] = []
        for source_table in sorted(self._tables.values(), key=lambda t: t.name):
            for col in source_table.fields:
                if not col.is_reference or not col.referenced_table:
                    continue
                target_ns = col.referenced_namespace or source_table.ref.namespace
                if target_ns == target_ref.namespace and col.referenced_table == target_ref.name:
                    hits.append((source_table, col))
        return tuple(hits)

    def get_table(self, table: TableRef | str) -> TableSchema:
        """Return the :class:`TableSchema` for ``table``, or raise :class:`MaestroModelError`."""
        ref = _coerce_table_ref(table)
        schema = self._tables.get(ref)
        if schema is None:
            raise MaestroModelError(
                f"Table {ref.qualified_name!r} is not present in DataModel",
                table=ref.qualified_name,
            )
        return schema

    def validate_field(self, table: TableRef | str, field_path: str) -> bool:
        """Return True if ``field_path`` (direct or dotted reference path) is valid."""
        try:
            self.get_field(table, field_path)
        except MaestroModelError:
            return False
        return True

    def get_field(self, table: TableRef | str, field_path: str) -> ColumnSchema:
        """Resolve a direct or nested dotted field path (e.g. ``Part.Site.Value``).

        The returned :class:`ColumnSchema` carries ``name=field_path`` and preserves
        the originating root field's ``field_namespace`` (matching Maestro bulk API
        qualification rules).
        """
        if not isinstance(field_path, str) or not field_path.strip():
            raise MaestroModelError("field_path must be a non-empty string")

        current_table = self.get_table(table)
        segments = field_path.split(".")
        if any(not seg.strip() for seg in segments):
            raise MaestroModelError(
                f"Invalid field path {field_path!r} on table {current_table.name}",
                table=current_table.name,
                field=field_path,
            )

        root_namespace: str | None = None
        current_col: ColumnSchema | None = None

        for idx, segment in enumerate(segments):
            current_col = current_table.get_field(segment)
            if idx == 0:
                root_namespace = current_col.field_namespace

            is_last = idx == len(segments) - 1
            if not is_last:
                if not current_col.is_reference or not current_col.referenced_table:
                    raise MaestroModelError(
                        f"Segment {segment!r} in {field_path!r} on {current_table.name} "
                        "is not a reference field",
                        table=current_table.name,
                        field=field_path,
                    )
                target_ns = current_col.referenced_namespace or current_table.ref.namespace
                target_ref = TableRef(namespace=target_ns, name=current_col.referenced_table)
                current_table = self.get_table(target_ref)

        assert current_col is not None  # segments is guaranteed non-empty
        if len(segments) == 1:
            return current_col

        return ColumnSchema(
            name=field_path,
            datatype=current_col.datatype,
            is_key=current_col.is_key,
            referenced_table=current_col.referenced_table,
            referenced_namespace=current_col.referenced_namespace,
            field_namespace=root_namespace,
            corresponding_field=current_col.corresponding_field,
            corresponding_namespace=current_col.corresponding_namespace,
        )

    def explode_reference_field(
        self,
        table: TableRef | str,
        column: ColumnSchema,
    ) -> tuple[ColumnSchema, ...]:
        """Recursively expand a reference column into its leaf key columns with cycle protection."""
        start_table = self.get_table(table)
        if not column.is_reference:
            return (column,)

        expanded: list[ColumnSchema] = []
        self._explode_recursive(
            origin_table=start_table,
            col=column,
            root_field_namespace=column.field_namespace,
            visited=frozenset({start_table.ref}),
            out=expanded,
        )
        return tuple(expanded)

    def _explode_recursive(
        self,
        *,
        origin_table: TableSchema,
        col: ColumnSchema,
        root_field_namespace: str | None,
        visited: frozenset[TableRef],
        out: list[ColumnSchema],
    ) -> None:
        if not col.is_reference:
            out.append(col)
            return

        if not col.referenced_table:
            raise MaestroModelError(
                f"Reference column {col.name!r} on {origin_table.name} is missing referenced_table",
                table=origin_table.name,
                field=col.name,
            )

        target_ns = col.referenced_namespace or origin_table.ref.namespace
        target_ref = TableRef(namespace=target_ns, name=col.referenced_table)
        if target_ref in visited:
            raise MaestroModelError(
                f"Cyclic reference detected while expanding {col.name!r} "
                f"toward {target_ref.qualified_name}",
                table=origin_table.name,
                field=col.name,
            )

        target_table = self.get_table(target_ref)
        if not target_table.is_keyed:
            return

        next_visited = visited | {target_ref}
        for child in target_table.fields:
            if not child.is_key:
                continue
            composed = ColumnSchema(
                name=f"{col.name}.{child.name}",
                datatype=child.datatype,
                is_key=child.is_key,
                referenced_table=child.referenced_table,
                referenced_namespace=child.referenced_namespace,
                field_namespace=root_field_namespace,
                corresponding_field=child.corresponding_field,
                corresponding_namespace=child.corresponding_namespace,
            )
            self._explode_recursive(
                origin_table=target_table,
                col=composed,
                root_field_namespace=root_field_namespace,
                visited=next_visited,
                out=out,
            )

    # --- Loaders ------------------------------------------------------------------

    @classmethod
    def from_package(
        cls,
        *,
        excluded_namespaces: Iterable[str] = ("System",),
        cache: bool = True,
    ) -> DataModel:
        """Load the default Maestro DataModel snapshot packaged with ``maestro-py``.

        Results are cached per ``excluded_namespaces`` set by default since
        :class:`DataModel` is immutable. Pass ``cache=False`` to force a fresh parse.
        """
        excluded_key = tuple(sorted(set(excluded_namespaces)))
        if cache and cls is DataModel:
            return _load_packaged_model_cached(excluded_key)
        return cls._load_packaged_model_uncached(excluded_key)

    @classmethod
    def _load_packaged_model_uncached(cls, excluded_namespaces: tuple[str, ...]) -> DataModel:
        data_pkg = importlib.resources.files("maestro") / "data"
        tables_res = data_pkg / "Tables.tab"
        fields_res = data_pkg / "Fields.tab"
        if not tables_res.is_file() or not fields_res.is_file():
            raise MaestroModelError(
                "Packaged Maestro DataModel files (Tables.tab / Fields.tab) are missing"
            )
        with (
            importlib.resources.as_file(tables_res) as tables_path,
            importlib.resources.as_file(fields_res) as fields_path,
        ):
            return cls._from_tsv_paths(
                tables_path=tables_path,
                fields_path=fields_path,
                excluded_namespaces=excluded_namespaces,
            )

    @classmethod
    def from_directory(
        cls,
        directory: pathlib.Path | str,
        *,
        excluded_namespaces: Iterable[str] = ("System",),
    ) -> DataModel:
        """Load ``Tables.tab`` and ``Fields.tab`` from a local filesystem directory."""
        root = pathlib.Path(directory)
        if not root.is_dir():
            raise MaestroModelError(f"DataModel directory does not exist: {root}")
        tables_path = root / "Tables.tab"
        fields_path = root / "Fields.tab"
        if not tables_path.is_file():
            raise MaestroModelError(f"Missing Tables.tab in {root}")
        if not fields_path.is_file():
            raise MaestroModelError(f"Missing Fields.tab in {root}")
        return cls._from_tsv_paths(
            tables_path=tables_path,
            fields_path=fields_path,
            excluded_namespaces=excluded_namespaces,
        )

    @classmethod
    def _from_tsv_paths(
        cls,
        *,
        tables_path: pathlib.Path,
        fields_path: pathlib.Path,
        excluded_namespaces: Iterable[str],
    ) -> DataModel:
        table_rows = _read_tsv_dicts(tables_path, required_columns=_REQUIRED_TABLE_COLUMNS)
        field_rows = _read_tsv_dicts(fields_path, required_columns=_REQUIRED_FIELD_COLUMNS)
        return cls._build_from_rows(
            table_rows=table_rows,
            field_rows=field_rows,
            excluded_namespaces=excluded_namespaces,
        )

    def to_directory(self, directory: pathlib.Path | str) -> pathlib.Path:
        """Export this DataModel as ``Tables.tab`` and ``Fields.tab`` for local caching."""
        root = pathlib.Path(directory)
        root.mkdir(parents=True, exist_ok=True)

        tables_path = root / "Tables.tab"
        with tables_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=_TABLES_EXPORT_HEADERS,
                delimiter="\t",
                lineterminator="\n",
            )
            writer.writeheader()
            for table in self._tables.values():
                writer.writerow(
                    {
                        "Table": table.ref.name,
                        "Namespace": table.ref.namespace,
                        "Type": table.table_type,
                        "Keyed": "Y" if table.is_keyed else "N",
                        "Identification Fields": ",".join(table.identification_fields),
                    }
                )

        fields_path = root / "Fields.tab"
        with fields_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=_FIELDS_EXPORT_HEADERS,
                delimiter="\t",
                lineterminator="\n",
            )
            writer.writeheader()
            for table in self._tables.values():
                for col in table.fields:
                    writer.writerow(
                        {
                            "Table": table.ref.name,
                            "Namespace": table.ref.namespace,
                            "Field": col.name,
                            "FieldNameSpace": col.field_namespace or table.ref.namespace,
                            "Key": "Y" if col.is_key else "N",
                            "Type": col.datatype,
                            "referencedTable": col.referenced_table or "",
                            "Related Namespace": col.referenced_namespace or "",
                            "Corresponding Field": col.corresponding_field or "",
                            "Corresponding Namespace": col.corresponding_namespace or "",
                        }
                    )

        return root

    @classmethod
    def from_workbook(
        cls,
        client: MaestroClient,
        *,
        workbook: WorkbookRef | str = "KXSHelperREST",
        scenario: ScenarioRef | None = None,
        page_size: int = 2000,
        excluded_namespaces: Iterable[str] = ("System",),
    ) -> DataModel:
        """Load a live DataModel from a Maestro helper workbook (e.g. ``KXSHelperREST``).

        Fetches ``DataModel_Tables`` and ``DataModel_Fields`` concurrently using
        separate worksheet query handles, while paging each individual ``queryId``
        strictly sequentially (as required by Maestro's worksheet cursor lifecycle).
        """
        if page_size < 1:
            raise MaestroModelError("page_size must be >= 1")
        wb_ref = WorkbookRef(name=workbook) if isinstance(workbook, str) else workbook
        target_scenario = scenario or client.default_scenario

        if client.max_connections >= 2:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                tables_future = pool.submit(
                    _fetch_helper_worksheet_rows,
                    client=client,
                    workbook=wb_ref,
                    worksheet_name="DataModel_Tables",
                    scenario=target_scenario,
                    page_size=page_size,
                )
                fields_future = pool.submit(
                    _fetch_helper_worksheet_rows,
                    client=client,
                    workbook=wb_ref,
                    worksheet_name="DataModel_Fields",
                    scenario=target_scenario,
                    page_size=page_size,
                )
                table_col_ids, raw_table_rows = tables_future.result()
                field_col_ids, raw_field_rows = fields_future.result()
        else:
            table_col_ids, raw_table_rows = _fetch_helper_worksheet_rows(
                client=client,
                workbook=wb_ref,
                worksheet_name="DataModel_Tables",
                scenario=target_scenario,
                page_size=page_size,
            )
            field_col_ids, raw_field_rows = _fetch_helper_worksheet_rows(
                client=client,
                workbook=wb_ref,
                worksheet_name="DataModel_Fields",
                scenario=target_scenario,
                page_size=page_size,
            )

        table_idx = _build_column_index(
            table_col_ids,
            fallback=_FALLBACK_TABLE_WORKBOOK_COLUMNS,
            required=("Name", "Namespace", "Type"),
            worksheet_name="DataModel_Tables",
        )
        field_idx = _build_column_index(
            field_col_ids,
            fallback=_FALLBACK_FIELD_WORKBOOK_COLUMNS,
            required=("Table", "Namespace", "Name", "Type", "IsKey"),
            worksheet_name="DataModel_Fields",
        )

        table_dicts: list[dict[str, str]] = []
        for values in raw_table_rows:
            table_dicts.append(
                {
                    "Table": _cell(values, table_idx, "Name", required=True),
                    "Namespace": _cell(values, table_idx, "Namespace", required=True),
                    "Type": _cell(values, table_idx, "Type", required=True),
                    "Keyed": _cell(values, table_idx, "KeyIsOptional", required=False),
                    "Identification Fields": _cell(
                        values, table_idx, "IdentificationFields", required=False
                    ),
                }
            )

        field_dicts: list[dict[str, str]] = []
        for values in raw_field_rows:
            namespace = _cell(values, field_idx, "Namespace", required=True)
            ref_table = _cell(values, field_idx, "RelatedTableName", required=False)
            related_qualified = _cell(values, field_idx, "RelatedTableName2", required=False)
            related_ns = (
                related_qualified.split("::", 1)[0] if "::" in related_qualified else namespace
            )
            field_dicts.append(
                {
                    "Table": _cell(values, field_idx, "Table", required=True),
                    "Namespace": namespace,
                    "Field": _cell(values, field_idx, "Name", required=True),
                    "Type": _cell(values, field_idx, "Type", required=True),
                    "Key": _cell(values, field_idx, "IsKey", required=True),
                    "referencedTable": ref_table,
                    "Related Namespace": related_ns if ref_table.strip() else "",
                    "FieldNameSpace": _cell(values, field_idx, "FieldNameSpace", required=False)
                    or namespace,
                }
            )

        return cls._build_from_rows(
            table_rows=table_dicts,
            field_rows=field_dicts,
            excluded_namespaces=excluded_namespaces,
            derive_keyed_from_fields=True,
        )

    @classmethod
    def _build_from_rows(
        cls,
        *,
        table_rows: Sequence[Mapping[str, str]],
        field_rows: Sequence[Mapping[str, str]],
        excluded_namespaces: Iterable[str],
        derive_keyed_from_fields: bool = False,
    ) -> DataModel:
        excluded = frozenset(excluded_namespaces)

        # Pass 1: group all columns by TableRef in O(N) time.
        fields_by_table: dict[TableRef, list[ColumnSchema]] = {}
        seen_field_names: dict[TableRef, set[str]] = {}
        for row in field_rows:
            namespace = (row.get("Namespace") or "").strip()
            table_name = (row.get("Table") or "").strip()
            field_name = (row.get("Field") or "").strip()
            field_ns = _clean_optional(row.get("FieldNameSpace")) or namespace
            if not namespace or not table_name or not field_name:
                continue
            if namespace in excluded or field_ns in excluded:
                continue

            ref = TableRef(namespace=namespace, name=table_name)
            seen = seen_field_names.setdefault(ref, set())
            if field_name in seen:
                continue
            seen.add(field_name)

            col = ColumnSchema(
                name=field_name,
                datatype=(row.get("Type") or "").strip(),
                is_key=_parse_yes_no(row.get("Key")),
                referenced_table=_clean_optional(row.get("referencedTable")),
                referenced_namespace=_clean_optional(row.get("Related Namespace")),
                field_namespace=field_ns,
                corresponding_field=_clean_optional(row.get("Corresponding Field")),
                corresponding_namespace=_clean_optional(row.get("Corresponding Namespace")),
            )
            fields_by_table.setdefault(ref, []).append(col)

        # Pass 2: assemble immutable TableSchema objects in O(N) time.
        tables: dict[TableRef, TableSchema] = {}
        for row in table_rows:
            namespace = (row.get("Namespace") or "").strip()
            table_name = (row.get("Table") or "").strip()
            if not namespace or not table_name or namespace in excluded:
                continue

            ref = TableRef(namespace=namespace, name=table_name)
            table_fields = tuple(fields_by_table.get(ref, ()))
            is_keyed = (
                any(col.is_key for col in table_fields)
                if derive_keyed_from_fields
                else _parse_yes_no(row.get("Keyed"))
            )
            tables[ref] = TableSchema(
                ref=ref,
                table_type=(row.get("Type") or "Input").strip() or "Input",
                is_keyed=is_keyed,
                identification_fields=_parse_identification_fields(
                    row.get("Identification Fields")
                ),
                fields=table_fields,
            )

        return cls(tables)


def _read_tsv_dicts(
    path: pathlib.Path,
    *,
    required_columns: frozenset[str],
) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if reader.fieldnames is None:
            raise MaestroModelError(f"TSV file has no header row: {path}")
        present = set(reader.fieldnames)
        missing = sorted(required_columns - present)
        if missing:
            raise MaestroModelError(f"TSV file {path.name} missing required columns: {missing}")
        rows: list[dict[str, str]] = []
        for raw_row in reader:
            cleaned = {k: (v or "") for k, v in raw_row.items() if k is not None}
            rows.append(cleaned)
        return rows


def _build_column_index(
    column_ids: Sequence[str],
    *,
    fallback: Sequence[str],
    required: Sequence[str],
    worksheet_name: str,
) -> dict[str, int]:
    names = column_ids if column_ids else fallback
    index = {col_id: idx for idx, col_id in enumerate(names)}
    missing = [col for col in required if col not in index]
    if missing:
        raise MaestroModelError(
            f"Worksheet {worksheet_name!r} missing required column IDs: {missing}"
        )
    return index


def _cell(values: Sequence[str], index: Mapping[str, int], col_id: str, *, required: bool) -> str:
    pos = index.get(col_id)
    if pos is None or pos >= len(values):
        if required:
            raise MaestroModelError(
                f"Worksheet row missing required column {col_id!r} (row length {len(values)})"
            )
        return ""
    return values[pos]


def _fetch_helper_worksheet_rows(
    *,
    client: MaestroClient,
    workbook: WorkbookRef,
    worksheet_name: str,
    scenario: ScenarioRef,
    page_size: int,
) -> tuple[tuple[str, ...], list[list[str]]]:
    payload: dict[str, Any] = {
        "Scenario": scenario.to_api_dict(),
        "WorkbookParameters": {
            "Workbook": workbook.to_api_dict(),
            "SiteGroup": ALL_SITES,
            "Filter": ALL_PARTS_FILTER.to_api_dict(),
            "VariableValues": _DEFAULT_HELPER_VARIABLES,
            "WorksheetNames": [worksheet_name],
        },
    }
    init_response = client.post_json(client.workbook_url, json_body=payload)
    worksheets = init_response.get("Worksheets")
    if not isinstance(worksheets, list):
        raise MaestroModelError(f"Workbook {workbook.name!r} response missing 'Worksheets' list")

    target_ws: Mapping[str, Any] | None = None
    for ws in worksheets:
        if isinstance(ws, Mapping) and ws.get("Name") == worksheet_name:
            target_ws = ws
            break
    if target_ws is None:
        raise MaestroModelError(
            f"Worksheet {worksheet_name!r} not found in helper workbook {workbook.name!r}"
        )

    raw_columns = target_ws.get("Columns")
    column_ids: list[str] = []
    if isinstance(raw_columns, list):
        for col_meta in raw_columns:
            if isinstance(col_meta, Mapping) and isinstance(col_meta.get("Id"), str):
                column_ids.append(col_meta["Id"])

    query_handle = target_ws.get("QueryHandle")
    if not isinstance(query_handle, Mapping) or not isinstance(query_handle.get("QueryID"), str):
        raise MaestroModelError(
            f"Worksheet {worksheet_name!r} in {workbook.name!r} missing QueryHandle.QueryID"
        )
    query_id = normalize_handle_id(query_handle["QueryID"])

    total_rows = target_ws.get("TotalRowCount")
    if isinstance(total_rows, bool) or not isinstance(total_rows, int) or total_rows < 0:
        raise MaestroModelError(
            f"Worksheet {worksheet_name!r} returned invalid TotalRowCount: {total_rows!r}"
        )

    offsets = list(range(0, total_rows, page_size))
    if not offsets:
        return tuple(column_ids), []

    def _fetch_page(start_row: int) -> list[list[str]]:
        page_resp = client.get_json(
            client.worksheet_url,
            params={
                "queryId": query_id,
                "workbookName": workbook.name,
                "workbookScope": workbook.scope,
                "worksheetName": worksheet_name,
                "startRow": start_row,
                "pageSize": page_size,
            },
        )
        rows = page_resp.get("Rows")
        if not isinstance(rows, list):
            raise MaestroModelError(
                f"Worksheet page for {worksheet_name!r} missing 'Rows' list at startRow={start_row}"
            )
        parsed: list[list[str]] = []
        for record in rows:
            if not isinstance(record, Mapping) or not isinstance(record.get("Values"), list):
                raise MaestroModelError(f"Malformed worksheet row in {worksheet_name!r}")
            parsed.append([str(val) for val in record["Values"]])
        return parsed

    # Maestro's worksheet queryId cursor is strictly sequential per handle and
    # closes automatically when the last record is read.
    all_rows: list[list[str]] = []
    try:
        for start_row in offsets:
            all_rows.extend(_fetch_page(start_row))
    except BaseException:
        try:
            client.request("DELETE", f"{client.worksheet_url}/{query_id}")
        except Exception as exc:
            _LOGGER.debug(
                "%s",
                format_event(
                    "helper_worksheet_cancel_failed",
                    level="DEBUG",
                    workbook=workbook.name,
                    worksheet=worksheet_name,
                    query_id=query_id,
                    error_type=type(exc).__name__,
                ),
            )
        raise

    return tuple(column_ids), all_rows


@functools.lru_cache(maxsize=8)
def _load_packaged_model_cached(excluded_namespaces: tuple[str, ...]) -> DataModel:
    return DataModel._load_packaged_model_uncached(excluded_namespaces)
