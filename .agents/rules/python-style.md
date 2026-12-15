---
trigger: glob
globs: "**/src/**/*.py"
description: "Python implementation conventions: strict typing, fail-loud errors, time injection, and structured logging."
---

# Python Code Conventions

- **Strict typing:** All functions and methods under `src/` must carry full type annotations and pass `uv run mypy src` (`strict = true`). Prefer `from __future__ import annotations`.
- **Fail loud, never fabricate:** Never swallow exceptions to return silent placeholder values. Raise specific, contextual exceptions or return explicit typed results.
- **Time & timezones:** Store and log timestamps in UTC (`datetime.now(datetime.UTC)`). Inject clocks (`now=` / `today=`) into domain logic instead of calling `datetime.now()` deep inside functions so behaviour is deterministic in tests.
- **Explicit encoding & resource hygiene:** Always pass `encoding="utf-8"` for text I/O and close every file, socket, and DB connection via context managers (`with` / `try...finally`).
- **Logging:** Emit structured JSONL events via `my_package.logging_utils` (or `logging`) instead of bare `print()` calls in library modules. Keep CLI entry points thin and wired via `[project.scripts]` in `pyproject.toml`.
- **Clean imports:** Importing any module in `src/` must have zero side effects (no network calls, no file writes, no stderr output).
