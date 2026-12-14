# ADR-003: Frontend as a build-free SPA served by FastAPI

## Status
Accepted (2026-12-27)

## Context
The npm registry is blocked by the corporate proxy, so Next.js/shadcn cannot be installed or
built here. The spec requires a polished enterprise frontend wired to working APIs —
explicitly not fabricated static dashboards.

## Decision
The frontend is a dependency-free single-page application (vanilla ES modules + hand-rolled
component helpers + a small chart renderer over SVG) served by FastAPI at `/app`. It calls
only live backend APIs; every number rendered comes from the database or the live
orchestrator. When npm is available, a Next.js port is straightforward because the backend
is fully REST + typed.

## Consequences
- Zero build step: `python -m resolveops.app` serves API + UI on one port.
- All eight spec'd pages are implemented against real endpoints; screenshots for the README
  are taken from the running app.
- Trade-off accepted: less component polish than shadcn; portability documented.
