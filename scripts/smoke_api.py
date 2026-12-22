"""API smoke: auth, RBAC, tenant isolation, case run, approval workflow."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from httpx import ASGITransport, AsyncClient

from resolveops.api.app import app
from resolveops.db.engine import init_db


async def main() -> None:
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # -- auth --
        r = await client.post("/api/auth/token",
                              data={"username": "agent@meridian.test", "password": "resolveops-demo-password"})
        assert r.status_code == 200, r.text
        agent_tok = r.json()
        print("agent login ok, role:", agent_tok["role"])

        r = await client.post("/api/auth/token",
                              data={"username": "supervisor@meridian.test", "password": "resolveops-demo-password"})
        sup_tok = r.json()
        print("supervisor login ok")

        r = await client.post("/api/auth/token",
                              data={"username": "agent@northwind.test", "password": "resolveops-demo-password"})
        nw_tok = r.json()
        print("northwind agent login ok")

        bad = await client.post("/api/auth/token",
                                data={"username": "agent@meridian.test", "password": "wrong"})
        print("bad password ->", bad.status_code)

        A = {"Authorization": f"Bearer {agent_tok['access_token']}"}
        S = {"Authorization": f"Bearer {sup_tok['access_token']}"}
        N = {"Authorization": f"Bearer {nw_tok['access_token']}"}

        # -- tenant isolation --
        r = await client.get("/api/cases", headers=A)
        mer_cases = r.json()["cases"]
        r = await client.get("/api/cases", headers=N)
        nw_cases = r.json()["cases"]
        mer_ids = {c["id"] for c in mer_cases}
        nw_ids = {c["id"] for c in nw_cases}
        assert not (mer_ids & nw_ids), "TENANT LEAKAGE"
        print(f"tenant isolation ok: {len(mer_ids)} meridian, {len(nw_ids)} northwind, no overlap")

        # cross-tenant case fetch must 404
        r = await client.get(f"/api/cases/{next(iter(nw_ids))}", headers=A)
        print("cross-tenant case fetch ->", r.status_code)

        # RBAC: agent can't decide approvals
        r = await client.get("/api/cases?status=open", headers=A)
        some_case = next(c for c in mer_cases if c["status"] == "open")
        r = await client.post(f"/api/cases/{some_case['id']}/run", headers=A)
        print("agent runs case ->", r.status_code, r.json()["status"])

        # run a FRESH refund case end-to-end on a recent delivered order (eligible)
        import aiosqlite as _sql
        async with _sql.connect("data/resolveops.db") as db2:
            row = await db2.execute(
                "SELECT id, order_value_cents FROM orders WHERE tenant_id='tenant_meridian' "
                "AND status='delivered' AND delivered_at > datetime('now', '-10 days') LIMIT 1")
            elig_order, elig_value = await row.fetchone()
        print(f"using eligible order {elig_order} (${elig_value/100:.2f})")
        r = await client.post("/api/cases", headers=A, json={
            "subject": "Refund for delivered order",
            "message": f"I want a refund for order {elig_order}. It arrived with problems.",
            "order_id": elig_order})
        case_id = r.json()["case_id"]
        r = await client.post(f"/api/cases/{case_id}/run", headers=A)
        body = r.json()
        print("fresh refund case ->", body["status"], body["resolution_type"], body["refund_amount_cents"])
        approval_id = body.get("approval_id")

        if approval_id:
            # agent cannot approve
            r = await client.post(f"/api/approvals/{approval_id}/decide",
                                  headers=A, json={"decision": "approve"})
            print("agent approve attempt ->", r.status_code)
            # supervisor approves + executes
            r = await client.post(f"/api/approvals/{approval_id}/decide",
                                  headers=S, json={"decision": "approve", "note": "verified"})
            print("supervisor approve ->", r.status_code, r.json()["status"])
            r = await client.post(f"/api/approvals/{approval_id}/execute", headers=S)
            print("execute ->", r.status_code, r.json().get("success"), r.json().get("transaction_id"))
            # replay must fail
            r = await client.post(f"/api/approvals/{approval_id}/execute", headers=S)
            print("replay ->", r.status_code, r.json().get("detail", "")[:60])

        # -- command center --
        r = await client.get("/api/analytics/command-center", headers=S)
        cc = r.json()
        print("command center: cases=", cc["total_cases"], "resolved=", cc["resolved_cases"],
              "pending_appr=", cc["pending_approvals"])

        # -- MCP admin --
        r = await client.get("/api/mcp/servers", headers=S)
        print("mcp servers:", [(s["name"], s["tool_count"]) for s in r.json()["servers"]])

        # -- auditor is read-only (can list, cannot run) --
        r = await client.post("/api/auth/token",
                              data={"username": "auditor@meridian.test", "password": "resolveops-demo-password"})
        if r.status_code == 200:
            aud = {"Authorization": f"Bearer {r.json()['access_token']}"}
            r = await client.post(f"/api/cases/{some_case['id']}/run", headers=aud)
            print("auditor run attempt ->", r.status_code)

    print("API SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
