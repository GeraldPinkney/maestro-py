#!/usr/bin/env python3
"""One-shot / Copier project bootstrapper for agentic-python-template.

Renames the placeholder project (`my-project` / `my_package`), updates metadata,
optionally removes disabled overlays (Docker, repo boundary, golden fixtures,
Antigravity hooks), resets CHANGELOG.md, and optionally cleans up template-only
files (`copier.yml`, `scripts/bootstrap.py`, `tests/test_bootstrap.py`).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import sys
from collections.abc import Sequence

_VALID_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_VALID_PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_TEXT_TARGETS = (
    "AGENTS.md",
    "README.md",
    "CONTRIBUTING.md",
    "pyproject.toml",
    "Dockerfile",
    "docker-compose.yml",
    ".github/workflows/ci.yml",
    ".agents/rules/python-style.md",
    ".agents/skills/github-tracking/SKILL.md",
    "docs/architecture.md",
    "tests/test_smoke.py",
    "tests/test_docker_overlay.py",
)

_FRESH_CHANGELOG = """# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Initial project setup.
"""


def _remove_path(path: pathlib.Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def _replace_in_file(path: pathlib.Path, replacements: list[tuple[str, str]]) -> None:
    if not path.is_file():
        return
    original = path.read_text(encoding="utf-8")
    updated = original
    for old, new in replacements:
        updated = updated.replace(old, new)
    if updated != original:
        path.write_text(updated, encoding="utf-8", newline="\n")


def _remove_ci_step(ci_path: pathlib.Path, step_name: str) -> None:
    if not ci_path.is_file():
        return
    lines = ci_path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    skipping = False
    for line in lines:
        if line.strip() == f"- name: {step_name}":
            skipping = True
            if out and out[-1] == "":
                out.pop()
            continue
        if skipping:
            if line.startswith("      - ") or (line and not line.startswith("        ")):
                skipping = False
            else:
                continue
        out.append(line)
    ci_path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")


def _update_allowlist(
    root: pathlib.Path,
    *,
    package_name: str,
    drop_keys: set[str],
) -> None:
    allowlist_path = root / "tests" / "repo_boundary_allowlist.json"
    if not allowlist_path.is_file():
        return
    raw: dict[str, object] = json.loads(allowlist_path.read_text(encoding="utf-8"))
    updated: dict[str, object] = {}
    for key, value in raw.items():
        if key in drop_keys:
            continue
        new_key = key.replace("src/my_package/", f"src/{package_name}/")
        if isinstance(value, dict):
            new_val = {
                k: (v.replace("my_package", package_name) if isinstance(v, str) else v)
                for k, v in value.items()
            }
            updated[new_key] = new_val
        else:
            updated[new_key] = value
    allowlist_path.write_text(
        json.dumps(updated, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def bootstrap(
    root: pathlib.Path,
    *,
    project_name: str,
    package_name: str,
    github_owner: str,
    description: str,
    include_docker: bool = True,
    include_repo_boundary: bool = True,
    include_golden_fixtures: bool = True,
    include_agent_hooks: bool = True,
    cleanup_template_files: bool = False,
) -> None:
    """Customize a template checkout in-place."""
    if not _VALID_PROJECT_RE.match(project_name):
        raise ValueError(f"Invalid --project-name {project_name!r}: expected kebab-case [a-z0-9-]")
    if not _VALID_PACKAGE_RE.match(package_name):
        raise ValueError(f"Invalid --package-name {package_name!r}: expected snake_case [a-z0-9_]")

    # 1. Rename src/my_package -> src/<package_name>
    old_pkg_dir = root / "src" / "my_package"
    new_pkg_dir = root / "src" / package_name
    if old_pkg_dir.is_dir() and old_pkg_dir != new_pkg_dir:
        old_pkg_dir.rename(new_pkg_dir)

    replacements = [
        ("Starter Python project scaffolded from agentic-python-template.", description),
        ("Starter CLI scaffolded from agentic-python-template.", description),
        ("GeraldPinkney/my-project", f"{github_owner}/{project_name}"),
        ("my-project", project_name),
        ("my_package", package_name),
    ]

    for rel in _TEXT_TARGETS:
        _replace_in_file(root / rel, replacements)

    # Also update files inside the renamed package directory.
    if new_pkg_dir.is_dir():
        for py_file in new_pkg_dir.rglob("*.py"):
            _replace_in_file(py_file, replacements)

    ci_path = root / ".github" / "workflows" / "ci.yml"
    drop_allowlist_keys: set[str] = set()

    # 2. Toggle optional overlays
    if not include_docker:
        for rel in (
            "Dockerfile",
            ".dockerignore",
            "docker-compose.yml",
            "tests/test_docker_overlay.py",
        ):
            _remove_path(root / rel)
        drop_allowlist_keys.add("tests/test_docker_overlay.py")

    if not include_golden_fixtures:
        for rel in (
            "tests/fixture_checksums.sha256",
            "tests/test_fixture_integrity.py",
            "tests/fixtures",
        ):
            _remove_path(root / rel)
        _remove_ci_step(ci_path, "Verify golden fixture integrity")
        drop_allowlist_keys.add("tests/test_fixture_integrity.py")

    if not include_agent_hooks:
        for rel in (".agents/hooks.json", ".agents/hooks", "tests/test_agent_hooks.py"):
            _remove_path(root / rel)
        _replace_in_file(ci_path, [(" .agents/hooks", "")])
        _replace_in_file(root / "AGENTS.md", [(" .agents/hooks", "")])
        drop_allowlist_keys.update({".agents/hooks/guard_pretool.py", "tests/test_agent_hooks.py"})

    if cleanup_template_files:
        for rel in ("copier.yml", "scripts/bootstrap.py", "tests/test_bootstrap.py"):
            _remove_path(root / rel)
        drop_allowlist_keys.update({"scripts/bootstrap.py", "tests/test_bootstrap.py"})
        scripts_dir = root / "scripts"
        if scripts_dir.is_dir() and not any(scripts_dir.iterdir()):
            scripts_dir.rmdir()
            _replace_in_file(ci_path, [(" scripts", "")])
            _replace_in_file(root / "AGENTS.md", [(" scripts", "")])

    if not include_repo_boundary:
        for rel in ("tests/test_repo_boundary.py", "tests/repo_boundary_allowlist.json"):
            _remove_path(root / rel)
        _remove_ci_step(ci_path, "Repo boundary check")
    else:
        _update_allowlist(root, package_name=package_name, drop_keys=drop_allowlist_keys)

    # 3. Reset CHANGELOG.md for the newly scaffolded project
    changelog = root / "CHANGELOG.md"
    if changelog.is_file():
        changelog.write_text(_FRESH_CHANGELOG, encoding="utf-8", newline="\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bootstrap a repository created from agentic-python-template."
    )
    parser.add_argument(
        "--root", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        "--project-name", required=True, help="Kebab-case project/repo name (e.g. my-service)."
    )
    parser.add_argument(
        "--package-name",
        help="Snake-case Python package name (default: derived from --project-name).",
    )
    parser.add_argument(
        "--github-owner", default="GeraldPinkney", help="GitHub owner or organization."
    )
    parser.add_argument(
        "--description",
        default="Python project scaffolded from agentic-python-template.",
        help="Short project description.",
    )
    parser.add_argument("--no-docker", action="store_true", help="Remove optional Docker overlay.")
    parser.add_argument(
        "--no-repo-boundary", action="store_true", help="Remove repo boundary gate."
    )
    parser.add_argument(
        "--no-golden-fixtures", action="store_true", help="Remove golden fixture gate."
    )
    parser.add_argument("--no-agent-hooks", action="store_true", help="Remove Antigravity hooks.")
    parser.add_argument(
        "--cleanup-template-files",
        action="store_true",
        help="Delete template-only files (copier.yml, bootstrap.py, test_bootstrap.py).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    pkg_name = args.package_name or args.project_name.replace("-", "_")
    bootstrap(
        args.root.resolve(),
        project_name=args.project_name,
        package_name=pkg_name,
        github_owner=args.github_owner,
        description=args.description,
        include_docker=not args.no_docker,
        include_repo_boundary=not args.no_repo_boundary,
        include_golden_fixtures=not args.no_golden_fixtures,
        include_agent_hooks=not args.no_agent_hooks,
        cleanup_template_files=args.cleanup_template_files,
    )
    print(f"Bootstrapped {args.project_name} ({pkg_name}) in {args.root.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
