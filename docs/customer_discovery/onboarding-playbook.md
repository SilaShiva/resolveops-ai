# Customer Onboarding Playbook

Config-driven onboarding for a new enterprise customer — no core code changes.
The two seeded tenants (Meridian, Northwind) demonstrate the outcome: same
deployment, different policies, roles, and knowledge bases, isolated data.

## 1. Discovery and requirement gathering
- Map workflows to automate first (start: order status; defer refunds to
  shadow mode). Capture: case volume by type, systems of record, policy
  documents + versions, approval chain, SLAs, compliance constraints.
- Deliverable: discovery report (see `docs/customer_discovery/`).

## 2. Mapping enterprise systems
- Identify the 4–6 systems agents touch. For each: read vs write operations,
  auth mechanism, rate limits, sandbox availability.

## 3. Configuring MCP integrations
- Subclass `EnterpriseMCPServer` per system; register tools with
  `ToolMeta` (risk class, approval requirement, description). The platform
  client discovers tools dynamically — **no orchestrator changes**.
- Write tools must accept an approval token (verified server-side).
- Connection config lives in tenant config / env — nothing hardcoded.

## 4. Ingesting enterprise knowledge
- `POST /api/knowledge/ingest` (admin) or `ingest_markdown()` — parser handles
  md/html/csv/json/txt (pdf via pypdf). Chunking is structure-aware; dedup is
  checksum-based (re-ingestion is a no-op).
- Set `policy_key`, `effective_from`, `restricted_roles` per document.
  Superseded versions stay queryable but flagged.

## 5. Establishing evaluation datasets
- Convert 100+ historical cases into eval cases (expected outcome, tools,
  policy behavior, risk category). Reuse the 101-case suite as the template;
  customer-specific cases extend it.
- Acceptance: pass thresholds per §17 gates before pilot.

## 6. Configuring security and guardrails
- Tenant config: `refund_window_days`, `refund_auto_approval_limit_cents`,
  `late_delivery_compensation_cents`, `sla_first_response_hours`.
- Roles: admin / supervisor / agent / auditor (auditor is structurally
  read-only). Approval thresholds are per-tenant (Northwind auto-approves ≤$20;
  Meridian approves everything).
- Injection/jailbreak patterns: extend `INJECTION_PATTERNS` with
  customer-specific phishing style if needed (tests pin the baseline patterns).

## 7. Running acceptance tests
- `python scripts/run_evals.py` against a seeded copy of customer data
  (synthetic mirror first). All gates must pass; security gate is zero-tolerance.

## 8. Pilot deployment
- One queue, read-only tools + information responses; refunds in shadow mode
  (proposals logged, not executed). Monitor traces, guardrail hits, approval
  queue latency.

## 9. Measuring outcomes
- `/api/analytics/business-impact` + command center: automation rate, AHT
  reduction, guardrail false-positive rate, approval latency. Compare against
  the pre-pilot baseline captured in step 1.

## 10. Expanding to additional workflows
- Enable refunds with approvals (Meridian-style), then additional intents.
- Each expansion re-runs the eval suite + security review (threat model
  update for any new write tool).

## Tenant provisioning checklist (CLI)

```python
# scripts/provision_tenant.py (sketch — run inside the venv)
from resolveops.db.engine import get_sessionmaker, init_db
from resolveops.db.base import Tenant, User, new_id
# 1. INSERT tenant with config JSON
# 2. CREATE admin user (bcrypt hash)
# 3. ingest policies with tenant_id
# 4. run acceptance evals for the tenant
```
