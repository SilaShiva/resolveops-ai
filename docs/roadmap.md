# ResolveOps AI — Implementation Roadmap

## Verified environment constraints (2026-12-27)

| Constraint | Finding | Consequence |
|---|---|---|
| Docker | Not installed | Compose + multi-stage Dockerfiles **shipped as artifacts**; tested runtime is native Windows |
| Postgres / Redis | Not installed locally | SQLAlchemy async over **SQLite (aiosqlite)** with Postgres swap via config; fakeredis for cache/queue tests |
| LLM APIs | All direct LLM endpoints proxy-blocked (403/000) | Model gateway has **deterministic mock provider as tested default**; OpenAI/Anthropic adapters activate with credentials |
| npm registry | Blocked by corporate proxy (403) | Frontend = **server-rendered SPA served by FastAPI** (no build step), fully wired to live APIs |
| MCP SDK | Official `mcp` 2.4.1 installed; **2.x API differs from 1.x** (MCPServer, in-memory transport verified) | All MCP code written against verified 2.4.1 API; client↔server roundtrip smoke-tested before build |
| Python | 3.14.7 | Deps pinned and import-verified (jose, bcrypt, passlib OK on 3.14) |

## Phase plan (vertical slice)

- [x] **Phase 0 — Environment verification.** Deps installed; MCP in-memory roundtrip proven; registries probed.
- [ ] **Phase 1 — Customer discovery doc, ADRs, synthetic data generator (10k customers / 50k orders, seeded, edge cases), schema + DB layer, seed script.**
- [ ] **Phase 2 — Auth (JWT, RBAC, tenant isolation), core CRUD APIs, MCP servers (orders, payments, knowledge, support, analytics) + platform MCP client with allowlists/risk classes.**
- [ ] **Phase 3 — Model gateway (mock default, OpenAI/Anthropic adapters), orchestrator state machine, knowledge/investigation/resolution agents, hybrid RAG (BM25 + vectors + RRF + rerank).**
- [ ] **Phase 4 — Guardrails (input/output/retrieval/tool), deterministic policy engine, human approval workflow with bound tokens.**
- [ ] **Phase 5 — Evaluation framework: 100+ versioned cases, deterministic + LLM-judge evaluators, retrieval + agent + safety metrics, reports.**
- [ ] **Phase 6 — Observability (traces, cost, audit), analytics module, enterprise frontend (8 pages, live APIs).**
- [ ] **Phase 7 — Docker/Terraform artifacts, GitHub Actions CI, load smoke, final repo audit, README + docs suite.**

## Non-negotiables

- No fabricated metrics: every number in docs/reports traces to a script output committed in-repo.
- Deterministic enforcement of security decisions (never LLM-enforced).
- All financial operations simulated by default; write-tools require bound, server-verified approval tokens.
- Working vertical slice before breadth.
