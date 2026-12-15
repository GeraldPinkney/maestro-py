# Architecture Overview

> Replace this starter overview with your system's components, data flow, and operational boundaries after bootstrapping.

## Package Layout

- `src/my_package/` — importable library and CLI (`[project.scripts]` entrypoint `my-project`).
- `tests/` — pytest unit/contract suites, `conftest.py` isolation & `ResourceWarning` gate, golden fixture manifest, and repository boundary manifest.
- `scripts/` — developer and template automation helpers.
- `docs/adr/` — Architecture Decision Records (`0000-template.md`).
- `docs/reviews/` — dated, immutable code reviews linked to follow-up issues.
- `.agents/` — Antigravity rules (`rules/`), skills (`skills/`), and `PreToolUse` safety hooks (`hooks.json`, `hooks/guard_pretool.py`).

## Design Invariants

1. **Deterministic & testable core:** Pure domain logic accepts injected clocks (`now=`/`today=`) and explicit inputs with no hidden global state.
2. **Clean packaging:** Console commands live in `[project.scripts]` in `pyproject.toml`; no `sys.path` mutations in application code.
3. **Structured observability:** Use `my_package.logging_utils.log_event()` for UTC JSONL records rather than unstructured stdout prints.
4. **Executable governance:** Critical invariants (fixture integrity, tracked script ownership, import cleanliness, resource hygiene) are enforced by automated tests and CI rather than prose alone.
