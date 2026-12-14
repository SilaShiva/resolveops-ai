# ADR-002: Model gateway with deterministic mock provider as tested default

## Status
Accepted (2026-12-27)

## Context
All direct LLM API endpoints are proxy-blocked on the development machine. The platform's
agentic behavior must still be fully testable and demonstrable, without fabricating results.

## Decision
Build a model gateway with a provider interface and three implementations:

1. **MockProvider (default, deterministic):** a scripted, rule-driven provider that
   implements the same structured-output contract as real providers. Investigation and
   resolution logic in mock mode is deterministic and seeded, so tests and demos are
   reproducible. Mock mode is clearly labeled at runtime (API responses include
   `"provider": "mock"` and the UI shows a banner).
2. **OpenAIProvider / AnthropicProvider:** activated by env credentials; the adapters are
   thin (chat with tools + structured output) and written against the documented SDK
   surfaces. They are exercised only when network/credentials allow.
3. **Fallback chain** with per-task model routing (cheap model for classification, capable
   model for investigation) implemented at gateway level.

## Consequences
- The evaluation suite measures the **deterministic pipeline** (retrieval quality,
  guardrails, policy engine, trajectory correctness) honestly, and LLM-judge metrics run
  only when a real provider is configured; reports state which provider produced them.
- Demo mode never spends tokens or depends on network.
- Risk: mock-mode "agent quality" numbers say nothing about real-model quality; the docs
  label all such numbers as deterministic-pipeline results, not model-quality results.
