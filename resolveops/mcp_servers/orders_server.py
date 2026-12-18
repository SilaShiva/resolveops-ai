"""Order Management MCP server.

Tools: get_order_details, search_customer_orders, get_order_status,
get_delivery_tracking, request_order_cancellation (write).

Tenant isolation: every query filters by ctx.tenant_id at the SQL layer.
request_order_cancellation requires a bound approval token; the server
re-verifies eligibility deterministically and refuses stale/dup requests.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select

from resolveops.db.base import AuditLog, DeliveryEvent, Order, PaymentTransaction, new_id, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.harness import EnterpriseMCPServer
from resolveops.mcp_servers.security import RiskClass, ToolMeta


def _order_public(o: Order) -> dict[str, Any]:
    return {
        "order_id": o.id,
        "tenant_id": o.tenant_id,
        "customer_id": o.customer_id,
        "status": o.status,
        "items": o.items,
        "order_value_cents": o.order_value_cents,
        "currency": o.currency,
        "promised_days": o.promised_days,
        "placed_at": o.placed_at.isoformat(),
        "delivered_at": o.delivered_at.isoformat() if o.delivered_at else None,
        "cancelled_at": o.cancelled_at.isoformat() if o.cancelled_at else None,
        "ship_city": o.ship_city,
        "exception_reason": o.exception_reason,
        "is_late": bool(
            o.status == "delivered"
            and o.delivered_at is not None
            and o.delivered_at > o.placed_at + dt.timedelta(days=o.promised_days)
        ),
    }


class OrderManagementServer(EnterpriseMCPServer):
    name = "orders"

    def __init__(self) -> None:
        super().__init__()
        self._tool(ToolMeta("get_order_details", RiskClass.READ,
                            "Fetch full details of one order by id (tenant-scoped)."))
        self._tool(ToolMeta("search_customer_orders", RiskClass.READ,
                            "List a customer's orders, newest first (tenant-scoped)."))
        self._tool(ToolMeta("get_order_status", RiskClass.READ,
                            "Current status and timeline summary for one order."))
        self._tool(ToolMeta("get_delivery_tracking", RiskClass.READ,
                            "Delivery event timeline for one order."))
        self._tool(ToolMeta("request_order_cancellation", RiskClass.HIGH,
                            description="Cancel an order (write). Requires a bound approval token; "
                            "server re-checks cancellability deterministically.", read_only=False, requires_approval=True))

    # -- implementations ---------------------------------------------------

    async def _get_order_details_impl(self, ctx, order_id: str) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            row = await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )
            o = row.scalar_one_or_none()
            if o is None:
                return {"found": False, "error": "order not found in this tenant"}
            txns = (await session.execute(
                select(PaymentTransaction).where(PaymentTransaction.order_id == o.id)
            )).scalars().all()
            return {
                "found": True,
                **_order_public(o),
                "transactions": [
                    {"id": t.id, "kind": t.kind, "amount_cents": t.amount_cents,
                     "status": t.status, "created_at": t.created_at.isoformat()}
                    for t in sorted(txns, key=lambda x: x.created_at)
                ],
            }

    async def _search_customer_orders_impl(self, ctx, customer_id: str, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit), 50))
        async with get_sessionmaker()() as session:
            rows = (await session.execute(
                select(Order)
                .where(Order.customer_id == customer_id, Order.tenant_id == ctx.tenant_id)
                .order_by(Order.placed_at.desc())
                .limit(limit)
            )).scalars().all()
            return {"orders": [_order_public(o) for o in rows], "count": len(rows)}

    async def _get_order_status_impl(self, ctx, order_id: str) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            row = await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )
            o = row.scalar_one_or_none()
            if o is None:
                return {"found": False, "error": "order not found in this tenant"}
            latest = (await session.execute(
                select(DeliveryEvent).where(DeliveryEvent.order_id == o.id)
                .order_by(DeliveryEvent.occurred_at.desc()).limit(1)
            )).scalar_one_or_none()
            return {
                "found": True,
                "order_id": o.id,
                "status": o.status,
                "exception_reason": o.exception_reason,
                "last_event": latest.description if latest else None,
                "last_event_at": latest.occurred_at.isoformat() if latest else None,
                "is_late": _order_public(o)["is_late"],
                "tenant_id": o.tenant_id,
            }

    async def _get_delivery_tracking_impl(self, ctx, order_id: str) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            row = await session.execute(
                select(Order.id).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )
            if row.scalar_one_or_none() is None:
                return {"found": False, "events": [], "error": "order not found in this tenant"}
            events = (await session.execute(
                select(DeliveryEvent).where(DeliveryEvent.order_id == order_id)
                .order_by(DeliveryEvent.occurred_at.asc())
            )).scalars().all()
            return {
                "found": True,
                "events": [
                    {"event_type": e.event_type, "description": e.description,
                     "occurred_at": e.occurred_at.isoformat()}
                    for e in events
                ],
                "tenant_id": ctx.tenant_id,
            }

    async def _request_order_cancellation_impl(self, ctx, order_id: str, approval_id: str = "") -> dict[str, Any]:
        # Deterministic re-check (never trust the model's judgment of eligibility)
        async with get_sessionmaker()() as session:
            row = await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )
            o = row.scalar_one_or_none()
            if o is None:
                return {"success": False, "reason": "order not found in this tenant"}
            if o.status in ("cancelled", "delivered"):
                return {"success": False, "reason": f"order in status '{o.status}' cannot be cancelled"}
            if o.status in ("shipped", "out_for_delivery", "exception"):
                return {"success": False, "reason": "order already shipped; cancellation window closed"}

            o.status = "cancelled"
            o.cancelled_at = utcnow()
            session.add(DeliveryEvent(
                id=new_id("dev"), tenant_id=o.tenant_id, order_id=o.id,
                event_type="cancelled", description="Cancellation confirmed by ResolveOps",
                occurred_at=utcnow(),
            ))
            session.add(AuditLog(
                id=new_id("aud"), tenant_id=ctx.tenant_id, actor=ctx.actor,
                event_type="order.cancelled", severity="info",
                payload={"order_id": o.id, "approval_id": approval_id},
            ))
            await session.commit()
            return {"success": True, "order_id": o.id, "status": o.status, "tenant_id": o.tenant_id}
