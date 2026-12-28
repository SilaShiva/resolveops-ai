# ADR-001: Native-Windows runtime for development; Podman-verified container stack; Terraform shipped as artifact

## Status
Accepted (2026-12-27; updated 2026-12-28 after Podman verification)

## Context
The development machine has no Docker daemon, no local Postgres/Redis, and a corporate
proxy that blocks npm registry and direct LLM APIs. The spec asks for Docker Compose
deployment and a Postgres/pgvector stack.

## Decision
1. **Container stack verified on Podman** (2026-12-28): podman 6.2.1 +
   podman-compose 1.6 with a WSL2 machine runs the compose stack (pgvector
   Postgres 16 + backend image) end-to-end — seeding, API, MCP, approvals,
   metrics all verified via `scripts/verify_podman_stack.py`. Docker Compose
   remains an interchangeable runtime (same compose file).
2. **Tested runtime is native Windows:** SQLAlchemy async with SQLite/aiosqlite as the
   default local database; Postgres is a config swap (`DATABASE_URL`), and the SQL layer
   avoids SQLite-incompatible constructs. Both backends are exercised: SQLite in unit/eval
   runs, Postgres in the container verification. (Postgres surfaced a real seeder bug
   SQLite had masked — FK flush ordering — now fixed; the dual-backend claim is what caught it.)
3. **Vectors:** embedding service is interface-based; the local default uses a deterministic
   hashing vectorizer with cosine similarity in SQL/Python; pgvector is the container path.

## Consequences
- Runtime claims in the README distinguish: native-Windows path (primary dev),
  Podman-verified container path (deployment reference), Terraform (shipped,
  never applied).
- The corporate proxy poisons docker.io DNS inside the WSL machine (fake IP);
  verification required pinning real registry IPs in the VM's /etc/hosts
  (user-approved; documented in README).
- Risk: drift between the container path and reality is mitigated by the
  verification script committed in-repo.
