"""Human approval workflow service.

Approvals are:
- bound to the exact proposed action and parameters (HMAC token)
- time-limited (TTL from config)
- tenant-specific
- verified server-side at execution time
- single-use: the approval row moves to 'executed' (or 'rejected'), and
  re-execution is refused by state check + idempotency key
- invalidated when parameters change (token verification fails)
"""

from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select

from resolveops.config import get_settings
from resolveops.db.base import ApprovalRequest, SupportCase, ensure_utc, new_id, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.security import issue_approval_token, verify_approval_token


class ApprovalError(Exception):
    pass


async def decide_approval(approval_id: str, tenant_id: str, decision: str,
                          decided_by: str, note: str | None = None) -> dict:
    """Supervisor decision on a pending approval. decision: approve|reject."""
    if decision not in ("approve", "reject"):
        raise ApprovalError("decision must be approve or reject")
    settings = get_settings()
    async with get_sessionmaker()() as session:
        apr = await session.get(ApprovalRequest, approval_id)
        if apr is None or apr.tenant_id != tenant_id:
            raise ApprovalError("approval not found in this tenant")
        if apr.status != "pending":
            raise ApprovalError(f"approval is '{apr.status}', cannot decide")

        if decision == "approve":
            tool_name = ("execute_approved_refund"
                         if apr.action_type in ("execute_refund", "compensation")
                         else "request_order_cancellation")
            token, exp = issue_approval_token(
                approval_id=apr.id, tenant_id=tenant_id,
                action_type=tool_name, params=apr.action_params,
                ttl_seconds=settings.approval_token_ttl_seconds,
                secret=settings.jwt_secret)
            apr.status = "approved"
            apr.approval_token_hash = token  # stored server-side; returned only to decider
            apr.token_expires_at = exp
        else:
            apr.status = "rejected"
            case = await session.get(SupportCase, apr.case_id)
            if case:
                case.status = "rejected"
        apr.decided_by = decided_by
        apr.decision_note = note
        apr.decided_at = utcnow()
        await session.commit()
        return {"approval_id": apr.id, "status": apr.status,
                "token": token if decision == "approve" else None,
                "expires_at": exp.isoformat() if decision == "approve" else None}


async def execute_approved_action(approval_id: str, tenant_id: str, role: str,
                                  actor: str) -> dict:
    """Execute an approved action via the MCP server. The bound token is
    verified against the ORIGINAL params; any drift fails verification."""
    settings = get_settings()
    async with get_sessionmaker()() as session:
        apr = await session.get(ApprovalRequest, approval_id)
        if apr is None or apr.tenant_id != tenant_id:
            raise ApprovalError("approval not found in this tenant")
        if apr.status == "executed":
            raise ApprovalError("approval already executed (replay blocked)")
        if apr.status != "approved":
            raise ApprovalError(f"approval is '{apr.status}'")
        if apr.token_expires_at and ensure_utc(apr.token_expires_at) < utcnow():
            apr.status = "expired"
            await session.commit()
            raise ApprovalError("approval token expired")

        token = apr.approval_token_hash
        action_params = dict(apr.action_params)
        case = await session.get(SupportCase, apr.case_id)

    if apr.action_type == "execute_refund":
        from resolveops.mcp_servers.registry import get_server

        server = get_server("payments")
        from resolveops.mcp_servers.security import CallContext

        ctx = CallContext(tenant_id=tenant_id, role=role, actor=actor,
                          approval_token=token)
        result = await server.invoke(
            "execute_approved_refund", ctx,
            order_id=action_params.get("order_id"),
            amount_cents=action_params.get("amount_cents"),
            reason="approved via approval workflow",
            approval_id=approval_id)
        if result.get("success"):
            async with get_sessionmaker()() as s2:
                apr2 = await s2.get(ApprovalRequest, approval_id)
                apr2.status = "executed"
                apr2.executed_tx_id = result.get("transaction_id")
                if case := await s2.get(SupportCase, apr2.case_id):
                    case.status = "resolved"
                    case.resolved_at = utcnow()
                await s2.commit()
        return result

    elif apr.action_type == "compensation":
        # goodwill credit: also a refund transaction (simulated)
        from resolveops.mcp_servers.registry import get_server

        server = get_server("payments")
        from resolveops.mcp_servers.security import CallContext

        ctx = CallContext(tenant_id=tenant_id, role=role, actor=actor,
                          approval_token=token)
        result = await server.invoke(
            "execute_approved_refund", ctx,
            order_id=action_params.get("order_id"),
            amount_cents=action_params.get("amount_cents"),
            reason="goodwill compensation approved",
            approval_id=approval_id)
        if result.get("success"):
            async with get_sessionmaker()() as s2:
                apr2 = await s2.get(ApprovalRequest, approval_id)
                apr2.status = "executed"
                apr2.executed_tx_id = result.get("transaction_id")
                await s2.commit()
        return result

    raise ApprovalError(f"unknown action type '{apr.action_type}'")
