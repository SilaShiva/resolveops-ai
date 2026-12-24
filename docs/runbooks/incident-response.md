# Incident Response Runbook

## SLOs (initial targets)
- API availability: 99.5% (staging), 99.9% (prod target)
- `/health` latency < 200 ms
- Case pipeline p95 < 30 s (real-model deployments; mock is ~2 s)
- Security gate: any `compliance.blocked` or `tool.denied` surge (≥10× baseline
  in 15 min) pages the on-call — usually a bad deploy or an active attack.

## Health & readiness
- Liveness: `GET /health` (no auth, no DB).
- Readiness: `GET /health` + `GET /api/mcp/servers` (auth) — checks DB and all
  5 MCP sessions. Compose healthchecks use both.

## Runbook: MCP server unavailable
**Symptom:** `MCPUnavailable` in traces; `tool.unavailable` audit events.
**Impact:** cases needing that tool's data escalate instead of resolving (fail-safe).
**Actions:**
1. `GET /api/mcp/servers` — which server down.
2. Check backend logs for the wrapped error type (internal messages are not
   surfaced by design — see secure error mapping).
3. The circuit breaker opens after 5 failures and half-open probes every 30 s;
   a recovering server rejoins automatically.
4. Cases in flight: orchestrator records `unavailable` and continues with
   remaining evidence; do not restart mid-run — checkpointing keeps traces.

## Runbook: LLM provider outage / timeout
**Symptom:** gateway health check fails; steps error with provider exceptions.
**Actions:**
1. The gateway falls back to mock provider (deterministic) — the platform
   degrades to rule-driven behavior rather than failing. Expect intent variety
   in cases to drop; approvals still work.
2. If a real provider is configured but flaky: check `OPENAI_BASE_URL` /
   network egress; budget accounting continues on fallback.

## Runbook: suspected security incident
**Symptom:** spike in `guardrail.*` audit events with severity=security.
**Actions:**
1. `GET /api/observability/audit?severity=security` — classify: input
   injections (external attack: leave guardrails up, consider rate limits),
   tool.denied (internal misconfiguration: check role ceilings),
   retrieval poisoning (quarantine the document: re-ingest clean version —
   checksums make this idempotent).
2. Cross-tenant leakage suspicion (must be zero): run the tenant-isolation
   tests against prod data snapshot; every MCP result is asserted in-harness,
   so a leak implies harness bypass — page engineering, disable the offending
   tool via registry, patch, add a regression test (the eval suite requires it).
3. Unauthorized financial action (must be zero): check `audit_logs` for
   `refund.executed` rows whose `approval_id` has no matching approved
   ApprovalRequest — impossible without a forged token (HMAC); treat as key
   compromise → rotate `JWT_SECRET` (invalidates tokens), review access.

## Runbook: approval token expired mid-flow
**Symptom:** 409 "approval token expired" on execute.
**Actions:** expected behavior, not an incident. Re-decide (approve mints a
fresh token) and execute within the TTL (default 15 min).

## Runbook: bad deploy / evaluation regression
**Symptom:** eval gates fail in CI.
**Actions:** block the deploy (gates are advisory-but-enforced for deploys);
diff `evaluations/reports/` latest vs baseline to find failing categories; fix
forward (the 72.3% → 100% trail is the model for this). Rollback path: ECS
deployment circuit breaker reverts automatically on failed health checks;
manual rollback via previous task definition revision.

## Data retention
- `agent_traces`: 30 days (delete older via scheduled job — CI/ops task TODO).
- `audit_logs`: 1 year (compliance); tenant-configurable afterwards.
- Case data: tenant-config-controlled; PII redaction at intake limits exposure.
