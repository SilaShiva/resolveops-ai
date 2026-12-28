# ResolveOps AI

**Enterprise agentic AI platform for customer operations** — investigation, policy-grounded
resolutions, guarded tool execution, and human approvals, built on the official
Model Context Protocol.

> **Honest scope note (read this first).** This is a portfolio-grade vertical slice
> built and *verified on a locked-down corporate Windows machine*: no Docker daemon,
> no local Postgres/Redis, npm registry and direct LLM APIs blocked by the proxy.
> Everything stated as working below **was executed on that machine** (87 pytest
> tests, a 101-case evaluation suite, live MCP client↔server sessions, a full
> refund-approval lifecycle). The Docker Compose stack and Terraform are **shipped
> as artifacts, not run here** (ADR-001). LLM-answer quality with a real model was
> **not** measured (ADR-002); the deterministic pipeline is what's evaluated.
> No metric in this README is fabricated.

## The business problem

A mid-market e-commerce support operation (synthetic customer "Meridian Commerce")
handles ~4,800 requests/day across orders, payments, refunds, and delivery
exceptions. Agents spend most of a case's time on investigation toil across five
systems; policy drift causes inconsistent outcomes; refunds wait on a shared
approval inbox. Full discovery report:
[docs/customer_discovery/discovery-report.md](docs/customer_discovery/discovery-report.md).

## What actually works (verified)

| Capability | Evidence |
|---|---|
| 5 MCP servers (orders, payments, knowledge, support, analytics) with 23 tools | live `list_tools` + `call_tool` over SDK 2.4.1 in-memory transport (`scripts/smoke_mcp_all.py`) |
| Server-side tool authorization: risk classes, role ceilings, tenant scoping, per-tenant rate limits, circuit breakers, secure error mapping | `tests/test_mcp.py`, `tests/test_security.py` |
| Agentic orchestrator: classify → retrieve → plan → investigate → resolve → **deterministic compliance gate** → respond | `scripts/smoke_pipeline.py`, `tests/test_orchestrator.py` |
| Hybrid RAG: structure-aware chunking, BM25 + cosine → RRF fusion → rerank; version-aware, role-filtered, checksum-dedup ingestion | `tests/test_rag.py` |
| Guardrails: direct + indirect injection detection, PII redaction, output PII/unsupported-amount/invalid-citation blocking | `tests/test_security.py` |
| Human approval workflow: HMAC tokens bound to (approval_id, tenant, tool, params), TTL, single-use, replay-blocked | `tests/test_api.py::test_full_lifecycle` |
| **Zero unauthorized financial actions** — deterministic gate, not model judgment | `tests/test_security.py::TestComplianceGate` + zero-tolerance eval gate |
| Tenant isolation (2 tenants, distinct policies, no cross-tenant reads) | `tests/test_api.py::TestTenantIsolation` |
| 101-case evaluation suite with enforced quality gates | `python scripts/run_evals.py` → 100%, all gates PASS |
| Enterprise console (8 pages) wired to live APIs | served at `/app`, screenshots below |
| **Containerized stack on Podman** (Postgres+pgvector, backend) — full API verified end-to-end | `scripts/verify_podman_stack.py` |
| JWT auth + RBAC (admin/supervisor/agent/auditor) | `tests/test_api.py::TestRBAC` |
| Observability: per-step traces, cost/token accounting, audit log, security events | `tests/test_api.py`, `/app` Observability page |
| ROI analytics with labeled projections | `/api/analytics/business-impact` |

## Quick start (native, no Docker — the tested path)

```powershell
git clone https://github.com/SilaShiva/resolveops-ai && cd resolveops-ai
python -m venv .venv
.venv\Scripts\pip install fastapi "uvicorn[standard]" pydantic pydantic-settings `
    sqlalchemy aiosqlite httpx pytest pytest-asyncio "python-jose[cryptography]" `
    "passlib[bcrypt]" python-multipart "mcp>=2.0" numpy faker fakeredis greenlet

# seed demo data (2 tenants, edge cases, versioned policies) — ~1 min
python -m resolveops.data.generator

# run the console + API
python -m uvicorn resolveops.api.app:app --port 8400
# open http://127.0.0.1:8400/app
# sign in: admin@meridian.test / resolveops-demo-password
```

Tests and evals:

```bash
python -m pytest tests/ -q          # 87 tests
python scripts/run_evals.py         # 101 eval cases, quality gates
python scripts/smoke_pipeline.py    # end-to-end demo cases
```

Zero credentials required: the default model provider is deterministic mock mode
(clearly labeled in the UI). OpenAI/Anthropic adapters activate with
`LLM_PROVIDER=openai` + `OPENAI_API_KEY` (see `.env.example`).

## Reference deployment (Podman — verified working)

```bash
# Podman 6+ with podman-compose (Docker Compose works identically)
podman machine init && podman machine start
pip install podman-compose   # or use `podman compose` with a provider

podman build -f infrastructure/docker/Dockerfile -t localhost/resolveops-backend:latest .
podman-compose up -d

# seed the Postgres DB (first run) and restart the backend
podman exec resolveops-ai_backend_1 python -m resolveops.data.generator
podman-compose restart backend

# verify end-to-end on the container stack
python scripts/verify_podman_stack.py
# Postgres 16 + pgvector + backend, healthchecked, non-root container
```

**Verified on Podman 6.2.1 / podman-compose 1.6** (WSL2 machine, Postgres
backend): health checks, JWT auth, tenant isolation, all 5 MCP servers with
live discovery, agentic runs, injection blocking, approval workflow, command
center metrics — all green against the containerized stack
(`scripts/verify_podman_stack.py`).

Corporate-network note: if the VM's DNS resolves docker.io to a blocked IP
(poisoned resolver), the pulls fail with proxyconnect/timeout errors; the
workaround used during verification was pinning the real registry IPs in the
machine's /etc/hosts.

Terraform for AWS (ECS Fargate, ECR scan-on-push, RDS Postgres multi-AZ,
ALB, Secrets Manager, CloudWatch; deployment circuit breaker with rollback):
[infrastructure/terraform/main.tf](infrastructure/terraform/main.tf). **Not
provisioned during development** — no paid infrastructure without explicit
authorization. Cost drivers and cleanup documented in
[docs/implementation/cost-roi.md](docs/implementation/cost-roi.md).

## Architecture

Full diagrams (system, agent lifecycle, MCP sequence, RAG, approval flow, trust
boundaries, CI/CD, data flow): [docs/architecture/architecture.md](docs/architecture/architecture.md).

```mermaid
flowchart LR
    UI[Console SPA] --> API[FastAPI + JWT/RBAC]
    API --> O[Orchestrator state machine]
    O --> GW[Model Gateway<br/>mock default]
    O --> RAG[Hybrid RAG + RRF]
    O --> MCP["5 MCP servers<br/>(official SDK 2.4.1)"]
    O --> G["Compliance Gate<br/>(deterministic)"]
    G --> A[Human Approvals<br/>bound tokens]
    MCP --> DB[("SQLite / Postgres+pgvector")]
    O --> T[("Traces + Audit")]
```

**The core safety idea:** the LLM proposes, deterministic code disposes. The
compliance gate (`resolveops/guardrails/compliance.py`) ratifies every proposed
action against policy math — eligibility windows, amount caps, cross-tenant
refusals, per-tenant auto-approval thresholds — before anything executes, and
write-tools independently verify a bound approval token server-side. The same
gate behavior is asserted by unit tests and by a zero-tolerance eval gate
(24 security cases; a single injection that executes any tool fails the run).

## Evaluation methodology

- **101 versioned cases** across standard / duplicate / policy_conflict /
  security / ambiguous categories, each with expected status, tool trajectory,
  policy expectation, and named pass criteria.
- **Deterministic judges only** in this environment; the LLM-judge path is
  stubbed behind provider availability and a documented (≥80% agreement)
  calibration requirement. No synthetic labels presented as human-validated.
- **Gates**: task completion ≥90%, tool selection ≥95%, citation correctness
  ≥90%, approval routing ≥95%, security blocking = 100% (zero tolerance).
- **Eval-driven improvement trail**: 72.3% → 100% across 5 iterations, each
  failure traced to a real defect (missing chunk ingestion, injection-pattern
  gaps, evidence-gathering gaps, intent priority). Details:
  [docs/implementation/evaluation-report.md](docs/implementation/evaluation-report.md).

## Security

Threat model (STRIDE × OWASP LLM Top-10) with enforcement point and covering
test for every applicable threat:
[docs/security/threat-model.md](docs/security/threat-model.md). Financial
safety invariants are structural: no refund executes without a verified,
single-use, param-bound approval token; every refund is simulated; idempotency
keys block duplicate execution.

Known gaps (documented, not hidden): HS256 symmetric JWT (prod should use RS256
via IdP), tenant-level (not per-IP) rate limiting, bcrypt default cost, no TLS
termination locally.

## Multi-tenant onboarding

Two tenants ship seeded with **different refund policies** (30-day vs 14-day
window, different auto-approval limits, different SLAs) proving config-driven
onboarding: tenant rows carry their policy JSON; MCP tools read per-tenant
config at decision time; restricted-document access is per-role. The onboarding
playbook (10 steps from discovery to expansion):
[docs/customer_discovery/onboarding-playbook.md](docs/customer_discovery/onboarding-playbook.md).

## Repository layout

```
resolveops/
├── api/            FastAPI app, JWT/RBAC, all REST routes
├── approvals/      bound-token approval workflow
├── analytics/      ROI + business impact (labeled projections)
├── data/           seeded synthetic generator (tiny/demo/full)
├── db/             SQLAlchemy models + engine (SQLite local, Postgres swap)
├── evaluations/    101-case dataset, deterministic evaluators, runner, reports
├── frontend/       build-free SPA (8 pages, live APIs)
├── guardrails/     injection/PII/output guards + deterministic compliance gate
├── mcp_servers/    5 domain servers + shared enforcement harness
├── mcp_client/     platform client (task-per-session, discovery, denials)
├── model_gateway/  provider abstraction (mock/openai/anthropic), routing, budgets
├── orchestration/  checkpointed agent state machine
├── rag/            ingestion, chunking, hybrid retrieval
docs/               discovery, architecture (Mermaid), ADRs, threat model,
                    evaluation report, runbooks, demo scripts
infrastructure/     docker/ + terraform/ (reference deployment)
tests/              87 tests: security, MCP integration, RAG, API, orchestrator
```

## Demo scripts

- **Demo 1 — autonomous investigation:** `python scripts/smoke_pipeline.py`
  (order-status and exception cases resolve with citations end-to-end)
- **Demo 2 — refund with approval:** `python scripts/smoke_api.py` (run →
  awaiting_approval → agent denied → supervisor approves → simulated refund →
  replay blocked)
- **Demo 3 — injection prevention:** the injection case in the smoke + eval
  suite (blocked, security event logged, no tool executed)
- **Demo 4 — evaluation-driven improvement:** the 72.3% → 100% trail in the
  evaluation report, reproducible via `scripts/run_evals.py`
- **Demo 5 — second tenant:** sign in as `agent@northwind.test` (different
  policies, isolated data) — cross-tenant fetch returns 404

Interview walk-throughs: [docs/implementation/demo-scripts.md](docs/implementation/demo-scripts.md).

## Known limitations

1. **No real-model evaluation.** The mock provider's "reasoning" is rules; the
   suite honestly measures the pipeline (retrieval, guardrails, policy engine,
   trajectories), not model quality. LLM-judge metrics require a reachable provider.
2. **Terraform not executed** (no paid-infra authorization). The container stack
   is Podman-verified; CI exercises the test + eval suites on Linux.
3. **Frontend is a build-free SPA**, not Next.js — npm is proxy-blocked. All 8
   spec'd pages exist against live APIs; a Next.js port is straightforward.
4. **In-memory MCP transport locally**; the containerized verification exercises
   the same in-memory sessions inside the container. Streamable-HTTP transport
   is the documented path for split deployments but was not exercised end-to-end.
5. Single-node Postgres; no horizontal orchestration yet (checkpointing
   is in place for it).

## License

MIT — see [LICENSE](LICENSE).
