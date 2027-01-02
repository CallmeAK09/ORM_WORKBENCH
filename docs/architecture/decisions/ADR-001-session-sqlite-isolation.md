# ADR-001: Per-Session Isolated SQLite Databases

- **Status:** Accepted
- **Date:** 2026-12-30

## Context
ORM Workbench lets anonymous users create custom Django models and mutate default `Author`, `Book`, and `Library` tables without registration. Sharing one database caused cross-user data corruption and model collisions.

## Decision
Use a dedicated SQLite database per Django browser session stored at `SESSION_DB_DIR/session_<sha256[:32]>/session.db` with `0700`/`0600` permissions, while keeping Django framework state (`django_session`, `auth`, `admin`) in `DATABASES["default"]`. Route compiler models via a `ContextVar`-backed `SessionDatabaseRouter`.

## Consequences
- Strong data isolation between sessions without requiring user accounts or provisioning per-user PostgreSQL databases.
- Trivial session reset (`rmtree` + re-seed) and scheduled expiration cleanup (`cleanup_session_dbs`).
- Symlink checks and per-session directories prevent sibling visibility and symlink attacks.

