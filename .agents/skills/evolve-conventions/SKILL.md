---
name: evolve-conventions
description: >-
  Captures repeated agent mistakes, code-review lessons, or architectural
  decisions into the smallest durable artifact (a test, hook, glob-scoped rule,
  ADR, or AGENTS.md line). Use after a tricky bug fix, post-mortem, or review
  finding so the same failure cannot recur.
---

# Evolve Repository Conventions

Turn hard-won lessons into durable, low-token guardrails without bloating always-on context.

## 1. Choose the Strongest Fitting Mechanism

Pick the **highest** row in this table that cleanly enforces the lesson:

| Mechanism | Use When | Where It Lives |
| :--- | :--- | :--- |
| **Automated test or lint rule** | The invariant can be verified deterministically (imports, checksums, schema, resource leaks, boundary). | `tests/test_*.py` or `pyproject.toml` (`[tool.ruff]`) |
| **Lifecycle hook** | A dangerous tool call must be blocked or gated before execution. | `.agents/hooks/guard_pretool.py` + `tests/test_agent_hooks.py` |
| **Glob-scoped rule** | A convention applies only when touching specific directories or file types. | `.agents/rules/<topic>.md` (`trigger: glob`, leading `**/`) |
| **Skill / reference update** | A multi-step workflow or pre-mortem check needs an extra step. | `.agents/skills/<skill>/SKILL.md` or `references/` |
| **Architecture Decision Record** | A lasting design trade-off needs rationale so future contributors don't reverse it. | `docs/adr/NNNN-<slug>.md` (indexed in `docs/adr/README.md`) |
| **`AGENTS.md` (last resort)** | A constraint affects *every* session repo-wide and was missed more than once. | `AGENTS.md` (1–2 imperative lines, never a paragraph) |

## 2. Anti-Bloat Discipline
- Add a rule only after a concrete failure or repeated review finding.
- Keep one source of truth per invariant; link instead of duplicating.
- Prune dead weight whenever a prose rule is promoted into a test or linter.
- Never put dated operational snapshots or hand-maintained file trees in `AGENTS.md`.
