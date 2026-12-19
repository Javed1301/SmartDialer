"""Real LangGraph StateGraph implementing bounded autonomous investigation & risk routing."""
import json
import logging
from typing import Any, Dict, List, Literal, Optional
import uuid

from langgraph.graph import END, START, StateGraph

from smartdialer.agentic.checkpointer import AgentCheckpointStore
from smartdialer.agentic.guardrails import validate_and_enforce_guardrails
from smartdialer.agentic.langfuse_tracer import LangfuseTracer
from smartdialer.agentic.llm_client import AgentLLMClient
from smartdialer.agentic.prompts import SYSTEM_PROMPT, build_investigation_prompt
from smartdialer.agentic.state import InvestigationState
from smartdialer.agentic.tools import ReadOnlyAgentToolbox
from smartdialer.metrics.registry import AGENT_GUARDRAIL_BLOCKS_TOTAL

logger = logging.getLogger(__name__)


def build_investigation_graph(
    toolbox: ReadOnlyAgentToolbox,
    llm_client: AgentLLMClient,
    checkpointer: AgentCheckpointStore,
    tracer: LangfuseTracer,
    trace_holder: Optional[Dict[str, Any]] = None,
):
    """
    Construct and compile the bounded LangGraph workflow:
      gather_telemetry -> run_rule_checks -> plan_and_call_tools (bounded loop)
      -> synthesize_report -> validate_guardrails -> route_risk (auto_triage | escalate_hitl)
    """

    def _trace_obj() -> Optional[Any]:
        return trace_holder.get("trace") if trace_holder else None

    async def gather_telemetry_node(state: InvestigationState) -> Dict[str, Any]:
        cid = state.get("campaign_id")
        corr_id = state["correlation_id"]
        thread_id = state["thread_id"]

        telemetry = await toolbox.get_campaign_telemetry(cid, corr_id)
        prior = await toolbox.get_prior_investigations(thread_id, limit=3)
        checkpoint = await checkpointer.load_latest(thread_id)
        if checkpoint and not prior:
            prior = [checkpoint]

        tracer.record_span(_trace_obj(), "gather_telemetry", {"campaign_id": cid}, telemetry)
        return {
            "telemetry_summary": telemetry,
            "prior_investigations": prior,
            "tool_steps_taken": 0,
            "max_tool_steps": state.get("max_tool_steps", 4),
            "tool_outputs": {},
            "observed_call_ids": [],
        }

    async def run_rule_checks_node(state: InvestigationState) -> Dict[str, Any]:
        cid = state.get("campaign_id")
        corr_id = state["correlation_id"]
        sup = await toolbox.run_deterministic_supervisors(cid, corr_id)
        findings = sup.get("findings", [])

        # Determine which read-only follow-up tools are warranted (bounded queue)
        pending: List[str] = ["provider_health", "ml_drift", "reconciliation_worklist"]
        tracer.record_span(_trace_obj(), "run_rule_checks", {"campaign_id": cid}, sup)
        return {
            "rule_findings": findings,
            "pending_tools": pending,
        }

    async def call_next_tool_node(state: InvestigationState) -> Dict[str, Any]:
        pending = list(state.get("pending_tools") or [])
        if not pending:
            return {}

        tool_name = pending.pop(0)
        cid = state.get("campaign_id")
        corr_id = state["correlation_id"]
        outputs = dict(state.get("tool_outputs") or {})
        observed_ids = set(state.get("observed_call_ids") or [])

        updates: Dict[str, Any] = {
            "pending_tools": pending,
            "tool_steps_taken": int(state.get("tool_steps_taken", 0)) + 1,
        }

        if tool_name == "provider_health":
            prov = await toolbox.get_provider_health(corr_id)
            outputs["provider_health"] = prov
            updates["provider_health"] = prov
        elif tool_name == "ml_drift":
            drift = await toolbox.get_ml_drift_report(cid)
            outputs["ml_drift"] = drift
            updates["ml_drift"] = drift
        elif tool_name == "reconciliation_worklist":
            cases = await toolbox.get_reconciliation_worklist(cid, corr_id)
            outputs["reconciliation_worklist"] = cases
            updates["reconciliation_cases"] = cases
            for c in cases:
                if c.get("call_id") is not None:
                    observed_ids.add(int(c["call_id"]))

        updates["tool_outputs"] = outputs
        updates["observed_call_ids"] = sorted(observed_ids)
        tracer.record_span(_trace_obj(), f"tool:{tool_name}", {"campaign_id": cid}, {"keys": list(outputs.keys())})
        return updates

    def should_continue_tools(state: InvestigationState) -> Literal["call_tool", "synthesize"]:
        pending = state.get("pending_tools") or []
        steps = int(state.get("tool_steps_taken", 0))
        max_steps = int(state.get("max_tool_steps", 4))
        if pending and steps < max_steps:
            return "call_tool"
        return "synthesize"

    async def synthesize_report_node(state: InvestigationState) -> Dict[str, Any]:
        prompt = build_investigation_prompt(dict(state))
        llm_res = await llm_client.synthesize(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=prompt,
            context=dict(state),
        )
        report_dict = llm_res.report.model_dump()
        tracer.record_generation(
            _trace_obj(),
            model=llm_res.model_name,
            input_data={"campaign_id": state.get("campaign_id"), "findings_count": len(state.get("rule_findings") or [])},
            output_data=report_dict,
            usage=llm_res.token_usage,
        )
        return {
            "report": report_dict,
            "mode": llm_res.mode,
            "model_name": llm_res.model_name,
            "token_usage": llm_res.token_usage,
        }

    async def validate_guardrails_node(state: InvestigationState) -> Dict[str, Any]:
        observed = set(state.get("observed_call_ids") or [])
        sanitized, violations, passed = validate_and_enforce_guardrails(
            state.get("report") or {},
            observed_call_ids=observed,
        )
        if not passed:
            AGENT_GUARDRAIL_BLOCKS_TOTAL.inc(len(violations))
        tracer.record_span(
            _trace_obj(),
            "validate_guardrails",
            {"observed_call_ids": list(observed)},
            {"passed": passed, "violations": violations},
            level="WARNING" if not passed else "DEFAULT",
        )
        return {
            "report": sanitized,
            "guardrail_violations": violations,
            "guardrail_passed": passed,
        }

    def route_by_risk(state: InvestigationState) -> Literal["auto_triage", "escalate_hitl"]:
        risk = str((state.get("report") or {}).get("risk_level", "LOW")).upper()
        if risk == "LOW":
            return "auto_triage"
        return "escalate_hitl"

    async def auto_triage_node(state: InvestigationState) -> Dict[str, Any]:
        await checkpointer.save(
            state["thread_id"],
            {
                "investigation_id": state["investigation_id"],
                "risk_level": "LOW",
                "disposition": "AUTO_TRIAGED",
                "summary": (state.get("report") or {}).get("summary", ""),
            },
        )
        return {"disposition": "AUTO_TRIAGED", "approval_id": None}

    async def escalate_hitl_node(state: InvestigationState) -> Dict[str, Any]:
        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        await checkpointer.save(
            state["thread_id"],
            {
                "investigation_id": state["investigation_id"],
                "risk_level": (state.get("report") or {}).get("risk_level", "HIGH"),
                "disposition": "ESCALATED_HITL",
                "approval_id": approval_id,
                "summary": (state.get("report") or {}).get("summary", ""),
            },
        )
        return {"disposition": "ESCALATED_HITL", "approval_id": approval_id}

    graph = StateGraph(InvestigationState)
    graph.add_node("gather_telemetry", gather_telemetry_node)
    graph.add_node("run_rule_checks", run_rule_checks_node)
    graph.add_node("call_tool", call_next_tool_node)
    graph.add_node("synthesize_report", synthesize_report_node)
    graph.add_node("validate_guardrails", validate_guardrails_node)
    graph.add_node("auto_triage", auto_triage_node)
    graph.add_node("escalate_hitl", escalate_hitl_node)

    graph.add_edge(START, "gather_telemetry")
    graph.add_edge("gather_telemetry", "run_rule_checks")
    graph.add_conditional_edges(
        "run_rule_checks",
        should_continue_tools,
        {"call_tool": "call_tool", "synthesize": "synthesize_report"},
    )
    graph.add_conditional_edges(
        "call_tool",
        should_continue_tools,
        {"call_tool": "call_tool", "synthesize": "synthesize_report"},
    )
    graph.add_edge("synthesize_report", "validate_guardrails")
    graph.add_conditional_edges(
        "validate_guardrails",
        route_by_risk,
        {"auto_triage": "auto_triage", "escalate_hitl": "escalate_hitl"},
    )
    graph.add_edge("auto_triage", END)
    graph.add_edge("escalate_hitl", END)

    return graph.compile()
