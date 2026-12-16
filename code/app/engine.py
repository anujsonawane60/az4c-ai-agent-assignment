"""Runs one case: build the graph, invoke it, persist what it decided.

The graph does ingest, planning, investigation and adjudication. This module
owns what happens either side of it: the run's tool context and model client, the
writes to the mock system, the result document and the trace.

`use_llm=False` runs the deterministic rule layer alone. That path is the
regression baseline: it must keep scoring 100% on the samples and on tests/cases
whatever the model layer does.
"""
from __future__ import annotations

import uuid
from typing import Any

from . import communications, persist
from .graph import build_graph
from .llm import LLM
from .state import Plan, Verdict
from .tools import ToolContext, db


def new_trace_id(case_id: str) -> str:
    return f"{case_id}-{uuid.uuid4().hex[:12]}"


def run_case(case: dict, auto_approve: bool = False, data_dir: str | None = None,
             write: bool = True, use_llm: bool = True) -> dict[str, Any]:
    case_id = case.get("case_id", "UNKNOWN")
    invoice_id = (case.get("input") or {}).get("invoice_id")
    trace_id = new_trace_id(case_id)

    ctx = ToolContext(data_dir)
    llm = LLM() if use_llm else None

    try:
        graph = build_graph(ctx, llm, use_llm_planner=use_llm)
        final = graph.invoke({"case_id": case_id, "invoice_id": invoice_id})

        plan: Plan = final.get("plan") or Plan()
        verdict: Verdict = final["verdict"]
        amount = final.get("amount")
        results = final.get("results", [])
        findings = [f for r in results for f in r.findings]

        written: dict[str, str] = {}
        if write:
            written["erp"] = str(persist.record_erp_status(
                invoice_id, verdict.decision, verdict.reason_code, trace_id))
            # 9.1 the vendor hears about holds only; escalations stay internal.
            if verdict.decision == "hold":
                invoice = db.get_invoice(ctx, invoice_id) or {}
                body = communications.draft_hold_email(
                    invoice, verdict.reason_code, findings, verdict.other_reasons)
                written["outbox"] = str(persist.write_vendor_email(invoice_id, body))

        return _assemble(case_id, trace_id, invoice_id, amount, ctx, llm, plan, results,
                         verdict, written)
    finally:
        ctx.close()


def _assemble(case_id, trace_id, invoice_id, amount, ctx, llm, plan, results, verdict,
              written) -> dict[str, Any]:
    findings = [f for r in results for f in r.findings]
    notes = [n for r in results for n in r.notes]
    detail = [d for r in results for d in r.detail]
    model_calls = [c.as_dict() for c in (llm.calls if llm else [])]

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
        "model_calls": len(model_calls),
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
        # Every model call: model, attempt, latency, tokens, outcome, prompt and reply.
        "model_calls": model_calls,
        "findings": [f.as_dict() for f in findings],
        "notes": notes,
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
