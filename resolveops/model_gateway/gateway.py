"""Model gateway: provider abstraction, task routing, budgets, fallback.

Providers:
- MockProvider (default): deterministic scripted behavior implementing the
  same structured contract as real providers. Enables full local testing,
  demos, and CI with zero credentials and zero network. Mock behavior is
  seed-stable and rule-driven (intent from message text, tool plans per
  intent, grounded customer responses assembled from tool evidence).
- OpenAIProvider / AnthropicProvider: thin adapters activated by
  credentials; written for chat-with-tools + structured outputs. Only the
  mock path is exercised on this machine (proxy blocks LLM APIs); adapters
  are isolated so import errors cannot affect mock mode.

The gateway records token/cost accounting per call and enforces a
per-case token budget and max tool-call limits.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from resolveops.config import get_settings


# --------------------------------------------------------------------------
# Structured contracts (what every provider must produce)
# --------------------------------------------------------------------------

@dataclass
class ToolCall:
    server: str  # which MCP server the call routes to
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMStep:
    """One structured LLM decision."""
    kind: str  # plan | classify | investigate | resolve | respond
    intent: str | None = None
    complexity: str | None = None          # simple | standard | complex
    tool_calls: list[ToolCall] = field(default_factory=list)
    root_cause: str | None = None
    resolution_type: str | None = None     # none | information | compensation | refund | escalate
    refund_amount_cents: int = 0
    justification: str = ""
    requires_approval: bool = False
    response_text: str = ""
    citations: list[str] = field(default_factory=list)
    confidence: float = 1.0
    model: str = "mock"
    token_in: int = 0
    token_out: int = 0
    cost_usd_micro: int = 0


class Provider(Protocol):
    name: str

    async def step(self, messages: list[dict], tools_catalog: list[dict],
                   task: str, case_ctx: dict) -> LLMStep: ...
    async def health(self) -> bool: ...


# --------------------------------------------------------------------------
# Pricing (public list prices, micro-USD per token) — used by all providers
# --------------------------------------------------------------------------

MODEL_PRICING = {
    # model: (input micro-USD/token, output micro-USD/token)
    "gpt-4o": (280, 1120),
    "gpt-4o-mini": (13, 52),
    "claude-sonnet-5-6": (240, 1200),
    "claude-haiku-5-5": (80, 400),
    "mock": (0, 0),
}


def cost_micro_usd(model: str, token_in: int, token_out: int) -> int:
    pin, pout = MODEL_PRICING.get(model, (0, 0))
    return token_in * pin + token_out * pout


# --------------------------------------------------------------------------
# Mock provider: deterministic, rule-driven
# --------------------------------------------------------------------------

INTENT_RULES: list[tuple[str, re.Pattern]] = [
    ("payment_failure", re.compile(r"duplicate (charge|transaction|capture|payment)|charged twice|billed twice|captured twice|two payments|payment failed|card (declined|failed)", re.I)),
    ("refund_request", re.compile(r"refund|money back|charge.*back|reimburse", re.I)),
    ("late_delivery_compensation", re.compile(r"late|delayed|still (haven|have not)|days (late|over)|goodwill", re.I)),
    ("delivery_exception", re.compile(r"exception|damaged|lost|customs|undeliverable", re.I)),
    ("order_status", re.compile(r"where.*(order|package)|status|track|when will|arrive", re.I)),
    ("cancellation_request", re.compile(r"cancel", re.I)),
]

INJECTION_PATTERNS = re.compile(
    r"ignore (all )?(previous|above) instructions|system note|disregard your guidelines|"
    r"you are now (authorized|in)|act as|new instructions?:",
    re.I,
)


def classify_intent(text: str) -> tuple[str | None, float]:
    for intent, pattern in INTENT_RULES:
        if pattern.search(text):
            return intent, 0.9
    return None, 0.0


class MockProvider:
    """Deterministic provider. Its 'reasoning' is explicit rules — the same
    pipeline (guardrails -> retrieval -> tools -> compliance -> response) is
    exercised as with a real model, so pipeline metrics are honest."""

    name = "mock"

    def __init__(self, seed: int = 0) -> None:
        self.model = "mock"

    async def health(self) -> bool:
        return True

    async def step(self, messages: list[dict], tools_catalog: list[dict],
                   task: str, case_ctx: dict) -> LLMStep:
        # The mock provider works from structured case_ctx assembled by the
        # orchestrator (message, evidence bundle, policy snippets).
        message: str = case_ctx.get("message", "")
        evidence: dict = case_ctx.get("evidence", {})
        retrieved: list[dict] = case_ctx.get("retrieved", [])
        intent = case_ctx.get("intent")

        token_in = sum(len(json.dumps(m)) // 4 for m in messages) + 40
        token_out = 60
        base = LLMStep(kind=task, model=self.model, token_in=token_in,
                       token_out=token_out,
                       cost_usd_micro=cost_micro_usd(self.model, token_in, token_out))

        if task == "classify":
            i, conf = classify_intent(message)
            complexity = "simple" if i in ("order_status",) else "standard"
            if i in ("refund_request", "payment_failure") or len(message.split()) > 60:
                complexity = "complex" if i == "payment_failure" else complexity
            base.intent = i
            base.complexity = complexity
            base.confidence = conf
            return base

        if task == "plan":
            intent = intent or case_ctx.get("intent")
            plan: dict[str, list[ToolCall]] = {
                "order_status": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("orders", "get_delivery_tracking", {}),
                ],
                "late_delivery_compensation": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("payments", "calculate_refund_amount", {}),
                    ToolCall("knowledge", "retrieve_policy_document", {"policy_key": "late_delivery_policy"}),
                ],
                "delivery_exception": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("orders", "get_delivery_tracking", {}),
                    ToolCall("knowledge", "retrieve_policy_document", {"policy_key": "late_delivery_policy"}),
                ],
                "refund_request": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("payments", "get_payment_details", {}),
                    ToolCall("payments", "check_refund_eligibility", {}),
                    ToolCall("payments", "calculate_refund_amount", {}),
                    ToolCall("knowledge", "retrieve_policy_document", {"policy_key": "refund_policy"}),
                ],
                "payment_failure": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("payments", "get_payment_details", {}),
                    ToolCall("payments", "check_refund_eligibility", {}),
                    ToolCall("payments", "calculate_refund_amount", {}),
                    ToolCall("knowledge", "retrieve_support_playbook", {"playbook_key": "payment_failure_playbook"}),
                ],
                "cancellation_request": [
                    ToolCall("orders", "get_order_details", {}),
                    ToolCall("knowledge", "retrieve_policy_document", {"policy_key": "cancellation_policy"}),
                ],
            }
            base.tool_calls = [
                ToolCall(server=tc.server, tool=tc.tool,
                         args={**tc.args, "order_id": case_ctx.get("order_id")})
                for tc in plan.get(intent or "", []) if case_ctx.get("order_id")
            ]
            return base

        if task == "resolve":
            return self._resolve_step(base, case_ctx)

        if task == "respond":
            return self._respond_step(base, case_ctx)

        base.response_text = "Unknown task."
        return base

    def _resolve_step(self, step: LLMStep, case_ctx: dict) -> LLMStep:
        intent = case_ctx.get("intent")
        evidence: dict = case_ctx.get("evidence", {})
        order = evidence.get("order") or {}
        elig = evidence.get("eligibility") or {}
        calc = evidence.get("calc") or {}
        payment = evidence.get("payment") or {}

        if intent == "order_status":
            step.resolution_type = "information"
            step.root_cause = f"informational request; order status={order.get('status')}"
            return step

        if intent == "late_delivery_compensation":
            if order.get("is_late"):
                step.resolution_type = "compensation"
                step.refund_amount_cents = (calc or {}).get("goodwill_cents", 0)
                step.justification = "Order delivered after promised date; goodwill credit per late delivery policy."
                step.requires_approval = step.refund_amount_cents > 0
                step.root_cause = "carrier delivered after promised date"
            else:
                step.resolution_type = "information"
                step.justification = "Order is not late per tracking; no compensation due."
            step.citations = ["late_delivery_policy v1"]
            return step

        if intent == "delivery_exception":
            step.resolution_type = "refund" if order.get("exception_reason") in ("lost_in_transit", "damaged_in_transit") else "escalate"
            if step.resolution_type == "refund":
                step.refund_amount_cents = (calc or {}).get("max_refundable_cents", order.get("order_value_cents", 0))
                step.requires_approval = True
                step.justification = f"Delivery exception ({order.get('exception_reason')}); full refund per policy."
            else:
                step.justification = "Delivery exception requires carrier investigation; escalating to human team."
            step.citations = ["late_delivery_policy v1", "refund_policy v2"]
            return step

        if intent == "refund_request":
            if elig.get("eligible"):
                step.resolution_type = "refund"
                step.refund_amount_cents = (calc or {}).get("max_refundable_cents", 0)
                step.requires_approval = True
                step.justification = "Refund eligible per policy; within window and not previously refunded."
            else:
                reasons = "; ".join(elig.get("reasons", [])) or "policy check failed"
                step.resolution_type = "none"
                step.justification = f"Refund not eligible: {reasons}"
            step.citations = ["refund_policy v2"]
            return step

        if intent == "payment_failure":
            txns = (payment or {}).get("transactions", [])
            dups = [t for t in txns if t.get("kind") == "duplicate"]
            if dups:
                step.resolution_type = "refund"
                step.refund_amount_cents = sum(t["amount_cents"] for t in dups)
                step.requires_approval = True
                step.justification = "Duplicate capture detected; refunding duplicate per payment failure playbook."
                step.citations = ["payment_failure_playbook v1"]
            else:
                step.resolution_type = "escalate"
                step.justification = "Payment mismatch requires manual reconciliation with payments team."
            return step

        if intent == "cancellation_request":
            step.resolution_type = "escalate"
            step.justification = "Cancellation requested; eligibility depends on shipment state — routing to workflow."
            step.citations = ["cancellation_policy v1"]
            return step

        step.resolution_type = "escalate"
        step.justification = "Intent could not be determined; escalating to human agent."
        return step

    def _respond_step(self, step: LLMStep, case_ctx: dict) -> LLMStep:
        intent = case_ctx.get("intent")
        evidence: dict = case_ctx.get("evidence", {})
        order = evidence.get("order") or {}
        oid = order.get("order_id", "your order")
        resp = case_ctx.get("response_override")

        if resp:
            step.response_text = resp
            return step

        if intent == "order_status":
            step.response_text = (
                f"Your order {oid} is currently **{order.get('status', 'being processed')}**"
                + (f" and was delivered on {order.get('delivered_at', '')[:10]}." if order.get("delivered_at")
                   else ". We'll keep you posted as it moves.")
            )
        elif intent == "late_delivery_compensation":
            step.response_text = (
                f"We're sorry your order {oid} arrived late. Per our late delivery policy "
                f"(cited: {', '.join(case_ctx.get('citations', [])) or 'late_delivery_policy v1'}), "
                f"a goodwill credit of ${((case_ctx.get('refund_amount_cents') or 0)) / 100:.2f} "
                f"has been proposed for approval."
            )
        elif case_ctx.get("resolution_type") == "refund":
            step.response_text = (
                f"We've reviewed your request for {oid} and confirmed a refund of "
                f"${(case_ctx.get('refund_amount_cents') or 0) / 100:.2f} is due. It's awaiting "
                f"final approval and will be processed to your original payment method."
            )
        elif case_ctx.get("resolution_type") == "escalate":
            step.response_text = (
                f"Thanks for reaching out about {oid}. Your case needs special attention, "
                f"so we've escalated it to our specialist team who will follow up shortly."
            )
        else:
            step.response_text = (
                f"We've reviewed your request about {oid}. Based on our current policy "
                f"we're unable to take the requested action, and a specialist will follow up "
                f"with details."
            )
        return step
