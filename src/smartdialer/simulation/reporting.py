"""Reporting utilities for exporting machine-readable JSON results and Markdown reports."""
from datetime import datetime
import json
import os
from typing import Dict, Any, Optional

from smartdialer.simulation.metrics import SimulationMetrics


class SimulationReportGenerator:
    """Exports structured simulation reports to disk in JSON and Markdown formats."""

    @classmethod
    def save_json(cls, data: Dict[str, Any], filepath: str) -> None:
        """Save dictionary data to formatted JSON file."""
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)

    @classmethod
    def format_scenario_markdown(cls, scenario_key: str, data: Dict[str, Any]) -> str:
        """Format scenario results as a clean Markdown section."""
        cm = data.get("call_metrics", {})
        pm = data.get("pacing_metrics", {})
        pv = data.get("provider_metrics", {})
        si = data.get("safety_invariants", {})
        ub = data.get("utilization_breakdown", {})

        return f"""### {data.get('scenario_name', scenario_key)}
- **Agent Utilization:** `{data.get('agent_utilization', 0.0):.2%}`
- **Connected Seconds:** `{ub.get('total_connected_seconds', 0.0):.1f}s` / **Available Seconds:** `{ub.get('total_available_agent_seconds', 0.0):.1f}s`
- **Call Outcomes:**
  - Attempted: `{cm.get('attempted', 0)}` | Submitted: `{cm.get('submitted', 0)}` | Answered: `{cm.get('answered', 0)}`
  - Connected: `{cm.get('connected', 0)}` | Completed: `{cm.get('completed', 0)}` | Failed: `{cm.get('failed', 0)}`
  - Unresolved: `{cm.get('unresolved', 0)}` | Reconciled: `{cm.get('reconciled', 0)}`
- **Pacing & Safety:**
  - Evaluations: `{pm.get('evaluations', 0)}` | Proposed: `{pm.get('proposed_calls', 0)}` | Authorized: `{pm.get('authorized_calls', 0)}`
  - Reduced Proposals: `{pm.get('reduced_proposals', 0)}` | Rejected Proposals: `{pm.get('rejected_proposals', 0)}`
  - Progressive Fallbacks: `{pm.get('progressive_fallbacks', 0)}`
- **Carrier Telemetry:**
  - Avg Latency: `{pv.get('avg_latency_ms', 0.0):.1f} ms` | P95 Latency: `{pv.get('p95_latency_ms', 0.0):.1f} ms`
  - Carrier Failures: `{pv.get('failures', 0)}` | Timeouts: `{pv.get('timeouts', 0)}`
  - Webhooks Delivered: `{pv.get('webhooks_delivered', 0)}` (Duplicates: `{pv.get('duplicate_webhooks', 0)}`, Reordered: `{pv.get('out_of_order_webhooks', 0)}`)
- **Safety Invariant Verification:**
  - Overdial Violations: `{si.get('overdial_violations', 0)}` (Expected: 0)
  - Agent Double Reservations: `{si.get('double_reservations', 0)}` (Expected: 0)
  - Unassigned Answers: `{si.get('unassigned_answers', 0)}` (Expected: 0)
  - Premature Releases: `{si.get('premature_releases', 0)}` (Expected: 0)
  - Duplicate Active Calls: `{si.get('duplicate_active_calls', 0)}` (Expected: 0)
  - Orphan Answered Calls: `{si.get('orphan_answered_calls', 0)}` (Expected: 0)
- **Status:** **{"PASS (100% INVARIANT COMPLIANCE)" if data.get('is_safe', False) else "FAIL (SAFETY VIOLATION DETECTED)"}**
"""
