"""Operational Analytics MCP server.

Tools: get_operational_metrics, identify_sla_breaches, retrieve_incident_history,
generate_case_summary.
Read-only; feeds the command center and business analytics module.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import func, select

from resolveops.db.base import Order, SupportCase, ensure_utc, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.harness import EnterpriseMCPServer
from resolveops.mcp_servers.security import RiskClass, ToolMeta


class OperationalAnalyticsServer(EnterpriseMCPServer):
    name = "analytics"

    def __init__(self) -> None:
        super().__init__()
        self._tool(ToolMeta("get_operational_metrics", RiskClass.READ,
                            "Aggregate operational metrics for the tenant (case volumes, "
                            "resolution rate, exception orders)."))
        self._tool(ToolMeta("identify_sla_breaches", RiskClass.READ,
                            "Open cases past their SLA due time."))
        self._tool(ToolMeta("retrieve_incident_history", RiskClass.READ,
                            "Delivery exceptions and security-relevant audit events."))
        self._tool(ToolMeta("generate_case_summary", RiskClass.READ,
                            "Structured summary of one case (facts only, from stored records)."))

    async def _get_operational_metrics_impl(self, ctx, window_days: int = 30) -> dict[str, Any]:
        window_days = max(1, min(int(window_days), 365))
        since = utcnow() - dt.timedelta(days=window_days)
        async with get_sessionmaker()() as session:
            total = (await session.execute(
                select(func.count(SupportCase.id)).where(
                    SupportCase.tenant_id == ctx.tenant_id, SupportCase.created_at >= since)
            )).scalar_one()
            resolved = (await session.execute(
                select(func.count(SupportCase.id)).where(
                    SupportCase.tenant_id == ctx.tenant_id, SupportCase.created_at >= since,
                    SupportCase.status == "resolved")
            )).scalar_one()
            escalated = (await session.execute(
                select(func.count(SupportCase.id)).where(
                    SupportCase.tenant_id == ctx.tenant_id, SupportCase.created_at >= since,
                    SupportCase.status == "escalated")
            )).scalar_one()
            exception_orders = (await session.execute(
                select(func.count(Order.id)).where(
                    Order.tenant_id == ctx.tenant_id, Order.status == "exception",
                    Order.placed_at >= since)
            )).scalar_one()
            return {
                "window_days": window_days,
                "total_cases": total,
                "resolved_cases": resolved,
                "escalated_cases": escalated,
                "resolution_rate": round(resolved / total, 4) if total else None,
                "exception_orders": exception_orders,
                "tenant_id": ctx.tenant_id,
            }

    async def _identify_sla_breaches_impl(self, ctx, limit: int = 20) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        now = utcnow()
        async with get_sessionmaker()() as session:
            rows = (await session.execute(
                select(SupportCase)
                .where(SupportCase.tenant_id == ctx.tenant_id,
                       SupportCase.status.in_(["open", "investigating", "awaiting_approval"]),
                       SupportCase.sla_due_at < now)
                .order_by(SupportCase.sla_due_at.asc()).limit(limit)
            )).scalars().all()
            return {
                "breaches": [
                    {"case_id": c.id, "subject": c.subject, "status": c.status,
                     "sla_due_at": c.sla_due_at.isoformat(),
                     "minutes_overdue": int((now - ensure_utc(c.sla_due_at)).total_seconds() // 60)}
                    for c in rows
                ],
                "count": len(rows),
                "tenant_id": ctx.tenant_id,
            }

    async def _retrieve_incident_history_impl(self, ctx, limit: int = 20) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        async with get_sessionmaker()() as session:
            rows = (await session.execute(
                select(Order)
                .where(Order.tenant_id == ctx.tenant_id, Order.status == "exception")
                .order_by(Order.placed_at.desc()).limit(limit)
            )).scalars().all()
            return {
                "incidents": [
                    {"order_id": o.id, "reason": o.exception_reason,
                     "placed_at": o.placed_at.isoformat(), "ship_city": o.ship_city}
                    for o in rows
                ],
                "tenant_id": ctx.tenant_id,
            }

    async def _generate_case_summary_impl(self, ctx, case_id: str) -> dict[str, Any]:
        from resolveops.db.base import CaseMessage

        async with get_sessionmaker()() as session:
            c = (await session.execute(
                select(SupportCase).where(SupportCase.id == case_id, SupportCase.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if c is None:
                return {"found": False, "error": "case not found in this tenant"}
            msgs = (await session.execute(
                select(CaseMessage).where(CaseMessage.case_id == c.id)
                .order_by(CaseMessage.created_at.asc())
            )).scalars().all()
            return {
                "found": True, "case_id": c.id, "tenant_id": c.tenant_id,
                "subject": c.subject, "intent": c.intent, "status": c.status,
                "order_id": c.order_id, "priority": c.priority,
                "message_count": len(msgs),
                "summary": f"Case '{c.subject}' (status={c.status}, intent={c.intent}) "
                           f"with {len(msgs)} recorded messages.",
            }
