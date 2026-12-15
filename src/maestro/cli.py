"""Command-line entry point wired via `[project.scripts]` in pyproject.toml."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from maestro import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="maestro-py",
        description="Modern Python client library for Kinaxis Maestro (formerly RapidResponse).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    hello = sub.add_parser("hello", help="Print a greeting.")
    hello.add_argument("--name", default="world", help="Name to greet (default: world).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "hello":
        print(f"Hello, {args.name}!")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
