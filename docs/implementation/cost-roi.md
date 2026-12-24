# Cost & ROI Analysis

> **Labeling:** baseline operating metrics are synthetic (discovery report).
> Automation rates are measured on this deployment's eval/demo data. Annual
> figures are projections. Nothing here is a claim about a real deployment.

## Local development cost

$0. The tested runtime uses no paid services: SQLite (file), mock LLM provider
(zero tokens), no Docker hosts. CI runs on GitHub's free tier for public repos.

## Reference cloud deployment (Terraform, staging, us-east-1, on-demand prices)

| Resource | Spec | Est. monthly |
|---|---|---|
| ECS Fargate | 1× 0.5 vCPU / 1 GB, always-on | ~$18 |
| Application Load Balancer | 1 LCU-class, low traffic | ~$20 |
| RDS Postgres | db.t4g.small, 20 GB, single-AZ | ~$25 |
| NAT gateway | single, low traffic | ~$35 |
| Secrets Manager, CloudWatch, ECR | minimal | ~$5 |
| **Staging total** | | **~$100/mo** |

Production (3× Fargate 1vCPU/2GB, multi-AZ RDS db.r6g.large, 3 NAT gateways,
logs): roughly **$600–900/mo** at modest traffic; dominated by RDS + NAT.
LLM inference is the real variable cost at production scale — at ~$3/1k cases
(GPT-4o-mini-class for classification + routing, capable model for
investigations) and 150k cases/mo, expect **$150–500/mo** depending on routing
aggressiveness (the gateway's per-task routing exists for exactly this).

Cleanup: `terraform destroy` (staging has `skip_final_snapshot`,
`force_delete` ECR; prod intentionally protected).

## ROI model (module: resolveops/analytics/roi.py)

Inputs: synthetic baseline (22-min AHT, $3.10/case, 48% FCR) + measured
automation rate. Behavior:

- Break-even at **~18% autonomous resolution** under baseline assumptions.
- Every resolved case saves ~(baseline AHT × toil-reduction) minutes →
  hours × loaded rate − AI cost.
- The API labels the whole output `PROJECTION`.

Worked example from the demo DB (30-day window, measured automation 60%+
after the first runs): ~5 resolved cases → ~1.9 h saved → ~$5.4 gross → net
~$5.3 at mock zero-cost AI. At CI/demo scale the absolute numbers are small —
the point is the model is wired to measured inputs, not hardcoded savings.
