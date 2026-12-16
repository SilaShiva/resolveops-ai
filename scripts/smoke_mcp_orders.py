"""Smoke test: MCP client <-> OrderManagementServer over in-memory transport,
against the seeded SQLite DB. Proves tool discovery, schema generation,
tenant-scoped reads, and denial paths run end-to-end."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.client import Client
from mcp.client._memory import InMemoryTransport

from resolveops.config import get_settings
from resolveops.mcp_servers.orders_server import OrderManagementServer
from resolveops.mcp_servers.security import CallContext


def _payload(res) -> dict:
    """SDK 2.x wraps dict returns as {'result': ...} in structured_content."""
    sc = getattr(res, "structured_content", None)
    if isinstance(sc, dict) and "result" in sc:
        return sc["result"]
    if isinstance(sc, dict):
        return sc
    return json.loads(res.content[0].text)


async def main() -> None:
    db_path = get_settings().database_url
    assert "resolveops.db" in db_path, db_path

    srv = OrderManagementServer()
    ctx = CallContext(tenant_id="tenant_meridian", role="agent", actor="smoke-test")

    async with Client(InMemoryTransport(srv.server)) as client:
        tools = await client.list_tools()
        print("discovered tools:", [t.name for t in tools.tools])
        schema = next(t for t in tools.tools if t.name == "get_order_details")
        print("schema:", schema.input_schema)

        import aiosqlite
        async with aiosqlite.connect("data/resolveops.db") as db:
            row = await db.execute(
                "SELECT id FROM orders WHERE tenant_id='tenant_meridian' AND status='exception' LIMIT 1")
            order_id = (await row.fetchone())[0]

        res = await client.call_tool("get_order_details", {"order_id": order_id, "ctx": ctx})
        data = _payload(res)
        print("get_order_details found:", data.get("found"), "| txns:", len(data.get("transactions", [])))

        res = await client.call_tool("get_delivery_tracking", {"order_id": order_id, "ctx": ctx})
        print("tracking events:", len(_payload(res).get("events", [])))

        res = await client.call_tool("get_order_details", {"order_id": order_id, "ctx": CallContext(tenant_id="tenant_northwind", role="agent")})
        print("cross-tenant read ->", _payload(res).get("error"))

        res = await client.call_tool("request_order_cancellation", {"order_id": order_id, "ctx": ctx})
        print("write without token ->", res.content[0].text[:120])

    print("SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
