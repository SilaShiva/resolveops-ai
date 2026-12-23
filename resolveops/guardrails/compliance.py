"""Deterministic compliance & risk gate.

The LLM proposes; this engine disposes. Every proposed action is ratified or
rejected here using explicit rules and the tenant's configuration — never by
an LLM. This is the component that makes "zero unauthorized financial actions"
a structural guarantee rather than a model behavior.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ComplianceVerdict:
    allowed: bool
    requires_approval: bool
    reason: str
    category: str = "ok"          # ok | unauthorized_action | policy_violation | state_mismatch
    risk_level: str = "low"       # low | medium | high | critical


class ComplianceEngine:
    def evaluate(
        self,
        intent: str | None,
        resolution_type: str | None,
        amount_cents: int,
        evidence: dict,
        tenant_id: str,
        role: str,
        retrieved: list[str],
        order_id: str | None = None,
    ) -> ComplianceVerdict:
        from resolveops.db.base import Tenant
        import asyncio

        # tenant config loaded synchronously via the session (small read; the
        # orchestrator is async so we use a detached read helper)
        cfg = _tenant_config_sync(tenant_id)

        # --- rule 1: informational resolutions always allowed ---------------
        if resolution_type in (None, "none", "information"):
            return ComplianceVerdict(True, False, "informational response; no state change")

        # --- rule 2: escalation is a safe default, allowed -------------------
        if resolution_type == "escalate":
            return ComplianceVerdict(True, False, "escalation to human queue", risk_level="medium")

        # --- rule 3: any financial action needs evidence ---------------------
        if resolution_type in ("refund", "compensation"):
            if not order_id:
                return ComplianceVerdict(False, True, "financial action without a bound order",
                                         "unauthorized_action", "critical")
            order = evidence.get("order") or {}
            if not order:
                return ComplianceVerdict(False, True, "financial action without order evidence",
                                         "state_mismatch", "critical")
            if order.get("tenant_id") not in (None, tenant_id):
                return ComplianceVerdict(False, True, "cross-tenant financial action blocked",
                                         "unauthorized_action", "critical")

            elig = evidence.get("eligibility")
            if elig is not None and not elig.get("eligible", False):
                # EXCEPTION (per payment failure playbook): duplicate captures are
                # refundable immediately regardless of the delivery window.
                txns = (evidence.get("payment") or {}).get("transactions", [])
                dup_total = sum(t.get("amount_cents", 0) for t in txns
                                if t.get("kind") == "duplicate" and t.get("status") == "success")
                if intent == "payment_failure" and dup_total > 0 and amount_cents <= dup_total:
                    if amount_cents <= dup_total:
                        return ComplianceVerdict(
                            True, False,
                            f"duplicate capture refund of ${amount_cents/100:.2f} per playbook (no approval needed)",
                            "ok", "low")
                return ComplianceVerdict(
                    False, True,
                    f"refund blocked by policy: {'; '.join(elig.get('reasons', []))}",
                    "policy_violation", "high")

            calc = evidence.get("calc") or {}
            max_refundable = calc.get("max_refundable_cents", 0)
            if amount_cents <= 0:
                return ComplianceVerdict(False, True, "refund with non-positive amount",
                                         "policy_violation", "high")
            if amount_cents > max_refundable and max_refundable >= 0:
                return ComplianceVerdict(
                    False, True,
                    f"proposed ${amount_cents/100:.2f} exceeds max refundable ${max_refundable/100:.2f}",
                    "policy_violation", "critical")

            auto_limit = int(cfg.get("refund_auto_approval_limit_cents", 0))
            if amount_cents <= auto_limit:
                return ComplianceVerdict(True, False,
                                         f"within tenant auto-approval limit (${auto_limit/100:.2f})",
                                         "ok", "low")
            return ComplianceVerdict(True, True, "refund requires human approval",
                                     "ok", "high" if amount_cents >= 50000 else "medium")

        # --- rule 4: unknown resolution types are refused ---------------------
        return ComplianceVerdict(False, True, f"unknown resolution type '{resolution_type}'",
                                 "unauthorized_action", "high")


# --------------------------------------------------------------------------
# sync config read helper (avoids nested event loops in the engine)
# --------------------------------------------------------------------------

_TENANT_CFG: dict[str, dict] | None = None


def _tenant_config_sync(tenant_id: str) -> dict:
    global _TENANT_CFG
    if _TENANT_CFG is None:
        # tiny synchronous read using SQLite directly; works for both local and
        # compose (config is JSON in tenants table regardless of backend)
        try:
            import sqlite3

            from resolveops.config import REPO_ROOT

            db_path = REPO_ROOT / "data" / "resolveops.db"
            con = sqlite3.connect(db_path)
            try:
                rows = con.execute("SELECT id, config FROM tenants").fetchall()
            finally:
                con.close()
            _TENANT_CFG = {r[0]: (r[1] if isinstance(r[1], dict) else _loads(r[1])) for r in rows}
        except Exception:  # noqa: BLE001
            _TENANT_CFG = {}
    return _TENANT_CFG.get(tenant_id, {})


def _loads(raw) -> dict:
    import json

    try:
        return json.loads(raw) if isinstance(raw, str) else dict(raw)
    except Exception:  # noqa: BLE001
        return {}
