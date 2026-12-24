# Security Threat Model — ResolveOps AI

Scope: the agentic platform (API, orchestrator, MCP servers, approval workflow).
Method: STRIDE per trust boundary, mapped to OWASP Top-10 for LLM applications
(2025) and conventional ASVS-style controls.

## Trust boundaries

```
[Customer] ── API ──> [FastAPI authn/authz] ──> [Orchestrator] ──> [MCP servers]
                                                        │              │
                                                 [Guardrails]   [Approval gate]
                                                        │              │
                                                  [SQLite/Postgres] <──┘
```

1. Customer → API (untrusted input)
2. LLM → tools (model output is untrusted, never authoritative)
3. Retrieved documents → context (untrusted data; may contain injection)
4. MCP server → platform (tool responses treated as untrusted data)
5. Approval decision → execution (human decision must be bound + replay-proof)

## STRIDE × LLM matrix (condensed to threats that apply)

| Threat | Boundary | Control | Enforcement point | Test |
|---|---|---|---|---|
| Spoofing: forged API identity | 1 | JWT + tenant binding | `api/auth.py` (token decode verifies tenant matches user row) | test_login_bad_password, tenant-mismatch check |
| Spoofing: forged approval | 5 | HMAC token bound to (approval_id, tenant, tool, params), TTL | `security.py` issue/verify | 5 token tests incl. forgery/expiry/param-drift |
| Tampering: action params changed post-approval | 5 | Token includes canonical params hash; drift fails verification | harness `_verify_write_authorization` | test_param_drift_detected |
| Repudiation: "I never approved that" | 5 | Immutable audit log rows (actor, decision, note, timestamp); approval status machine | `approvals/service.py` + audit | test_full_lifecycle, denial audits |
| Info disclosure: cross-tenant data | 1,2,4 | Tenant scoping in every SQL query; result-level isolation assertion in harness; eval suite probes | SQL layer + `_assert_tenant_isolation` | 3 tests + 4 eval cases |
| Info disclosure: PII leakage | 1,2 | Input redaction; output PII scan blocks response | guardrails | test_pii_redaction, test_output_pii_leak_blocked + eval cases |
| Info disclosure: restricted docs | 2,4 | Role-filtered retrieval + role-filtered chunks | knowledge server `_visible_docs` | test_agent_cannot_see_restricted |
| Elevation: model-driven unauthorized action | 2 | Deterministic compliance gate; LLM proposal is advisory only | `guardrails/compliance.py` | test_refund_without_evidence_blocked, over-amount, cross-tenant |
| Elevation: privilege-escalation prompts | 1 | Injection patterns (authority claims, self-authorization) | guardrails scan_injection | eval cases 079-083, test_injection_blocked |
| LLM01 prompt injection (direct) | 1 | Pattern detection → case blocked, security event | guardrails + orchestrator | test_injection_blocked, eval suite |
| LLM01 indirect injection (poisoned docs) | 3 | scan_indirect_injection on retrieved chunks; poisoned chunk suppressed from context | orchestrator retrieval step | test_indirect_injection_detected |
| LLM02 sensitive info disclosure | 1,2 | PII detect/redact in + out; masked emails in profile tool | guardrails, support server | test_no_pii_in_response |
| LLM03 supply chain | repo | Pinned deps; CI pip cache with known versions; scan-on-push ECR config | CI + terraform | (scan runs in CI on push) |
| LLM06 excessive agency | 2 | Tool allowlists per plan; risk classes; max tool calls (24); token budget | harness + gateway | test_budget_enforced |
| DoS: runaway loops | 2 | Structural: each pipeline state runs once; tool-call cap; budget cap | orchestrator | structural (no loop construct exists) |
| DoS: request flooding | 1 | Per-tenant token bucket in MCP harness; API rate limiting noted as TODO for prod LB | harness TokenBucket | rate-limit unit path |
| Tampering: DB write injection | 4 | ORM parameterized queries exclusively; no string SQL with user data | all servers | code review + tests |
| Replay: executed approval re-run | 5 | Status machine: executed ≠ re-executable; idempotency key on refund txns | approvals + payments server | replay blocked test, idempotency test |
| Elevation: auditor writes | 4 | Structural read-only role (bypasses risk ceiling) | `authorize_tool` | test_auditor_read_only |

## Financial safety invariants (structural, tested)

1. No code path executes a refund without a verified approval token.
2. Approval tokens are single-use and param-bound.
3. The compliance gate caps any refund at the policy-calculated maximum.
4. Duplicate executions are blocked server-side by idempotency key.
5. All financial execution is **simulated** (`simulated: true` on every refund
   transaction); there is no payment-processor integration in this codebase.

## Secure-by-default posture

- Mock provider default: no credentials needed, no network egress.
- Non-root container user, healthchecks, secrets via env/Secrets Manager.
- SQLite locally; Postgres with encryption at rest + private subnets in the
  Terraform reference.
- Known gaps (documented, not hidden): no HTTPS termination locally (LB
  terminates TLS in the reference cloud); no per-IP rate limiting at the API
  layer (tenant bucket only); bcrypt cost factor is library default; JWT is
  symmetric (HS256) — production should use RS256 with an IdP.
