# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Initial project setup from `agentic-python-template`.
- Architecture overview (`docs/architecture.md`), ADR-0001 (`docs/adr/0001-library-architecture-and-api-design.md`), and incremental legacy migration guide (`docs/migration-from-legacy.md`).
- Typed `MaestroError` exception hierarchy (`src/maestro/exceptions.py`) and immutable core domain models (`src/maestro/models.py`).
- Sync-first `MaestroClient` and `MaestroConfig` (`src/maestro/client.py`) backed by `httpx`, with `BasicAuth` and thread-safe cached `OAuth2ClientCredentialsAuth` (`src/maestro/auth.py`).
- Opt-in live local Maestro integration test harness (`.env.example`, `live_maestro_client` fixture, `tests/test_integration_client.py`).
