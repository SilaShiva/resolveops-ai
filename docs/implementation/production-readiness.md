# Production Readiness Checklist

Honest state at the end of the vertical slice. ✅ = implemented + verified;
🟡 = shipped but not exercised on the dev machine; ❌ = not done (documented).

## Application
- ✅ Functional enterprise app (API + console, 23 routes)
- ✅ End-to-end agentic workflows (checkpointed state machine)
- ✅ MCP client↔server over official SDK 2.4.1 (in-memory, tested)
- 🟡 MCP streamable-HTTP transport (compose path; CallContext is transport-agnostic)
- ✅ Hybrid RAG with version-aware, role-filtered retrieval
- ✅ Guardrails (input/retrieval/tool/output) — deterministic
- ✅ Deterministic compliance gate (financial actions)
- ✅ Human approvals: bound tokens, TTL, single-use, replay-blocked
- ✅ Multi-tenant isolation (2 tenants, distinct policies)
- ✅ Observability: traces, token/cost accounting, audit log, security events
- ❌ OTLP export to external collector (env-gated stub only)
- ❌ Prometheus/Grafana dashboards (metrics exposed in app; scraping not wired)

## Quality
- ✅ 87 pytest tests (security, MCP integration, RAG, API, orchestrator, gateway)
- ✅ 101-case evaluation suite; gates ALL PASS; zero-tolerance security gate
- ✅ Deterministic CI (GitHub Actions, py3.12 + py3.14 matrix, eval gates)
- 🟡 E2E browser automation (console verified by HTTP checks, not Playwright)
- ❌ Load testing (locust/k6) — latencies measured single-user only
- 🟡 Failure injection beyond unit level (circuit breaker/timeout logic unit-tested; chaos runs not performed)

## Security
- ✅ JWT authn, RBAC, tenant isolation (tested)
- ✅ Server-side tool authorization + approval-token binding (tested)
- ✅ PII redaction/leak prevention (tested)
- ✅ Threat model (STRIDE × OWASP LLM) with covering tests
- ❌ External penetration test / dependency audit run (scan-on-push configured in Terraform; not executed here)
- ❌ RS256/OIDC integration (HS256 documented as a prod gap)

## Deployment
- ✅ Container stack verified on Podman 6.2.1 (pgvector Postgres + backend; seeding,
  API, MCP, approvals, metrics via scripts/verify_podman_stack.py)
- 🟡 Terraform AWS reference (shipped; never applied — no paid infra)
- ✅ .env.example with all knobs; deterministic seeds; tiny/demo/full datasets
- ✅ Health/readiness endpoints
- ✅ Dual-backend SQL exercised: SQLite (tests/evals) + Postgres (container run)
- ❌ Alembic migrations (create_all used; migrations deferred)
- ❌ Background task queue (fakeredis tested; not wired into app runtime)

## Documentation
- ✅ README with verified-claims table + limitations
- ✅ Discovery report, onboarding playbook, architecture (8 Mermaid diagrams),
  ADR-001..005, threat model, evaluation report, cost/ROI, incident runbook,
  demo scripts
- ❌ Load-test report (no load test), resume bullets, LinkedIn post
  (deliberately left for the user to write in their own voice)
