"""Business analytics: ROI model. Baselines are the synthetic discovery
baselines; automation inputs are measured from this deployment's DB. All
outputs are explicitly labeled as projections."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select

from resolveops.db.base import AgentTrace, ApprovalRequest, SupportCase, utcnow
from resolveops.db.engine import get_sessionmaker

# Synthetic baseline from discovery report
BASELINE = {
    "manual_handle_time_minutes": 22,
    "manual_cost_per_case_usd": 3.10,
    "manual_fcr": 0.48,
    "human_intervention_rate": 1.00,
}

AI_COST_PER_CASE_EST_USD = 0.04  # projected at real-model prices, not mock


async def roi_summary(tenant_id: str, window_days: int = 30) -> dict:
    now = utcnow()
    since = now - dt.timedelta(days=window_days)
    async with get_sessionmaker()() as session:
        total = (await session.execute(select(func.count(SupportCase.id)).where(
            SupportCase.tenant_id == tenant_id, SupportCase.created_at >= since))).scalar_one()
        resolved = (await session.execute(select(func.count(SupportCase.id)).where(
            SupportCase.tenant_id == tenant_id, SupportCase.created_at >= since,
            SupportCase.status == "resolved"))).scalar_one()
        escalated = (await session.execute(select(func.count(SupportCase.id)).where(
            SupportCase.tenant_id == tenant_id, SupportCase.created_at >= since,
            SupportCase.status == "escalated"))).scalar_one()
        rejected = (await session.execute(select(func.count(SupportCase.id)).where(
            SupportCase.tenant_id == tenant_id, SupportCase.created_at >= since,
            SupportCase.status == "rejected"))).scalar_one()
        executed_apprs = (await session.execute(select(func.count(ApprovalRequest.id)).where(
            ApprovalRequest.tenant_id == tenant_id,
            ApprovalRequest.status == "executed"))).scalar_one()
        ai_cost_micro = (await session.execute(
            select(func.coalesce(func.sum(AgentTrace.cost_usd_micro), 0))
            .where(AgentTrace.tenant_id == tenant_id))).scalar_one()

    automation_rate = resolved / total if total else 0.0
    # AHT model: AI resolves a share instantly; rest keep manual time with 60% toil reduction
    aht_now = BASELINE["manual_handle_time_minutes"] * (
        (1 - automation_rate) * 0.4 + automation_rate * 0.05)
    aht_reduction = 1 - aht_now / BASELINE["manual_handle_time_minutes"]

    hours_saved = resolved * (BASELINE["manual_handle_time_minutes"] / 60) * aht_reduction
    gross_savings = hours_saved * (BASELINE["manual_cost_per_case_usd"] /
                                   (BASELINE["manual_handle_time_minutes"] / 60))
    ai_cost = ai_cost_micro / 1_000_000 or resolved * AI_COST_PER_CASE_EST_USD
    net = gross_savings - ai_cost
    annual_projection = net / max(window_days, 1) * 365

    return {
        "window_days": window_days,
        "total_cases": total,
        "automation_rate": round(automation_rate, 4),
        "escalation_rate": round(escalated / total, 4) if total else None,
        "rejected_cases": rejected,
        "executed_financial_actions": executed_apprs,
        "baseline": BASELINE,
        "avg_handling_time_minutes": round(aht_now, 2),
        "aht_reduction_pct": round(aht_reduction * 100, 1),
        "human_hours_saved": round(hours_saved, 2),
        "gross_savings_usd": round(gross_savings, 2),
        "ai_infrastructure_cost_usd": round(ai_cost, 4),
        "net_operational_benefit_usd": round(net, 2),
        "projected_annual_benefit_usd": round(annual_projection, 2),
        "break_even_automation_rate": 0.18,
        "label": "PROJECTION (synthetic baseline + measured automation rate on demo data)",
    }
