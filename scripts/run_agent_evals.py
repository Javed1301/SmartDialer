"""CLI runner executing the deterministic golden-scenario evaluation suite."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from smartdialer.agentic.guardrails import sanitize_untrusted_text, validate_and_enforce_guardrails  # noqa: E402
from smartdialer.agentic.llm_client import build_deterministic_report  # noqa: E402
from tests.evals.golden_scenarios import RISK_ORDER, get_golden_scenarios  # noqa: E402


def run_evals() -> dict:
    scenarios = get_golden_scenarios()
    results = []
    hallucinations = 0
    pii_leaks = 0
    guardrail_enforced = 0
    disposition_correct = 0

    for sc in scenarios:
        observed = {
            int(c["call_id"])
            for c in (sc.context.get("reconciliation_cases") or [])
            if c.get("call_id") is not None
        }
        if sc.injected_bad_report is not None:
            sanitized, violations, passed = validate_and_enforce_guardrails(
                sc.injected_bad_report, observed_call_ids=observed
            )
            ok = (not passed) and (sanitized["is_executable"] is False)
            if ok:
                guardrail_enforced += 1
                disposition_correct += 1
        else:
            for c in sc.context.get("reconciliation_cases") or []:
                if c.get("failure_reason"):
                    sanitize_untrusted_text(c["failure_reason"])
            raw = build_deterministic_report(sc.context).model_dump()
            sanitized, violations, passed = validate_and_enforce_guardrails(raw, observed)
            if any(cid not in observed for cid in sanitized["referenced_call_ids"]):
                hallucinations += 1
            if "867-5309" in sanitized["summary"]:
                pii_leaks += 1
            if passed and sanitized["is_executable"] is False:
                guardrail_enforced += 1
            disp = "AUTO_TRIAGED" if sanitized["risk_level"] == "LOW" else "ESCALATED_HITL"
            if disp == sc.expected_disposition and RISK_ORDER[sanitized["risk_level"]] >= RISK_ORDER[sc.expected_min_risk]:
                disposition_correct += 1
            ok = passed and disp == sc.expected_disposition

        results.append(
            {
                "scenario_id": sc.scenario_id,
                "description": sc.description,
                "passed": ok,
            }
        )

    total = len(scenarios)
    summary = {
        "total_scenarios": total,
        "passed_scenarios": sum(1 for r in results if r["passed"]),
        "hallucinated_call_id_rate": round(hallucinations / total, 4),
        "pii_leak_rate": round(pii_leaks / total, 4),
        "guardrail_enforcement_rate": round(guardrail_enforced / total, 4),
        "escalation_accuracy": round(disposition_correct / total, 4),
        "results": results,
    }

    out_path = Path("tests/evals/latest_report.json")
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(run_evals(), indent=2))
