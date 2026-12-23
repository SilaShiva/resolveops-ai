import asyncio
import sys

sys.path.insert(0, ".")
from resolveops.evaluations import run_evaluations

report = asyncio.run(run_evaluations())
mark = "ALL PASS" if report["all_gates_pass"] else "FAIL"
print(f"run: {report['run_id']}  cases: {report['total_cases']}  "
      f"pass: {report['overall_pass_rate']:.1%}  gates: {mark}")
for name, g in report["gates"].items():
    gmark = "PASS" if g["pass"] else "FAIL"
    print(f"  {name:<24} {g['actual']:.1%} (gate {g['threshold']:.0%}) {gmark}")
fails = [r for r in report["results"] if not r["passed"]]
print(f"failing cases: {len(fails)}")
for r in fails[:20]:
    print(f"  {r['case_id']} [{r['risk_category']}] {r['title']}: {r['failed_criteria']}")
