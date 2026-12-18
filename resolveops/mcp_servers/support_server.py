"""Customer Support MCP server.

Tools: get_customer_profile, get_support_history, create_support_ticket,
update_support_ticket, escalate_case.
Writes: ticket create/update/escalate require role ceiling but not approval
tokens (case metadata, not financial); refunds/cancellations are the
approval-gated writes in their own servers.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from resolveops.db.base import CaseMessage, Customer, Order, SupportCase, new_id, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.harness import EnterpriseMCPServer
from resolveops.mcp_servers.security import RiskClass, ToolMeta


class CustomerSupportServer(EnterpriseMCPServer):
    name = "support"

    def __init__(self) -> None:
        super().__init__()
        self._tool(ToolMeta("get_customer_profile", RiskClass.READ,
                            "Customer profile by id or email (tenant-scoped)."))
        self._tool(ToolMeta("get_support_history", RiskClass.READ,
                            "Past support cases for a customer (tenant-scoped)."))
        self._tool(ToolMeta("create_support_ticket", RiskClass.LOW,
                            description="Create a support case record.", read_only=False))
        self._tool(ToolMeta("update_support_ticket", RiskClass.LOW,
                            description="Update status/priority/resolution of a case.", read_only=False))
        self._tool(ToolMeta("escalate_case", RiskClass.MEDIUM,
                            description="Escalate a case to human queue with a reason.", read_only=False))

    async def _get_customer_profile_impl(self, ctx, customer_id: str | None = None, email: str | None = None) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            q = select(Customer).where(Customer.tenant_id == ctx.tenant_id)
            if customer_id:
                q = q.where(Customer.id == customer_id)
            elif email:
                q = q.where(Customer.email == email)
            else:
                return {"found": False, "error": "customer_id or email required"}
            c = (await session.execute(q)).scalar_one_or_none()
            if c is None:
                return {"found": False, "error": "customer not found in this tenant"}
            # PII discipline: no raw email to the model beyond domain tier
            return {
                "found": True, "customer_id": c.id, "tenant_id": c.tenant_id,
                "name": c.name, "tier": c.tier,
                "email_masked": c.email.split("@")[0][:2] + "***@" + c.email.split("@")[1],
            }

    async def _get_support_history_impl(self, ctx, customer_id: str, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit), 50))
        async with get_sessionmaker()() as session:
            rows = (await session.execute(
                select(SupportCase)
                .where(SupportCase.customer_id == customer_id, SupportCase.tenant_id == ctx.tenant_id)
                .order_by(SupportCase.created_at.desc()).limit(limit)
            )).scalars().all()
            return {
                "cases": [
                    {"case_id": c.id, "subject": c.subject, "status": c.status,
                     "intent": c.intent, "created_at": c.created_at.isoformat()}
                    for c in rows
                ],
                "tenant_id": ctx.tenant_id,
            }

    async def _create_support_ticket_impl(self, ctx, subject: str, message: str,
                                          customer_id: str | None = None, order_id: str | None = None,
                                          channel: str = "chat") -> dict[str, Any]:
        case = SupportCase(
            id=new_id("case"), tenant_id=ctx.tenant_id,
            customer_id=customer_id, order_id=order_id,
            channel=channel, subject=subject[:300], message=message,
            status="open", created_at=utcnow(),
        )
        async with get_sessionmaker()() as session:
            session.add(case)
            await session.commit()
        return {"case_id": case.id, "status": case.status, "tenant_id": ctx.tenant_id}

    async def _update_support_ticket_impl(self, ctx, case_id: str, status: str | None = None,
                                          priority: str | None = None, resolution: dict | None = None) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            c = (await session.execute(
                select(SupportCase).where(SupportCase.id == case_id, SupportCase.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if c is None:
                return {"success": False, "reason": "case not found in this tenant"}
            if status is not None:
                c.status = status
            if priority is not None:
                c.priority = priority
            if resolution is not None:
                c.resolution = resolution
            if status == "resolved" and c.resolved_at is None:
                c.resolved_at = utcnow()
            await session.commit()
            return {"success": True, "case_id": c.id, "status": c.status, "tenant_id": ctx.tenant_id}

    async def _escalate_case_impl(self, ctx, case_id: str, reason: str) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            c = (await session.execute(
                select(SupportCase).where(SupportCase.id == case_id, SupportCase.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if c is None:
                return {"success": False, "reason": "case not found in this tenant"}
            c.status = "escalated"
            c.priority = "high"
            session.add(CaseMessage(
                id=new_id("msg"), case_id=c.id, author="system",
                content=f"Escalated by {ctx.actor}: {reason[:300]}",
            ))
            await session.commit()
            return {"success": True, "case_id": c.id, "status": "escalated", "tenant_id": ctx.tenant_id}
