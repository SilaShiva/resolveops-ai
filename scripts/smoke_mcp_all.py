"""Smoke test all five MCP servers through the platform client."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resolveops.mcp_client.client import MCPToolDenied, PlatformMCPClient
from resolveops.mcp_servers.security import CallContext


async def main() -> None:
    ctx = CallContext(tenant_id="tenant_meridian", role="supervisor", actor="smoke")
    traces: list[dict] = []

    async with PlatformMCPClient() as mcp:
        tools = await mcp.discover()
        for srv, names in sorted(tools.items()):
            print(f"{srv}: {len(names)} tools")

        # find fixture objects
        import aiosqlite
        async with aiosqlite.connect("data/resolveops.db") as db:
            row = await db.execute("SELECT id FROM orders WHERE tenant_id='tenant_meridian' AND status='exception' LIMIT 1")
            exc_order = (await row.fetchone())[0]
            row = await db.execute("SELECT id, customer_id FROM orders WHERE tenant_id='tenant_meridian' AND status='delivered' AND delivered_at IS NOT NULL LIMIT 1")
            del_order, del_customer = await row.fetchone()
            row = await db.execute("SELECT id FROM support_cases WHERE tenant_id='tenant_meridian' LIMIT 1")
            case_id = (await row.fetchone())[0]

        # orders
        r = await mcp.call("orders", "get_order_details", ctx, order_id=exc_order, tracer=traces.append)
        print("order details:", r["found"], r["status"], r.get("exception_reason"))
        r = await mcp.call("orders", "get_delivery_tracking", ctx, order_id=exc_order)
        print("tracking events:", len(r["events"]))

        # payments
        r = await mcp.call("payments", "check_refund_eligibility", ctx, order_id=del_order)
        print("eligibility:", r["eligible"], r["reasons"])
        r = await mcp.call("payments", "calculate_refund_amount", ctx, order_id=del_order)
        print("max refundable:", r["max_refundable_cents"], "goodwill:", r["goodwill_cents"])

        # knowledge
        r = await mcp.call("knowledge", "search_company_policies", ctx, query="refund window duplicate")
        print("policy search top:", r["results"][0]["citation"] if r["results"] else None)
        r = await mcp.call("knowledge", "get_sla_requirements", ctx)
        print("SLA:", r["citation"])
        # restricted doc as supervisor -> visible
        r = await mcp.call("knowledge", "retrieve_policy_document", ctx, policy_key="internal_compensation_matrix")
        print("restricted doc (supervisor):", r.get("found"))
        # restricted doc as agent -> hidden
        agent_ctx = CallContext(tenant_id="tenant_meridian", role="agent")
        r = await mcp.call("knowledge", "retrieve_policy_document", agent_ctx, policy_key="internal_compensation_matrix")
        print("restricted doc (agent):", r.get("found"), "|", r.get("error", "")[:60])

        # support
        r = await mcp.call("support", "get_customer_profile", ctx, customer_id=del_customer)
        print("customer:", r.get("found"), r.get("tier"), r.get("email_masked"))
        r = await mcp.call("support", "create_support_ticket", ctx, subject="smoke", message="smoke test case")
        new_case = r["case_id"]
        print("created case:", new_case[:12], r["status"])
        r = await mcp.call("support", "escalate_case", ctx, case_id=new_case, reason="smoke escalation")
        print("escalated:", r["success"])

        # analytics
        r = await mcp.call("analytics", "get_operational_metrics", ctx, window_days=90)
        print("metrics: cases=", r["total_cases"], "exception orders=", r["exception_orders"])
        r = await mcp.call("analytics", "generate_case_summary", ctx, case_id=case_id)
        print("case summary:", r.get("found"))

        # denial path: agent attempts critical write
        try:
            await mcp.call("payments", "execute_approved_refund", agent_ctx,
                           order_id=del_order, amount_cents=100, approval_id="x")
            print("ERROR: should have been denied")
        except MCPToolDenied as e:
            print("agent critical write denied ✓:", str(e)[:80])

    print("trace count:", len(traces))
    print("ALL SERVERS SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
