# ADR-001: Native-Windows runtime for development; Docker/Terraform shipped as artifacts

## Status
Accepted (2026-12-27)

## Context
The development machine has no Docker daemon, no local Postgres/Redis, and a corporate
proxy that blocks npm registry and direct LLM APIs. The spec asks for Docker Compose
deployment and a Postgres/pgvector stack.

## Decision
1. **Shipped but not run here:** multi-stage Dockerfiles, docker-compose.yml (Postgres +
   pgvector + Redis + backend), and Terraform for AWS are committed as deployment artifacts.
2. **Tested runtime is native Windows:** SQLAlchemy async with SQLite/aiosqlite as the
   default local database; Postgres is a config swap (`DATABASE_URL`), and the SQL layer
   avoids SQLite-incompatible constructs. Cache/queue paths use an interface with a
   fakeredis-backed implementation for tests and a redis-backed one for compose.
3. **Vectors:** embedding service is interface-based; the local default uses a deterministic
   hashing vectorizer with cosine similarity in SQL/Python; pgvector is the compose path.

## Consequences
- Every runtime claim in the README reflects the native path; the compose path is documented
  as the reference deployment, not as something exercised on this machine.
- CI (GitHub Actions) runs the test suite on Linux against SQLite, so the SQL portability
  claim is exercised on two platforms.
- Risk: drift between the compose path and reality is mitigated by pinning image versions
  and keeping the compose file minimal.
