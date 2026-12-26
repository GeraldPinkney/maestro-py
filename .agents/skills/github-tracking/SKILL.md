---
name: github-tracking
description: >-
  Manages GitHub Issues, branches, pull requests, CI checks, and rebase-merges
  via the gh CLI. Use when inspecting backlog priorities, creating issues,
  opening/merging PRs, watching CI, or closing completed work.
---

# GitHub Issues & PR Workflow

Use the `gh` CLI to keep GitHub Issues, branches, and PRs synchronized with local work.
Target repository: `GeraldPinkney/maestro-py` (auto-detected by `gh` from the `origin` remote).

## Prerequisites Check
```bash
gh auth status
```

## Common Operations

### 1. Inspect Open Issues & PRs
```bash
gh issue list --state open
gh pr list --state open
```

### 2. Create an Issue
Structure the body using `.github/ISSUE_TEMPLATE/task.md` (or `bug.md`).

> **Cross-platform quoting rule:** Always pipe multiline issue/PR/comment bodies via stdin using `--body-file -` instead of `--body "..."` so quoting works cleanly on both Bash and PowerShell.

**Bash / zsh:**
```bash
gh issue create --title "<concise title>" --body-file - <<'EOF'
<body following .github/ISSUE_TEMPLATE/task.md>
EOF
```

**PowerShell:**
```powershell
@'
<body following .github/ISSUE_TEMPLATE/task.md>
'@ | gh issue create --title "<concise title>" --body-file -
```

### 3. Start Work on an Issue
```bash
gh issue view <ISSUE_NUMBER>
git checkout -b issue-<ISSUE_NUMBER>-<short-slug>
```

### 4. Finish & Ship Work (After Explicit User Approval or Session Autonomous Mode)
1. Verify all local gates pass (`AGENTS.md` / `issue-tdd-workflow`):
   ```bash
   uv run python tests/test_fixture_integrity.py
   uv run python tests/test_repo_boundary.py
   uv run ruff check src tests .agents/hooks
   uv run ruff format --check src tests .agents/hooks
   uv run mypy src
   uv run pytest
   ```
2. Push the branch to `origin` and open a PR following `.github/PULL_REQUEST_TEMPLATE.md`:
   ```bash
   git push -u origin <BRANCH_NAME>
   gh pr create --base main --head <BRANCH_NAME> --title "<conventional commit title>" --body-file - <<'EOF'
   ## Linked Issue
   Closes #<ISSUE_NUMBER>
   ...
   EOF
   ```
3. Watch GitHub Actions CI until green:
   ```bash
   gh pr checks <PR_NUMBER> --watch --fail-fast
   ```
   *(If a scoped token lacks GraphQL `statusCheckRollup` access, watch the workflow run via `gh run list --branch <BRANCH_NAME> --limit 1` and `gh run watch <RUN_ID> --exit-status`.)*
4. Rebase-merge the PR, delete the branch, and post a concise summary comment:
   ```bash
   gh pr merge <PR_NUMBER> --rebase --delete-branch
   printf '%s\n' "Merged via #<PR_NUMBER> (CI passed). <concise summary>" | gh issue comment <ISSUE_NUMBER> --body-file -
   ```
5. Sync local `main` and verify the issue is `CLOSED`:
   ```bash
   gh issue view <ISSUE_NUMBER> --json number,state,title
   git checkout main && git pull --ff-only origin main
   git status --short && git branch
   ```

## Guardrails
- Never push commits, open PRs, merge PRs, or close issues without explicit user confirmation unless the user explicitly enabled **session autonomous mode** for the current session (set `ALLOW_AUTONOMOUS_SHIP=1` in `.agents/hooks/guard_pretool.py` when applicable; force-pushes and `git reset --hard` remain permanently gated).
