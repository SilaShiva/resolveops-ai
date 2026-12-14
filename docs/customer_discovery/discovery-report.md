# Customer Discovery Report — "Meridian Commerce" (synthetic enterprise customer)

> **Synthetic customer.** Meridian Commerce is a fictional mid-market e-commerce company.
> Every baseline metric below is **synthetic**, generated to be internally consistent and to
> exercise realistic operational failure modes. Nothing in this document is a measured result
> from a real deployment. Measured results produced by ResolveOps AI itself are labeled
> **[measured]** in the evaluation report and always link to a committed script output.

## 1. Customer business problem

Meridian's support operations center (SOC) handles ~4,800 customer operations requests per
day across order issues, payments, refunds, and delivery exceptions. Requests arrive via
email, chat, and an internal case tool. Agents investigate by switching between an order
management system (OMS), a payments console, a policy wiki, and a delivery-tracking vendor
portal. Median handle time for a refund-with-investigation case is **~22 minutes [synthetic
baseline]**; first-contact resolution is **~48% [synthetic baseline]**.

Three failure modes dominate escalation and customer complaints:

1. **Investigation toil** — agents spend 60–70% of case time gathering facts (order status,
   payment state, tracking events, applicable policy version), not deciding.
2. **Policy drift** — the refund policy wiki contains multiple versions with different
   effective dates; agents sometimes apply a superseded policy, producing inconsistent
   outcomes and audit findings.
3. **Risk concentration** — refunds and cancellations require supervisor approval; approvals
   queue behind a shared inbox, so sensitive actions wait even when the investigation was fast.

## 2. Existing operational workflow (as-is)

```
Customer request → Intake queue → Agent triage (manual)
  → Manual investigation: OMS lookup, payments console, tracking portal, policy wiki
  → Decision (agent judgment, supervisor ping for refunds > threshold)
  → Action: refund executed in payments console / cancellation in OMS (manual)
  → Customer response drafted by hand
  → Case closed; notes free-text, non-standard
```

## 3. Stakeholders and requirements

| Stakeholder | Need | Success signal |
|---|---|---|
| VP Customer Experience | Lower cost per case, faster resolution | Handle time ↓, FCR ↑ |
| SOC Team leads | Consistent decisions, less burnout from toil | Policy-compliance rate ↑ |
| Finance / Risk | No unauthorized refunds; complete audit trail | Zero unauthorized financial actions |
| Legal / Privacy | Tenant & PII discipline, retention control | Zero cross-tenant leakage; PII redaction |
| Engineering | Deployable without rewriting core per customer | Second tenant onboarded via config only |

## 4. Functional requirements (from discovery)

- Understand free-text requests; classify intent and complexity.
- Retrieve the **correct effective policy version** and cite it.
- Investigate via enterprise systems (orders, payments, tracking, support history).
- Produce a grounded resolution proposal; draft the customer response.
- Route sensitive actions (refunds, cancellations, escalations) through risk-based human
  approval, bound to the exact proposed action.
- Operate for multiple tenants with distinct policies, roles, and thresholds.
- Full audit trail of every retrieved fact, decision, and action.

## 5. Non-functional requirements

- P95 agent-pipeline latency ≤ 30 s for non-approval flows **[target]**.
- Deterministic enforcement of all security decisions.
- Simulated financial execution only, unless connected to real enterprise APIs.
- Reproducible deployment from a clean checkout.
- Config-driven per-tenant onboarding (no code changes for a new customer).

## 6. Pain points / bottlenecks addressed

| Pain point | ResolveOps AI mechanism |
|---|---|
| Investigation toil | Investigation agent + MCP tools produce a structured evidence bundle |
| Policy drift | Versioned knowledge base with effective dates; retrieval refuses superseded versions |
| Approval latency | Approval Center with bound, time-limited approval tokens and server-side verification |
| Non-standard notes | Structured case records; every trace logged |

## 7. Integration requirements

- OMS (orders, order status, cancellations) — integrated via Order Management MCP server.
- Payments platform (transactions, refunds) — Payments & Refunds MCP server.
- Policy wiki / playbooks — Enterprise Knowledge MCP server + hybrid retrieval.
- Support case system — Customer Support MCP server.
- Analytics warehouse — Operational Analytics MCP server.

## 8. Security & compliance requirements

- AuthN via JWT; role-based access (agent, supervisor, admin, auditor).
- Tenant isolation enforced at the data layer and in every MCP tool call.
- PII detection/redaction at input and output boundaries.
- Immutable audit log; retention configurable per tenant.
- Refund execution requires server-side approval-token verification; replay-proof.

## 9. Success criteria (acceptance)

1. Autonomous resolution of standard order-status and investigation cases without human action.
2. All refund/cancellation actions pass through approval workflow; zero unauthorized executions.
3. Retrieval returns the correct policy version on version-conflict cases and abstains when
   evidence is missing.
4. Two tenants with different policies operate in isolation on the same deployment.
5. Evaluation suite passes quality gates defined in `evaluations/` (thresholds are initial
   targets, not guaranteed production performance).

## 10. Baseline business metrics (synthetic, for comparison design)

| Metric | Manual baseline [synthetic] |
|---|---|
| Median handle time (refund w/ investigation) | 22 min |
| First-contact resolution | 48% |
| Human intervention rate (all cases) | 100% |
| Cost per case (loaded agent cost) | $3.10 |
| Policy-consistency findings per audit | 4/quarter |

These baselines are inputs to the ROI model in `analytics/` and are **not** claims about a
real deployment. Any comparison numbers produced later are either **[measured]** against the
synthetic dataset with a committed script or labeled **[projected]**.

## 11. Expected ROI (model, not promise)

ROI is modeled in `analytics/roi_model.py` with the baseline above and measured automation
rates as inputs. The model shows **break-even at ~18% autonomous resolution** under baseline
assumptions; actual measured automation rate on the synthetic evaluation suite is reported in
the evaluation report. All projected savings are labeled as projections.

## 12. Implementation roadmap (customer view)

1. Week 1–2: Discovery, system mapping, policy export.
2. Week 3–4: MCP integrations stood up in read-only mode; knowledge ingestion.
3. Week 5–6: Guardrails + approval workflow configured; evaluation dataset built from
   historical cases.
4. Week 7–8: Pilot on one queue (order status), shadow mode for refunds.
5. Week 9+: Gradual rollout with rollback criteria.

## 13. Risks

| Risk | Mitigation |
|---|---|
| LLM hallucination in customer-facing text | Groundedness checks + citation validation + abstention |
| Policy misuse by model | Deterministic policy engine; LLM never enforces policy |
| Unauthorized financial action | Server-side approval tokens; write-tool independent authorization |
| Data leakage across tenants | Row-level tenant scoping + isolation test suite |
| Vendor LLM outage | Fallback models + deterministic degraded mode |

## 14. Build vs buy

| Component | Decision | Rationale |
|---|---|---|
| LLM provider | Buy (gateway adapters) | No proprietary value in raw model hosting |
| Vector store | Build thin layer over DB (pgvector-compatible) | Scale is modest; avoids new infra |
| MCP integration | Build (official SDK) | Core differentiation; customer-specific |
| Observability | Buy-optional (OpenTelemetry-exportable) | OTel-first keeps us vendor-neutral |
| AuthN | Buy-standard (JWT now, IdP-ready) | Standard flows, no invention |

## 15. Scalability considerations

Stateless API tier; orchestration state checkpointed to the database (horizontal scale);
background work via task queue; retrieval is the hot path — caching with tenant-scoped keys.
The synthetic generator supports configurable dataset sizes (10k customers default, smaller
profile for CI) to profile at multiple scales.

## 16. Why agentic AI here — and where not

Agentic AI is justified where investigation requires **conditional, multi-system,
state-dependent tool use**: delayed-order diagnosis, payment-failure triage, cross-system
root-causing. It is **not** justified for: fixed-rule checks (duplicate-refund detection —
deterministic guard), approval routing (deterministic policy engine), or metric aggregation
(SQL). ResolveOps AI therefore mixes an agentic investigation core with deterministic
guardrails and a deterministic compliance gate — and benchmarks a single-agent baseline
against the multi-agent design in the evaluation report.
