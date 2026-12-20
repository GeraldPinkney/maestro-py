"""Command-line entry point wired via `[project.scripts]` in pyproject.toml."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

from maestro import __version__
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import MaestroModelError


def _add_data_dir_argument(
    parser: argparse.ArgumentParser,
    *,
    default: Any = None,
) -> None:
    parser.add_argument(
        "--data-dir",
        type=pathlib.Path,
        default=default,
        metavar="PATH",
        help=(
            "Optional directory containing Tables.tab and Fields.tab (defaults to packaged model)."
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="maestro-py",
        description="Modern Python client library for Kinaxis Maestro (formerly RapidResponse).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    hello = sub.add_parser("hello", help="Print a greeting.")
    hello.add_argument("--name", default="world", help="Name to greet (default: world).")

    model = sub.add_parser(
        "model",
        help="Inspect offline Kinaxis Maestro DataModel table and column schemas.",
    )
    _add_data_dir_argument(model, default=None)
    model_sub = model.add_subparsers(dest="model_command")

    tables = model_sub.add_parser("tables", help="List tables in the DataModel.")
    _add_data_dir_argument(tables, default=argparse.SUPPRESS)
    tables.add_argument(
        "--namespace",
        default=None,
        help="Filter tables to an exact namespace (e.g. Mfg).",
    )
    tables.add_argument(
        "--search",
        default=None,
        help="Case-insensitive substring filter on Namespace::Table names.",
    )
    tables.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    describe = model_sub.add_parser(
        "describe",
        help="Describe a table schema (e.g. Mfg::Part).",
    )
    _add_data_dir_argument(describe, default=argparse.SUPPRESS)
    describe.add_argument("table", help="Qualified table name (Namespace::Table).")
    describe.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    # Store subparser reference for clean help output when `maestro-py model` is called alone.
    model.set_defaults(_model_parser=model)
    return parser


def _load_data_model(data_dir: pathlib.Path | None) -> DataModel:
    if data_dir is not None:
        return DataModel.from_directory(data_dir)
    return DataModel.from_package()


def _format_reference_target(col: ColumnSchema) -> str:
    if not col.is_reference or not col.referenced_table:
        return ""
    if col.referenced_namespace:
        return f"{col.referenced_namespace}::{col.referenced_table}"
    return col.referenced_table


def _table_summary_dict(schema: TableSchema) -> dict[str, Any]:
    return {
        "name": schema.name,
        "namespace": schema.ref.namespace,
        "table": schema.ref.name,
        "table_type": schema.table_type,
        "is_keyed": schema.is_keyed,
        "has_keys": schema.has_keys,
        "field_count": len(schema.fields),
    }


def _table_detail_dict(schema: TableSchema) -> dict[str, Any]:
    return {
        "name": schema.name,
        "namespace": schema.ref.namespace,
        "table": schema.ref.name,
        "table_type": schema.table_type,
        "is_keyed": schema.is_keyed,
        "has_keys": schema.has_keys,
        "identification_fields": list(schema.identification_fields),
        "key_fields": list(schema.key_fields),
        "fields": [col.to_dict() for col in schema.fields],
    }


def _cmd_model_tables(
    model: DataModel,
    *,
    namespace: str | None,
    search: str | None,
    as_json: bool,
) -> int:
    matched = sorted(model.tables, key=lambda t: t.name)
    if namespace is not None:
        matched = [t for t in matched if t.ref.namespace == namespace]
    if search is not None:
        needle = search.lower()
        matched = [t for t in matched if needle in t.name.lower()]

    if as_json:
        print(json.dumps([_table_summary_dict(t) for t in matched], indent=2))
        return 0

    for schema in matched:
        print(schema.name)
    return 0


def _cmd_model_describe(
    model: DataModel,
    *,
    table: str,
    as_json: bool,
) -> int:
    schema = model.get_table(table)
    if as_json:
        print(json.dumps(_table_detail_dict(schema), indent=2))
        return 0

    id_fields = (
        ", ".join(schema.identification_fields) if schema.identification_fields else "(none)"
    )
    key_fields = ", ".join(schema.key_fields) if schema.key_fields else "(none)"
    keyed_flag = "yes" if schema.is_keyed else "no"
    has_keys_flag = "yes" if schema.has_keys else "no"
    print(f"Table: {schema.name}")
    print(f"Type: {schema.table_type}")
    print(f"Keyed: {keyed_flag} (has_keys={has_keys_flag})")
    print(f"Identification Fields: {id_fields}")
    print(f"Key Fields: {key_fields}")
    print(f"Columns ({len(schema.fields)}):")
    for col in schema.fields:
        key_tag = " [KEY]" if col.is_key else ""
        ref_target = _format_reference_target(col)
        ref_suffix = f" -> {ref_target}" if ref_target else ""
        print(f"  - {col.name}: {col.datatype}{key_tag}{ref_suffix}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "hello":
        print(f"Hello, {args.name}!")
        return 0

    if args.command == "model":
        if args.model_command is None:
            model_parser: argparse.ArgumentParser = args._model_parser
            model_parser.print_help()
            return 0
        try:
            data_model = _load_data_model(args.data_dir)
            if args.model_command == "tables":
                return _cmd_model_tables(
                    data_model,
                    namespace=args.namespace,
                    search=args.search,
                    as_json=args.as_json,
                )
            return _cmd_model_describe(
                data_model,
                table=args.table,
                as_json=args.as_json,
            )
        except (MaestroModelError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
