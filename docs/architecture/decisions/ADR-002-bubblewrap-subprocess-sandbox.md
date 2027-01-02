# ADR-002: Bubblewrap Namespace Isolation with Subprocess Fallback

- **Status:** Accepted
- **Date:** 2026-12-31

## Context
In-process `exec()` / `eval()` allowed reverse-relation descriptor collisions, worker hangs, memory exhaustion, and shared security context with Django secrets. Plain host-UID subprocesses still allowed reading `.env`, `/etc/passwd`, sibling session DBs, and accessing network sockets if a Python sandbox bypass occurred.

## Decision
Execute all untrusted compiler operations (`save_models`, `execute_query`, custom-model `inspect`) in a short-lived Python `-I` worker wrapped in Bubblewrap (`bwrap --unshare-all --die-with-parent --clearenv`) mounting only read-only runtime/compiler files and the single active session directory at `/sandbox_db`, combined with POSIX `rlimit`s, AST/builtin guards, and SQLite `set_authorizer`. Retain a `subprocess` fallback for hosts without `bwrap` (local dev/Windows), and expose `SANDBOX_BACKEND=bwrap` for fail-closed Linux production.

## Consequences
- Kernel-level mount and network isolation with zero Docker-daemon dependency and no Docker socket risk.
- Eliminates shared reverse-relation descriptor collisions across sessions completely.
- Modest per-request startup overhead (~0.2–0.5s).
- Shares the host Linux kernel; gVisor/Firecracker remains recommended for hostile internet-scale multi-tenancy.

