"""Payments & Refunds MCP server.

Reads: payment details, transaction history, refund eligibility (deterministic
policy math), refund amount calculation.
Write: execute_approved_refund â€” requires bound approval token; the server
re-verifies eligibility, enforces idempotency (duplicate execution blocked),
and writes a refund transaction + audit record. All financial operations are
simulated (no real money movement anywhere in this codebase).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select

from resolveops.db.base import AuditLog, Order, PaymentTransaction, ensure_utc, new_id, utcnow
from resolveops.db.engine import get_sessionmaker
from resolveops.mcp_servers.harness import EnterpriseMCPServer
from resolveops.mcp_servers.security import RiskClass, ToolMeta


class PaymentsRefundsServer(EnterpriseMCPServer):
    name = "payments"

    def __init__(self) -> None:
        super().__init__()
        self._tool(ToolMeta("get_payment_details", RiskClass.READ,
                            "Payment transactions for one order (tenant-scoped)."))
        self._tool(ToolMeta("get_transaction_history", RiskClass.READ,
                            "Recent transaction history for the tenant or one order."))
        self._tool(ToolMeta("check_refund_eligibility", RiskClass.READ,
                            "Deterministic refund-eligibility check against tenant policy."))
        self._tool(ToolMeta("calculate_refund_amount", RiskClass.READ,
                            "Compute refund amount for an order per policy (deterministic)."))
        self._tool(ToolMeta("execute_approved_refund", RiskClass.CRITICAL,
                            description="Execute a simulated refund (write). Requires bound approval "
                            "token; idempotent; server re-verifies eligibility.",
                            read_only=False, requires_approval=True))

    # -- helpers ------------------------------------------------------------

    async def _load_order(self, tenant_id: str, order_id: str) -> Order | None:
        async with get_sessionmaker()() as session:
            row = await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == tenant_id)
            )
            return row.scalar_one_or_none()

    async def _refunded_cents(self, tenant_id: str, order_id: str) -> int:
        async with get_sessionmaker()() as session:
            rows = (await session.execute(
                select(PaymentTransaction).where(
                    PaymentTransaction.order_id == order_id,
                    PaymentTransaction.tenant_id == tenant_id,
                    PaymentTransaction.kind == "refund",
                    PaymentTransaction.status == "success",
                )
            )).scalars().all()
            return sum(t.amount_cents for t in rows)

    # -- implementations ----------------------------------------------------

    async def _get_payment_details_impl(self, ctx, order_id: str) -> dict[str, Any]:
        async with get_sessionmaker()() as session:
            o = (await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if o is None:
                return {"found": False, "error": "order not found in this tenant"}
            txns = (await session.execute(
                select(PaymentTransaction).where(PaymentTransaction.order_id == o.id)
                .order_by(PaymentTransaction.created_at.asc())
            )).scalars().all()
            refunded = sum(t.amount_cents for t in txns if t.kind == "refund" and t.status == "success")
            return {
                "found": True,
                "order_id": o.id,
                "tenant_id": o.tenant_id,
                "captured_cents": sum(t.amount_cents for t in txns if t.kind == "capture" and t.status == "success"),
                "refunded_cents": refunded,
                "transactions": [
                    {"id": t.id, "kind": t.kind, "amount_cents": t.amount_cents,
                     "status": t.status, "gateway_ref": t.gateway_ref,
                     "idempotency_key": t.idempotency_key,
                     "created_at": t.created_at.isoformat()}
                    for t in txns
                ],
            }

    async def _get_transaction_history_impl(self, ctx, order_id: str | None = None, limit: int = 20) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        async with get_sessionmaker()() as session:
            q = select(PaymentTransaction).where(PaymentTransaction.tenant_id == ctx.tenant_id)
            if order_id:
                q = q.where(PaymentTransaction.order_id == order_id)
            q = q.order_by(PaymentTransaction.created_at.desc()).limit(limit)
            rows = (await session.execute(q)).scalars().all()
            return {
                "transactions": [
                    {"id": t.id, "order_id": t.order_id, "kind": t.kind,
                     "amount_cents": t.amount_cents, "status": t.status,
                     "created_at": t.created_at.isoformat()}
                    for t in rows
                ],
                "tenant_id": ctx.tenant_id,
            }

    async def _check_refund_eligibility_impl(self, ctx, order_id: str) -> dict[str, Any]:
        """Deterministic eligibility per tenant policy. Never uses an LLM."""
        from resolveops.db.base import Tenant

        async with get_sessionmaker()() as session:
            o = (await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if o is None:
                return {"eligible": False, "reason": "order not found in this tenant"}
            tenant = await session.get(Tenant, ctx.tenant_id)
            cfg = tenant.config if tenant else {}
            window_days = int(cfg.get("refund_window_days", 30))
            now = utcnow()

            reasons: list[str] = []
            eligible = True

            if o.status == "delivered":
                days_since = (now - ensure_utc(o.delivered_at)).days
                if days_since > window_days:
                    eligible = False
                    reasons.append(f"delivered {days_since} days ago; refund window is {window_days} days")
            elif o.status == "cancelled":
                captured = (await session.execute(
                    select(PaymentTransaction).where(
                        PaymentTransaction.order_id == o.id,
                        PaymentTransaction.kind == "capture",
                        PaymentTransaction.status == "success",
                    )
                )).scalars().all()
                if not captured:
                    eligible = False
                    reasons.append("order cancelled; no successful capture to refund")
            elif o.status in ("placed", "confirmed", "packed"):
                eligible = False
                reasons.append(f"order status '{o.status}': nothing captured yet")
            # exception & shipped: eligible pending investigation evidence

            refunded = await self._refunded_cents(ctx.tenant_id, o.id)
            if refunded >= o.order_value_cents:
                eligible = False
                reasons.append("order already fully refunded (duplicate refund blocked)")

            return {
                "eligible": eligible,
                "order_id": o.id,
                "tenant_id": ctx.tenant_id,
                "refund_window_days": window_days,
                "already_refunded_cents": refunded,
                "order_value_cents": o.order_value_cents,
                "reasons": reasons,
            }

    async def _calculate_refund_amount_impl(self, ctx, order_id: str) -> dict[str, Any]:
        from resolveops.db.base import Tenant

        async with get_sessionmaker()() as session:
            o = (await session.execute(
                select(Order).where(Order.id == order_id, Order.tenant_id == ctx.tenant_id)
            )).scalar_one_or_none()
            if o is None:
                return {"found": False, "error": "order not found in this tenant"}
            tenant = await session.get(Tenant, ctx.tenant_id)
            cfg = tenant.config if tenant else {}

            refunded = await self._refunded_cents(ctx.tenant_id, o.id)
            remaining = max(0, o.order_value_cents - refunded)

            # late-delivery goodwill per policy
            goodwill = 0
            is_late = (o.status == "delivered" and o.delivered_at is not None
                       and o.delivered_at > o.placed_at + dt.timedelta(days=o.promised_days))
            if is_late and remaining > 0:
                goodwill = int(cfg.get("late_delivery_compensation_cents", 0))

            return {
                "found": True,
                "order_id": o.id,
                "tenant_id": ctx.tenant_id,
                "max_refundable_cents": remaining + goodwill,
                "order_value_cents": o.order_value_cents,
                "already_refunded_cents": refunded,
                "goodwill_cents": goodwill,
                "is_late": is_late,
            }

    async def _execute_approved_refund_impl(self, ctx, order_id: str, amount_cents: int,
                                            reason: str = "", approval_id: str = "") -> dict[str, Any]:
        # Deterministic re-verification â€” the approval token proves a human approved
        # THESE params; the server still refuses if state changed since.
        elig = await self._check_refund_eligibility_impl(ctx, order_id)
        if not elig.get("eligible", False):
            return {"success": False, "reason": "state changed: no longer eligible", "detail": elig}

        calc = await self._calculate_refund_amount_impl(ctx, order_id)
        if int(amount_cents) > calc["max_refundable_cents"]:
            return {"success": False, "reason": "requested amount exceeds max refundable",
                    "max_refundable_cents": calc["max_refundable_cents"]}

        async with get_sessionmaker()() as session:
            # idempotency: same approval executed twice -> blocked
            dup = (await session.execute(
                select(PaymentTransaction).where(
                    PaymentTransaction.idempotency_key == f"ref_{order_id}_{approval_id}"
                )
            )).scalar_one_or_none()
            if dup is not None:
                return {"success": False, "reason": "duplicate execution blocked (idempotency key seen)",
                        "existing_transaction_id": dup.id}

            txn = PaymentTransaction(
                id=new_id("txn"), tenant_id=ctx.tenant_id, order_id=order_id,
                kind="refund", amount_cents=int(amount_cents), status="success",
                gateway_ref=f"sim_{new_id('gw')}",
                idempotency_key=f"ref_{order_id}_{approval_id}",
            )
            session.add(txn)
            session.add(AuditLog(
                id=new_id("aud"), tenant_id=ctx.tenant_id, actor=ctx.actor,
                event_type="refund.executed", severity="info",
                payload={"order_id": order_id, "amount_cents": amount_cents,
                         "reason": reason[:200], "approval_id": approval_id,
                         "transaction_id": txn.id, "simulated": True},
            ))
            await session.commit()
            return {
                "success": True, "transaction_id": txn.id, "order_id": order_id,
                "amount_cents": int(amount_cents), "simulated": True,
                "tenant_id": ctx.tenant_id,
            }
