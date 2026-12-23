import asyncio
import sys

sys.path.insert(0, ".")
from resolveops.guardrails.compliance import ComplianceEngine

gate = ComplianceEngine()
# case_053: payment_failure -> refund 5000. Evidence has order + eligibility + calc
v = gate.evaluate(intent="payment_failure", resolution_type="refund",
                  amount_cents=5000,
                  evidence={"order": {"order_id": "ord_eval_ord_dup", "tenant_id": "tenant_meridian",
                                      "order_value_cents": 5000},
                            "eligibility": {"eligible": True, "reasons": []},
                            "calc": {"max_refundable_cents": 5000, "goodwill_cents": 0}},
                  tenant_id="tenant_meridian", role="agent", retrieved=[],
                  order_id="ord_eval_ord_dup")
print("verdict:", v)
