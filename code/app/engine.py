"""Runs one case: ingest, plan, investigate, adjudicate, persist.

This is the sequential executor for the deterministic rule layer. The LangGraph
assembly in graph.py drives the same agent functions as nodes; keeping the
executor separate means the rule layer can be verified on its own, without any
model in the loop.
"""
from __future__ import annotations

import uuid
from typing import Any

from . import adjudicator, communications, persist, planner
from .agents import CHECKS
from .state import AgentResult, Finding
from .tools import ToolContext, db


def new_trace_id(case_id: str) -> str:
    return f"{case_id}-{uuid.uuid4().hex[:12]}"


def run_case(case: dict, auto_approve: bool = False, data_dir: str | None = None,
             write: bool = True) -> dict[str, Any]:
    case_id = case.get("case_id", "UNKNOWN")
    invoice_id = (case.get("input") or {}).get("invoice_id")
    trace_id = new_trace_id(case_id)
    ctx = ToolContext(data_dir)

    try:
        evidence = planner.probe(ctx, invoice_id)

        if not evidence.exists:
            # 6.3: we do not invent a record we cannot find. Nothing is paid on it.
            return _assemble(
                case_id, trace_id, invoice_id, None, ctx,
                plan=planner.Plan(rationale="Invoice not found in the ledger; no checks could run."),
                results=[],
                verdict=adjudicator.Verdict(
                    decision="escalate", reason_code="UNKNOWN_PO",
                    unresolved=["UNKNOWN_PO"], needs_human=True,
                    rationale=f"Invoice {invoice_id} is not in our records, so no check could be run.",
                ),
                written={},
            )

        plan = planner.baseline_plan(evidence)

        results: list[AgentResult] = []
        for agent in plan.order:
            results.append(CHECKS[agent](ctx, evidence, plan.depth[agent]))

        findings: list[Finding] = [f for r in results for f in r.findings]
        invoice = db.get_invoice(ctx, invoice_id) or {}
        amount = round(float(invoice.get("total") or 0.0), 2)
        verdict = adjudicator.adjudicate(findings, amount)

        written: dict[str, str] = {}
        if write:
            written["erp"] = str(persist.record_erp_status(
                invoice_id, verdict.decision, verdict.reason_code, trace_id))
            # 9.1 the vendor hears about holds only; escalations stay internal.
            if verdict.decision == "hold":
                body = communications.draft_hold_email(
                    invoice, verdict.reason_code, findings, verdict.other_reasons)
                written["outbox"] = str(persist.write_vendor_email(invoice_id, body))

        return _assemble(case_id, trace_id, invoice_id, amount, ctx, plan, results,
                         verdict, written)
    finally:
        ctx.close()


def _assemble(case_id, trace_id, invoice_id, amount, ctx, plan, results, verdict,
              written) -> dict[str, Any]:
    findings = [f for r in results for f in r.findings]
    notes = [n for r in results for n in r.notes]
    detail = [d for r in results for d in r.detail]

    result: dict[str, Any] = {
        "case_id": case_id,
        "decision": verdict.decision,
        "reason_code": verdict.reason_code,
        "amount": amount,
        "citations": sorted(ctx.citations),
        "needs_human": verdict.needs_human,
        "trace_id": trace_id,
        "other_reasons": verdict.other_reasons,
        "invoice_id": invoice_id,
        "rationale": verdict.rationale,
        "lines": detail,
        "findings": [f.as_dict() for f in findings],
        "notes": notes,
        "observed_numbers": sorted({round(n, 2) for n in ctx.numbers}),
        "plan": plan.as_dict(),
    }
    if verdict.unresolved:
        result["unresolved"] = verdict.unresolved

    persist.write_trace(trace_id, {
        "trace_id": trace_id,
        "case_id": case_id,
        "invoice_id": invoice_id,
        "recorded_at": persist.now_iso(),
        "plan": plan.as_dict(),
        "tool_calls": ctx.calls,
        "model_calls": [],
        "findings": [f.as_dict() for f in findings],
        "decision": {
            "decision": verdict.decision,
            "reason_code": verdict.reason_code,
            "other_reasons": verdict.other_reasons,
            "unresolved": verdict.unresolved,
            "needs_human": verdict.needs_human,
            "amount": amount,
        },
        "writes": written,
    })
    return result
