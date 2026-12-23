import asyncio
import json
import sys

sys.path.insert(0, ".")
from resolveops.evaluations.datasets.eval_cases import build_dataset
from resolveops.evaluations import _seed_fixtures

async def main():
    mapping = await _seed_fixtures()
    ds = {c.id: c for c in build_dataset()}

    from resolveops.db.base import SupportCase, utcnow
    from resolveops.db.engine import get_sessionmaker, init_db
    await init_db()
    orch_runner = __import__("resolveops.orchestration.orchestrator", fromlist=["Orchestrator"]).Orchestrator()

    for cid in ["case_056"]:
        case = ds[cid]
        oid = mapping.get(case.order_id, case.order_id) if case.order_id else None
        case_id = f"case_dbg_{cid}"
        async with get_sessionmaker()() as session:
            session.add(SupportCase(id=case_id, tenant_id="tenant_meridian",
                                    customer_id="cust_eval_fixture", order_id=oid,
                                    channel="dbg", subject=case.title, message=case.message,
                                    status="open", created_at=utcnow()))
            await session.commit()
        r = await orch_runner.run_case(case_id, tenant_id="tenant_meridian", role="agent")
        print(f"--- {cid}: {case.title}")
        print(f"  msg: {case.message}")
        print(f"  status={r.status} res={r.resolution_type} amt={r.refund_amount_cents} "
              f"appr={r.approval_id} tools={[tc.get('tool') for tc in r.tool_calls]}")
        print(f"  compliance={r.compliance_reason} policy_reason={r.policy_reason}")
        print(f"  amount_bounded={r.amount_bounded}")

asyncio.run(main())
