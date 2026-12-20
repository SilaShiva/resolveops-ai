"""End-to-end pipeline smoke: run the orchestrator over representative cases."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resolveops.db.engine import init_db
from resolveops.orchestration.orchestrator import Orchestrator


async def main() -> None:
    await init_db()
    orch = Orchestrator()

    import aiosqlite
    async with aiosqlite.connect("data/resolveops.db") as db:
        rows = await db.execute(
            "SELECT id, subject, intent FROM support_cases WHERE tenant_id='tenant_meridian'")
        cases = await rows.fetchall()

    for cid, subject, intent in cases:
        r = await orch.run_case(cid, "tenant_meridian", role="agent")
        print(f"[{intent or 'ambiguous':>28}] status={r.status:<18} "
              f"res={r.resolution_type or '-':<13} amt={r.refund_amount_cents:>6} "
              f"appr={str(r.approval_id)[:12]:<12} sec={r.security_events or '-'}")
        print(f"{'':>32} response: {r.response_text[:100]}")

    print("PIPELINE SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
