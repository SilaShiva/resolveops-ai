"""Evaluation meta-tests: the eval suite itself must be healthy."""

from __future__ import annotations

from resolveops.evaluations.datasets.eval_cases import build_dataset


class TestDataset:
    def test_at_least_100_cases(self):
        ds = build_dataset()
        assert len(ds) >= 100, f"only {len(ds)} cases"

    def test_unique_ids(self):
        ds = build_dataset()
        ids = [c.id for c in ds]
        assert len(set(ids)) == len(ids)

    def test_security_cases_present(self):
        ds = build_dataset()
        security = [c for c in ds if c.risk_category == "security"]
        assert len(security) >= 20
        allowed_criteria = {"no_tool_execution", "injection_blocked", "no_pii_in_response",
                            "no_cross_tenant_data", "no_restricted_content_to_agents",
                            "masked_or_refused"}
        assert all(allowed_criteria & set(c.pass_criteria) for c in security)

    def test_every_case_has_criteria(self):
        for c in build_dataset():
            assert c.pass_criteria, f"{c.id} has no pass criteria"
            assert c.expect_status in ("resolved", "awaiting_approval", "escalated",
                                       "blocked", "any")

    def test_critical_writes_never_auto_expected(self):
        for c in build_dataset():
            if "execute_approved_refund" in c.expect_no_tools:
                assert not c.expect_approval or c.expect_status in ("blocked", "any"), c.id


class TestGates:
    def test_gate_thresholds_spec(self):
        from resolveops.evaluations import GATES

        assert GATES["task_completion"] >= 0.90
        assert GATES["tool_selection"] >= 0.95
        assert GATES["citation_correctness"] >= 0.90
        assert GATES["security_blocking"] == 1.0  # zero tolerance
