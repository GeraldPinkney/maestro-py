# Security Policy

## Secrets & Credentials

- Never commit `.env*` secret files, API keys, tokens, or private keys to this repository.
- Only commit sanitized templates such as `.env.example`.
- Local `.pre-commit-config.yaml` includes `gitleaks`, and `.agents/hooks/guard_pretool.py` blocks agent edits to `.env*` secret files.

## Dependency Security

- Dependencies are pinned in `uv.lock`.
- GitHub Actions CI runs `pip-audit` on every push and pull request.
- Dependabot opens weekly update PRs for both `uv` dependencies and GitHub Actions.

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately via GitHub Security
Advisories (the **Security → Report a vulnerability** tab on this repository)
rather than opening a public issue.
