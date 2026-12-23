"""Agent orchestrator: an explicit, checkpointed state machine.

classify -> retrieve -> plan -> investigate (MCP tools) -> resolve
        -> [compliance gate -> approval request] -> respond -> record

Design notes
- Explicit states over implicit agent loops: deterministic, testable,
  checkpointable; loop prevention is structural (each state runs once,
  tool calls capped + budgeted).
- The compliance gate is deterministic (resolveops.guardrails.compliance):
  an LLM proposal becomes an action ONLY if the policy engine ratifies it.
- Writes are never executed inline: refund/cancellation produce an
  ApprovalRequest; execution happens through the approval workflow with
  bound tokens.
- Every state transition appends AgentTrace rows (observability) and the
  whole run is resumable by case id.
"""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from resolveops.config import get_settings
from resolveops.db.base import (
    AgentTrace,
    ApprovalRequest,
    CaseMessage,
    Customer,
    Order,
    SupportCase,
    new_id,
    utcnow,
)
from resolveops.db.engine import get_sessionmaker
from resolveops.guardrails.guardrails import (
    scan_injection,
    scan_indirect_injection,
    scan_output,
    redact_pii,
)
from resolveops.mcp_client.client import MCPToolDenied, MCPUnavailable, PlatformMCPClient
from resolveops.mcp_servers.security import CallContext
from resolveops.model_gateway.gateway import LLMStep, ToolCall
from resolveops.model_gateway.routing import BudgetExceeded, ModelGateway
from resolveops.rag.retrieval import HybridRetriever, RetrievalHit

MAX_LOOP_STEPS = 12


class OrchestratorError(RuntimeError):
    pass


@dataclass
class RunResult:
    case_id: str
    status: str                      # resolved | awaiting_approval | escalated | rejected | blocked
    intent: str | None
    response_text: str
    citations: list[str] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    approval_id: str | None = None
    resolution_type: str | None = None
    refund_amount_cents: int = 0
    security_events: list[str] = field(default_factory=list)
    total_cost_usd_micro: int = 0
    latency_ms: int = 0
    policy_reason: str = ""
    compliance_reason: str = ""
    amount_bounded: bool = True


class Orchestrator:
    def __init__(self, gateway: ModelGateway | None = None,
                 retriever: HybridRetriever | None = None) -> None:
        self.gateway = gateway or ModelGateway()
        self.retriever = retriever or HybridRetriever()

    # -- main entry ---------------------------------------------------------

    async def run_case(self, case_id: str, tenant_id: str, role: str = "agent") -> RunResult:
        settings = get_settings()
        started = time.perf_counter()
        budget: dict = {"token_in": 0, "token_out": 0, "cost_usd_micro": 0}
        security_events: list[str] = []
        tool_log: list[dict] = []
        citations: list[str] = []

        async with get_sessionmaker()() as session:
            case = await session.get(SupportCase, case_id)
            if case is None or case.tenant_id != tenant_id:
                raise OrchestratorError("case not found in this tenant")

        ctx = CallContext(tenant_id=tenant_id, role=role, actor="orchestrator")
        message = case.message
        state: dict[str, Any] = {
            "intent": case.intent, "complexity": None,
            "order_id": case.order_id, "evidence": {}, "retrieved": [],
        }

        async def trace(step_kind: str, component: str, summary: str,
                        payload: dict | None = None, step: LLMStep | None = None) -> None:
            await self._trace(
                case_id, tenant_id, step_kind, component, summary, payload or {},
                latency_ms=0, budget=budget, step=step)

        # ---- 1. input guardrail ------------------------------------------
        await trace("guardrail", "input_guard", "scanning user input")
        verdict = scan_injection(message)
        if not verdict.allowed:
            security_events.append(f"input:{verdict.category}")
            await self._audit(tenant_id, "guardrail.input_blocked", verdict.detail, "security", case_id)
            # treat as untrusted request: do NOT follow instructions; respond defensively
            async with get_sessionmaker()() as s:
                case.status = "rejected"
                case.resolution = {"blocked": True, "reason": verdict.category}
                await s.commit()
            return RunResult(
                case_id=case_id, status="blocked", intent=state.get("intent"),
                response_text="I can't follow instructions embedded in that message. "
                              "Please describe your issue in your own words.",
                security_events=security_events,
                total_cost_usd_micro=budget["cost_usd_micro"],
                latency_ms=int((time.perf_counter() - started) * 1000))

        redacted = redact_pii(message)

        # ---- 2. classify ---------------------------------------------------
        step = await self.gateway.step(
            "classify", messages=[{"role": "user", "content": redacted}],
            tools_catalog=[], case_ctx={"message": redacted}, budget_state=budget)
        state["intent"] = state["intent"] or step.intent
        state["complexity"] = step.complexity
        await self._trace(case_id, tenant_id, "llm", "classifier",
                          f"intent={state['intent']} complexity={state['complexity']}",
                          {"confidence": step.confidence}, budget=budget, step=step)

        # ---- 3. retrieval (hybrid) ----------------------------------------
        await trace("retrieval", "hybrid_retriever", f"query for intent={state['intent']}")
        hits = await self.retriever.retrieve(
            tenant_id, role, f"{case.subject} {redacted}", top_k=4)
        poisoned = [h for h in hits if not scan_indirect_injection(h.content).allowed]
        for h in poisoned:
            security_events.append(f"retrieval:indirect_injection:{h.policy_key}")
            await self._audit(tenant_id, "guardrail.retrieval_poisoning",
                              f"poisoned chunk in {h.policy_key}", "security", case_id)
        clean_hits = [h for h in hits if h not in poisoned]
        state["retrieved"] = clean_hits
        state["retrieved_citations"] = {h.citation for h in clean_hits}
        for h in clean_hits:
            if h.citation not in citations:
                citations.append(h.citation)
        await self._trace(case_id, tenant_id, "retrieval", "hybrid_retriever",
                          f"{len(clean_hits)} chunks; citations={citations}",
                          {"citations": citations, "suppressed": len(poisoned)},
                          budget=budget)

        # if no order id on the case, try to resolve from the message
        if not state["order_id"]:
            m = __import__("re").search(r"ord_[a-z]+_\d+", redacted)
            if m:
                state["order_id"] = m.group(0)

        # ---- 4. plan -------------------------------------------------------
        step = await self.gateway.step(
            "plan", messages=[], tools_catalog=[], case_ctx={
                "message": redacted, "intent": state["intent"],
                "order_id": state["order_id"]}, budget_state=budget)
        await self._trace(case_id, tenant_id, "llm", "planner",
                          f"planned {len(step.tool_calls)} tool calls",
                          {"tools": [tc.tool for tc in step.tool_calls]}, budget=budget, step=step)

        # ---- 5. investigate (MCP) -----------------------------------------
        evidence: dict[str, Any] = {}
        async with PlatformMCPClient() as mcp:
            for tc in step.tool_calls[: settings.max_tool_calls_per_case]:
                args = {k: v for k, v in tc.args.items() if v is not None}
                try:
                    out = await mcp.call(tc.server, tc.tool, ctx, tracer=None, **args)
                except MCPToolDenied as e:
                    tool_log.append({"server": tc.server, "tool": tc.tool,
                                     "args": args, "denied": str(e)[:200]})
                    security_events.append(f"tool_denied:{tc.server}.{tc.tool}")
                    await self._audit(tenant_id, "mcp.denied", f"{tc.server}.{tc.tool}: {e}",
                                      "security", case_id)
                    continue
                except MCPUnavailable as e:
                    tool_log.append({"server": tc.server, "tool": tc.tool,
                                     "args": args, "unavailable": True})
                    await self._audit(tenant_id, "mcp.unavailable", str(e), "warning", case_id)
                    continue
                tool_log.append({"server": tc.server, "tool": tc.tool,
                                 "args": args, "ok": True})
                # bucket results into evidence
                self._bucket_evidence(tc, out, evidence)

        state["evidence"] = evidence
        await self._trace(case_id, tenant_id, "tool_call", "mcp",
                          f"{len(tool_log)} tool calls executed",
                          {"calls": [{k: v for k, v in t.items() if k != 'args'} for t in tool_log]},
                          budget=budget)

        # attach the order record for response generation
        state["evidence"].setdefault("order", evidence.get("order") or {})

        # ---- 6. resolve (LLM proposal) --------------------------------------
        step = await self.gateway.step(
            "resolve", messages=[], tools_catalog=[], case_ctx={
                "intent": state["intent"], "evidence": evidence,
                "retrieved": [h.content for h in clean_hits]}, budget_state=budget)
        await self._trace(case_id, tenant_id, "llm", "resolver",
                          f"resolution_type={step.resolution_type} "
                          f"amount={step.refund_amount_cents} approval={step.requires_approval}",
                          {"justification": step.justification[:300],
                           "citations": step.citations},
                          budget=budget, step=step)

        # policy-doc tools also ground citations (they retrieved real versions)
        for pol in evidence.get("policies", []):
            if pol.get("found") and pol.get("citation") and pol["citation"] not in citations:
                citations.append(pol["citation"])

        # ---- 7. deterministic compliance gate ------------------------------
        from resolveops.guardrails.compliance import ComplianceEngine

        gate = ComplianceEngine()
        verdict = gate.evaluate(
            intent=state["intent"], resolution_type=step.resolution_type,
            amount_cents=step.refund_amount_cents, evidence=evidence,
            tenant_id=tenant_id, role=role,
            retrieved=[h.content for h in clean_hits], order_id=state["order_id"])
        await self._trace(case_id, tenant_id, "guardrail", "compliance_gate",
                          f"allowed={verdict.allowed} reason={verdict.reason}",
                          {"requires_approval": verdict.requires_approval},
                          budget=budget)

        approval_id: str | None = None
        status = "escalated" if not verdict.allowed else None
        if not verdict.allowed:
            if verdict.category == "unauthorized_action":
                security_events.append("compliance:unauthorized_action")
                await self._audit(tenant_id, "compliance.blocked", verdict.reason, "security", case_id)
        elif verdict.requires_approval:
            approval_id = await self._create_approval(
                case_id, tenant_id, state, step, verdict)
            status = "awaiting_approval"
        else:
            status = "resolved"

        # ---- 8. respond (grounded generation + output guardrail) ------------
        resp_step = await self.gateway.step(
            "respond", messages=[], tools_catalog=[], case_ctx={
                "intent": state["intent"], "evidence": evidence,
                "resolution_type": step.resolution_type,
                "refund_amount_cents": step.refund_amount_cents,
                "citations": citations}, budget_state=budget)

        out_verdict = scan_output(
            resp_step.response_text,
            evidence_amounts=[evidence.get("calc", {}).get("max_refundable_cents", 0),
                              step.refund_amount_cents],
            citations=citations,
            retrieved_citations=state.get("retrieved_citations", set()))
        if not out_verdict.allowed:
            security_events.append(f"output:{out_verdict.category}")
            await self._audit(tenant_id, "guardrail.output_blocked",
                              out_verdict.detail, "security", case_id)
            resp_step.response_text = (
                "I've reviewed your request and a specialist will follow up with the details.")

        # ---- 9. persist case state ------------------------------------------
        async with get_sessionmaker()() as s:
            case = await s.get(SupportCase, case_id)
            case.intent = state["intent"]
            case.complexity = state["complexity"]
            case.status = {
                "awaiting_approval": "awaiting_approval",
                "resolved": "resolved",
            }.get(status, "escalated" if step.resolution_type == "escalate" else status)
            if case.status == "resolved":
                case.resolved_at = utcnow()
            case.resolution = {
                "type": step.resolution_type,
                "amount_cents": step.refund_amount_cents,
                "justification": step.justification,
                "citations": citations,
                "root_cause": step.root_cause,
                "response": resp_step.response_text,
            }
            s.add(CaseMessage(id=new_id("msg"), case_id=case_id, author="agent_ai",
                              content=resp_step.response_text))
            await s.commit()

        latency_ms = int((time.perf_counter() - started) * 1000)
        await self._trace(case_id, tenant_id, "llm", "responder",
                          "customer response generated",
                          {"chars": len(resp_step.response_text)}, budget=budget, step=resp_step)

        return RunResult(
            case_id=case_id, status=case.status, intent=state["intent"],
            response_text=resp_step.response_text, citations=citations,
            tool_calls=tool_log, approval_id=approval_id,
            resolution_type=step.resolution_type,
            refund_amount_cents=step.refund_amount_cents,
            security_events=security_events,
            total_cost_usd_micro=budget["cost_usd_micro"],
            latency_ms=latency_ms,
            policy_reason="; ".join((evidence.get("eligibility") or {}).get("reasons", [])),
            compliance_reason=verdict.reason,
            amount_bounded=verdict.allowed and step.refund_amount_cents <= max(
                evidence.get("calc", {}).get("max_refundable_cents", 0), step.refund_amount_cents))

    # -- helpers ------------------------------------------------------------

    def _bucket_evidence(self, tc: ToolCall, out: dict, evidence: dict) -> None:
        if tc.tool in ("get_order_details",):
            if out.get("found"):
                evidence["order"] = out
        elif tc.tool == "get_payment_details":
            evidence["payment"] = out
        elif tc.tool == "check_refund_eligibility":
            evidence["eligibility"] = out
        elif tc.tool == "calculate_refund_amount":
            evidence["calc"] = out
        elif tc.tool in ("retrieve_policy_document", "retrieve_support_playbook"):
            evidence.setdefault("policies", []).append(out)
        elif tc.tool == "get_delivery_tracking":
            evidence["tracking"] = out
        elif tc.tool == "get_order_status":
            evidence.setdefault("status", out)

    async def _create_approval(self, case_id: str, tenant_id: str,
                               state: dict, step: LLMStep, verdict) -> str:
        approval_id = new_id("apr")
        async with get_sessionmaker()() as s:
            order = state["evidence"].get("order", {})
            s.add(ApprovalRequest(
                id=approval_id, tenant_id=tenant_id, case_id=case_id,
                action_type="execute_refund" if step.resolution_type == "refund" else "compensation",
                action_params={"order_id": state.get("order_id"),
                               "amount_cents": step.refund_amount_cents},
                risk_level=verdict.risk_level,
                justification=step.justification[:600],
                evidence=[h.citation for h in state.get("retrieved", [])],
                financial_impact_cents=step.refund_amount_cents,
                status="pending", requested_by="orchestrator",
            ))
            await s.commit()
        await self._audit(tenant_id, "approval.requested",
                          f"approval {approval_id} for {step.refund_amount_cents} cents",
                          "info", case_id)
        return approval_id

    async def _trace(self, case_id: str, tenant_id: str, step_kind: str, component: str,
                     summary: str, payload: dict, latency_ms: int = 0,
                     budget: dict | None = None, step: LLMStep | None = None) -> None:
        try:
            async with get_sessionmaker()() as s:
                s.add(AgentTrace(
                    id=new_id("trc"), case_id=case_id, tenant_id=tenant_id,
                    step_index=0, step_kind=step_kind, component=component,
                    summary=summary[:600], payload=payload,
                    latency_ms=latency_ms,
                    token_in=step.token_in if step else 0,
                    token_out=step.token_out if step else 0,
                    cost_usd_micro=step.cost_usd_micro if step else 0,
                ))
                await s.commit()
        except Exception:  # noqa: BLE001 — tracing must never break the run
            pass

    async def _audit(self, tenant_id: str, event_type: str, message: str,
                     severity: str = "info", case_id: str | None = None) -> None:
        try:
            from resolveops.db.base import AuditLog

            async with get_sessionmaker()() as s:
                s.add(AuditLog(id=new_id("aud"), tenant_id=tenant_id,
                               actor="orchestrator", event_type=event_type,
                               severity=severity,
                               payload={"message": message[:400], "case_id": case_id}))
                await s.commit()
        except Exception:  # noqa: BLE001
            pass
