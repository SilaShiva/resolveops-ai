# ADR-005: Deterministic compliance gate between LLM proposals and executions

## Status
Accepted (2026-12-27)

## Context
The spec requires "zero unauthorized financial actions" and instructs:
"Use deterministic enforcement for critical security and authorization
decisions rather than trusting an LLM to enforce them."

LLM-proposed actions are probabilistic; policy correctness (refund windows,
amount caps, eligibility, tenant scoping, approval requirements) is
deterministic business logic.

## Decision
Every agent run passes through a compliance gate
(`resolveops/guardrails/compliance.py`) that either ratifies or rejects the
LLM's proposed resolution using explicit rules:

- informational / escalation proposals: allowed (safe by construction)
- financial actions: require order evidence; cross-tenant data is refused;
  amounts are capped at the policy-calculated maximum; eligibility is checked
  deterministically; tenant auto-approval thresholds decide if human approval
  is required (per-tenant config)
- duplicate-capture refunds follow the playbook exception (immediate, no
  approval) — implemented as an explicit rule, not LLM judgment
- unknown resolution types are refused

The gate never calls an LLM. The orchestrator persists the gate's reason on
the case and in traces.

## Consequences
- "Zero unauthorized financial actions" is a structural property, tested by
  unit tests and a zero-tolerance eval gate.
- Trade-off: policy changes are code changes (or tenant-config changes);
  acceptable because policy precision outweighs flexibility for refunds.
- The mock provider is intentionally simple; the gate provides the real
  safety story and would behave identically with a live LLM proposing actions.
