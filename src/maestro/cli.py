"""Command-line entry point wired via `[project.scripts]` in pyproject.toml."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections.abc import Sequence
from typing import Any

from maestro import __version__
from maestro.client import MaestroClient, MaestroConfig
from maestro.data_model import ColumnSchema, DataModel, TableSchema
from maestro.exceptions import MaestroError, redact_url
from maestro.models import ScenarioRef, Scope


def _create_client(config: MaestroConfig) -> MaestroClient:
    """Construct a MaestroClient instance (isolated for clean CLI test injection)."""
    return MaestroClient(config)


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

    doctor = sub.add_parser(
        "doctor",
        help="Validate environment configuration and optionally probe live Maestro connectivity.",
    )
    doctor.add_argument(
        "--live",
        action="store_true",
        help="Perform a read-only GET /integration/V1/bulk/tableorder connectivity/auth probe.",
    )
    doctor.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    model = sub.add_parser(
        "model",
        help="Inspect or sync Kinaxis Maestro DataModel table and column schemas.",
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

    sync = model_sub.add_parser(
        "sync",
        help="Fetch live DataModel metadata from Maestro helper workbook and export TSV cache.",
    )
    sync.add_argument(
        "--out",
        required=True,
        type=pathlib.Path,
        metavar="DIR",
        help="Target directory where Tables.tab and Fields.tab will be written.",
    )
    sync.add_argument(
        "--workbook",
        default="KXSHelperREST",
        help="Helper workbook name (default: KXSHelperREST).",
    )
    sync.add_argument(
        "--scenario",
        default=None,
        help="Optional scenario name override (defaults to configured default_scenario).",
    )
    sync.add_argument(
        "--scope",
        choices=("Public", "Private"),
        default="Public",
        help="Scenario scope when --scenario is specified (default: Public).",
    )
    sync.add_argument(
        "--page-size",
        type=int,
        default=2000,
        help="Worksheet pagination page size (default: 2000).",
    )
    sync.add_argument(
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


def _cmd_doctor(*, live: bool, as_json: bool) -> int:
    config = MaestroConfig.from_env()
    packaged = DataModel.from_package()

    live_ok: bool | None = None
    if live:
        with _create_client(config) as client:
            client.get_json(f"{client.base_url}/integration/V1/bulk/tableorder")
        live_ok = True

    safe_url = redact_url(config.base_url) or config.base_url
    scenario_label = f"{config.default_scenario.scope}::{config.default_scenario.name}"
    report: dict[str, Any] = {
        "ok": True,
        "version": __version__,
        "base_url": safe_url,
        "auth_type": type(config.auth).__name__,
        "default_scenario": scenario_label,
        "connect_timeout": config.connect_timeout,
        "read_timeout": config.read_timeout,
        "max_connections": config.max_connections,
        "max_retries": config.max_retries,
        "verify_ssl": config.verify_ssl,
        "packaged_model_tables": len(packaged),
        "packaged_model_namespaces": len(packaged.namespaces),
        "live_checked": live,
        "live_ok": live_ok,
    }
    if as_json:
        print(json.dumps(report, indent=2))
        return 0

    print(f"maestro-py {__version__} doctor: OK")
    print(f"  Base URL: {safe_url}")
    print(f"  Auth: {type(config.auth).__name__}")
    print(f"  Default Scenario: {scenario_label}")
    print(f"  Packaged Model: {len(packaged)} tables across {len(packaged.namespaces)} namespaces")
    if live:
        print("  Live Probe: OK (GET /integration/V1/bulk/tableorder)")
    return 0


def _cmd_model_tables(
    model: DataModel,
    *,
    namespace: str | None,
    search: str | None,
    as_json: bool,
) -> int:
    matched = model.find_tables(namespace=namespace, search=search)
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


def _cmd_model_sync(
    *,
    out_dir: pathlib.Path,
    workbook: str,
    scenario: str | None,
    scope: Scope,
    page_size: int,
    as_json: bool,
) -> int:
    config = MaestroConfig.from_env()
    target_scenario = ScenarioRef(name=scenario, scope=scope) if scenario is not None else None
    with _create_client(config) as client:
        model = DataModel.from_workbook(
            client,
            workbook=workbook,
            scenario=target_scenario,
            page_size=page_size,
        )
    written = model.to_directory(out_dir)
    summary = {
        "output_dir": str(written),
        "workbook": workbook,
        "table_count": len(model),
        "namespace_count": len(model.namespaces),
    }
    if as_json:
        print(json.dumps(summary, indent=2))
        return 0

    print(
        f"Synced {len(model)} tables ({len(model.namespaces)} namespaces) "
        f"from {workbook} to {written}"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "doctor":
        try:
            return _cmd_doctor(live=args.live, as_json=args.as_json)
        except (MaestroError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "model":
        if args.model_command is None:
            model_parser: argparse.ArgumentParser = args._model_parser
            model_parser.print_help()
            return 0
        try:
            if args.model_command == "sync":
                return _cmd_model_sync(
                    out_dir=args.out,
                    workbook=args.workbook,
                    scenario=args.scenario,
                    scope=args.scope,
                    page_size=args.page_size,
                    as_json=args.as_json,
                )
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
        except (MaestroError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
