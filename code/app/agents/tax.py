"""Tax verification specialist: GST_MISMATCH (3.5).

Two separate tests sit under one reason code. The line test compares each line's
GST rate with the item master. The header test compares the invoice's GST total
with the sum of its line GST amounts, allowing one rupee for rounding.

This agent needs only the invoice lines and the item master, so it still runs
when the PO or the GRN is missing.
"""
from __future__ import annotations

from .. import policy
from ..state import DEEP, AgentResult, Depth, Evidence, Finding
from ..tools import ToolContext, db
from . import reasoning


def check(ctx: ToolContext, ev: Evidence, depth: Depth, llm=None) -> AgentResult:
    out = AgentResult(agent="tax")
    inv = db.get_invoice(ctx, ev.invoice_id)
    if inv is None:
        return out

    lines = db.get_invoice_lines(ctx, ev.invoice_id)
    problems: list[str] = []
    cited: list[str] = []
    line_gst_total = 0.0

    for line in lines:
        line_gst_total += float(line["gst_amount"] or 0.0)
        item = db.get_item(ctx, line["item_code"])
        if item is None:
            out.findings.append(Finding(
                code="GST_MISMATCH",
                status="unresolved",
                detail=(f"Item {line['item_code']} on line {line['line_id']} is not in the "
                        f"item master, so its GST rate cannot be verified"),
                citations=[line["line_id"]],
                clause=policy.CLAUSE_NO_ASSUMPTION,
                agent="tax",
            ))
            continue

        invoiced_rate = int(line["gst_rate"] or 0)
        master_rate = int(item["gst_rate"] or 0)
        matches = invoiced_rate == master_rate
        out.detail.append({
            "check": "gst_rate", "line_id": line["line_id"], "item_code": line["item_code"],
            "gst_rate_invoiced": invoiced_rate, "gst_rate_item_master": master_rate,
            "within_policy": matches,
        })
        if not matches:
            ctx.cite(line["line_id"])
            cited.append(line["line_id"])
            problems.append(
                f"{line['line_id']} charges GST at {invoiced_rate}% against "
                f"{master_rate}% for {line['item_code']} in the item master"
            )

    header_gst = float(inv["gst_amount"] or 0.0)
    difference = abs(header_gst - line_gst_total)
    header_ok = difference <= policy.GST_SUM_TOLERANCE
    out.detail.append({
        "check": "gst_total", "gst_total_invoiced": round(header_gst, 2),
        "gst_total_of_lines": round(line_gst_total, 2),
        "difference": round(difference, 2), "within_policy": header_ok,
    })
    ctx.note(header_gst, line_gst_total, round(difference, 2))
    if not header_ok:
        problems.append(
            f"invoice GST total Rs {header_gst:,.2f} does not equal the sum of line GST "
            f"Rs {line_gst_total:,.2f} (difference Rs {difference:,.2f})"
        )

    if problems:
        out.findings.append(Finding(
            code="GST_MISMATCH",
            status="fail",
            detail="GST does not agree with our records: " + "; ".join(problems),
            citations=cited or [ev.invoice_id],
            clause=policy.CLAUSE["GST_MISMATCH"],
            agent="tax",
        ))

    if depth == DEEP and llm is not None and llm.available:
        review = reasoning.review_findings(
            llm, agent="tax", facts=out.detail,
            findings=[f.as_dict() for f in out.findings])
        if review is not None and (not review.agrees or review.concerns):
            out.notes.append("Review of the GST checks: " + "; ".join(
                review.concerns or [review.notes]))
    return out
