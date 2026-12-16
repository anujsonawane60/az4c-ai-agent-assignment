"""The LangGraph assembly.

    ingest -> plan -> { risk_fraud | po_delivery | pricing | tax } -> adjudicate

The fan-out is a conditional edge: `route` returns the node names the plan
selected, and LangGraph runs those branches and joins them at `adjudicate`.
Agents that the plan did not select simply never run, which is where the cost
saving on a clean invoice comes from.

Findings accumulate through an `operator.add` reducer, so concurrent branches
append rather than overwrite. The nodes close over the run's ToolContext and
model client, keeping non-serialisable handles out of graph state.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import adjudicator, planner
from .agents import CHECKS
from .state import AGENTS, AgentResult, Evidence, Plan, Verdict
from .tools import CURRENT_AGENT, ToolContext, db


class GraphState(TypedDict, total=False):
    case_id: str
    invoice_id: str
    evidence: Evidence
    plan: Plan
    results: Annotated[list[AgentResult], operator.add]
    amount: float | None
    verdict: Verdict


def build_graph(ctx: ToolContext, llm=None, use_llm_planner: bool = True):
    """Compile a graph bound to one run's context."""

    def ingest(state: GraphState) -> dict[str, Any]:
        return {"evidence": planner.probe(ctx, state["invoice_id"])}

    def plan(state: GraphState) -> dict[str, Any]:
        evidence: Evidence = state["evidence"]
        if not evidence.exists:
            return {"plan": Plan(
                rationale="Invoice not found in the ledger; no check could run.",
                source="none")}
        if use_llm_planner and llm is not None and llm.available:
            return {"plan": planner.llm_plan(evidence, llm)}
        return {"plan": planner.baseline_plan(evidence)}

    def make_agent_node(name: str):
        def node(state: GraphState) -> dict[str, Any]:
            CURRENT_AGENT.set(name)
            selected: Plan = state["plan"]
            result = CHECKS[name](ctx, state["evidence"], selected.depth.get(name, "shallow"),
                                  llm)
            return {"results": [result]}
        return node

    def adjudicate(state: GraphState) -> dict[str, Any]:
        evidence: Evidence = state["evidence"]
        if not evidence.exists:
            return {
                "amount": None,
                "verdict": Verdict(
                    decision="escalate", reason_code="UNKNOWN_PO",
                    unresolved=["UNKNOWN_PO"], needs_human=True,
                    rationale=(f"Invoice {state['invoice_id']} is not in our records, so no "
                               f"check could be run."),
                ),
            }
        findings = [f for r in state.get("results", []) for f in r.findings]
        invoice = db.get_invoice(ctx, state["invoice_id"]) or {}
        amount = round(float(invoice.get("total") or 0.0), 2)
        return {"amount": amount, "verdict": adjudicator.adjudicate(findings, amount)}

    def route(state: GraphState) -> list[str]:
        selected: Plan = state["plan"]
        chosen = [f"agent_{a}" for a in selected.selected]
        return chosen or ["adjudicate"]

    graph = StateGraph(GraphState)
    graph.add_node("ingest", ingest)
    graph.add_node("plan", plan)
    graph.add_node("adjudicate", adjudicate)
    for agent in AGENTS:
        graph.add_node(f"agent_{agent}", make_agent_node(agent))

    graph.add_edge(START, "ingest")
    graph.add_edge("ingest", "plan")
    graph.add_conditional_edges(
        "plan", route, [f"agent_{a}" for a in AGENTS] + ["adjudicate"])
    for agent in AGENTS:
        graph.add_edge(f"agent_{agent}", "adjudicate")
    graph.add_edge("adjudicate", END)
    return graph.compile()
