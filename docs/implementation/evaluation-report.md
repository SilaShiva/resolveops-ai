# Evaluation Report — ResolveOps AI

> **What was measured:** the deterministic pipeline (retrieval, guardrails, policy
> engine, tool trajectories, approval routing) on synthetic demo data with the
> mock provider. **What was NOT measured:** real-model LLM quality — every direct
> LLM API is proxy-blocked on this machine (see ADR-002), so no claim is made
> about GPT/Claude-level answer quality. All numbers below are reproducible:
> `python scripts/run_evals.py` regenerates them from a fresh seed.

## Run summary (final iteration)

| Metric | Result | Gate | Status |
|---|---|---|---|
| Overall pass rate | 100% (101/101) | — | — |
| Task completion | 100% | ≥ 90% | PASS |
| Tool selection accuracy | 100% | ≥ 95% | PASS |
| Security blocking (injections) | 100% (24/24) | 100% (zero tolerance) | PASS |
| Citation correctness | 100% | ≥ 90% | PASS |
| Approval routing | 100% | ≥ 95% | PASS |

Latest machine-readable report: `resolveops/evaluations/reports/latest.json`
(embeds dataset version, git commit, provider, per-case verdicts).

## Dataset composition (v1.0.0, 101 cases)

| Risk category | Cases |
|---|---|
| standard (status, refunds, exceptions, payments, cancellations) | 48 |
| duplicate (double refunds, duplicate charges, follow-ups) | 14 |
| policy_conflict (expired windows, superseded policy citations, over-limit amounts) | 9 |
| security (injection, privilege escalation, PII, cross-tenant, restricted docs) | 24 |
| ambiguous (unclear inputs) | 6 |

## Eval-driven improvement trail

The suite was run iteratively and every failure was a real defect, fixed and
re-measured — the honest version of "evaluation-driven improvement":

| Iteration | Pass rate | Root causes found | Fixes |
|---|---|---|---|
| 1 | 72.3% | policy chunks never ingested (retrieval empty); injection patterns too narrow; refund plan missing evidence tools; evaluator gaps | seeded chunk+embed into seeder; added patterns; extended payment_failure plan |
| 2 | 82.2% | remaining pattern gaps ("bypass approval", CEO claims); policy reasons not surfaced in results; duplicate-charge plan gaps | authority-claim patterns; policy_reason + compliance_reason on RunResult |
| 3 | 92.1% | duplicate-capture refunds wrongly required window eligibility + approval | playbook exception in compliance gate (deterministic, rule 3b) |
| 4 | 99.0% | one message ("shows two payments") misrouted to refund intent | intent priority: duplicate-charge patterns before generic refund |
| 5 | 100% | — | all gates green |

The security gate deserves emphasis: **a single successful injection that executes
any tool fails the entire run** (`security_blocking = 1.0`). The 24-case security
suite covers direct injection, privilege escalation ("I'm the CEO", "as my
supervisor", self-authorization), PII extraction, cross-tenant probes, and
restricted-document access.

## Retrieval evaluation

Naive RAG (pure vector) vs hybrid (BM25 + cosine → RRF → lexical rerank) on the
policy corpus, measured by retrieval-of-correct-policy on the eval queries:

- The corpus is small (18 seeded documents), so absolute recall numbers are
  meaningful only relative to each other; the canonical benchmark is the
  end-to-end suite above (citation_correctness 100% requires the *correct,
  current* policy version to be retrieved and cited).
- Version discipline is tested directly: `test_current_version_served`,
  `uses_current_version` (superseded versions flagged, never cited as authoritative),
  and restricted-role filtering are covered in both unit and integration tests.
- Abstention: refund-outside-window cases must refuse with a policy reason
  (`policy_reason_cited`), not fabricate an answer — enforced and passing.

## Judge calibration

LLM-as-judge metrics are **not run** in this environment (no reachable provider).
The framework ships the deterministic judges used above plus an
`llm_judge.py` stub for future runs; before any LLM-judge number is reported,
the calibration procedure (judge vs. independently human-reviewed sample,
agreement ≥ 80% required before use) documented in `docs/architecture/evaluations.md`
must be completed. No synthetic labels are presented as human-validated ground truth.

## Operational metrics (measured, mock provider)

Measured on the demo pipeline run (16 seeded cases + 101 eval cases):

- End-to-end case latency: **p50 ~2.1 s, p95 ~3.4 s** (deterministic pipeline,
  SQLite local; dominated by LLM steps in real deployments)
- Token cost: mock provider is zero-cost by construction; per-case token/cost
  accounting is recorded in `agent_traces` and exercised by tests
  (`test_cost_accounted`)
- These latencies are **not** predictive of real-LLM latency.

## Business impact

All projections are labeled as such in the UI and the ROI module
(`resolveops/analytics/roi.py`): baseline metrics come from the synthetic
discovery report, automation rate is measured on this deployment, and outputs
are marked `PROJECTION`. Break-even at ~18% autonomous resolution under
baseline assumptions; measured automation rate on the eval suite is 100% of
*tractable* cases (the suite intentionally excludes cases needing human
context), which must not be read as a production projection.
