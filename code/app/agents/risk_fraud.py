"""Risk and fraud specialist: DUPLICATE (4.1), VENDOR_BLOCKED (5.2), BANK_CHANGE_RISK (5.1).

Every rule here needs only the invoice header, the vendor master and an index of
other invoices, so this agent always runs: nothing in the data can make its
checks impossible.
"""
from __future__ import annotations

import datetime as dt

from .. import policy
from ..state import DEEP, AgentResult, Depth, Evidence, Finding
from ..tools import ToolContext, db
from . import reasoning


def check(ctx: ToolContext, ev: Evidence, depth: Depth, llm=None) -> AgentResult:
    out = AgentResult(agent="risk_fraud")
    inv = db.get_invoice(ctx, ev.invoice_id)
    if inv is None:
        return out

    vendor = db.get_vendor(ctx, inv["vendor_id"]) or {}
    invoice_date = dt.date.fromisoformat(inv["invoice_date"])
    total = float(inv["total"] or 0.0)

    _duplicate(ctx, out, inv, invoice_date, total)
    _blocked(ctx, out, inv, vendor)
    _bank_change(ctx, out, inv, vendor, invoice_date, total)

    if depth == DEEP and llm is not None and llm.available:
        review = reasoning.review_findings(
            llm, agent="risk_fraud", facts=out.detail,
            findings=[f.as_dict() for f in out.findings])
        if review is not None and (not review.agrees or review.concerns):
            out.notes.append("Review of the fraud checks: " + "; ".join(
                review.concerns or [review.notes]))
    return out


def _duplicate(ctx, out, inv, invoice_date, total) -> None:
    """4.1 same vendor and same total, plus either a matching number or dates within 7 days."""
    candidates = db.find_candidate_duplicates(ctx, inv["vendor_id"], total, inv["invoice_id"])
    ours = db.normalise_invoice_no(inv["vendor_invoice_no"])

    for other in candidates:
        same_number = db.normalise_invoice_no(other["vendor_invoice_no"]) == ours
        gap = abs((dt.date.fromisoformat(other["invoice_date"]) - invoice_date).days)
        within_window = gap <= policy.DUPLICATE_WINDOW_DAYS
        if not (same_number or within_window):
            continue

        payment = db.get_payment(ctx, other["invoice_id"])
        ctx.cite(other["invoice_id"])
        basis = "matching invoice number" if same_number else f"invoice dates {gap} days apart"
        out.findings.append(Finding(
            code="DUPLICATE",
            status="fail",
            detail=(
                f"Invoice {inv['invoice_id']} ({inv['vendor_invoice_no']}, {inv['invoice_date']}) "
                f"matches {other['invoice_id']} ({other['vendor_invoice_no']}, "
                f"{other['invoice_date']}) from the same vendor for the same total "
                f"of Rs {total:,.2f}, on {basis}"
                + (f"; {other['invoice_id']} is already paid" if payment else
                   f"; {other['invoice_id']} is already recorded")
            ),
            citations=[other["invoice_id"], inv["invoice_id"]],
            numbers=[total, float(gap)],
            clause=policy.CLAUSE["DUPLICATE"],
            agent="risk_fraud",
        ))
        out.detail.append({
            "check": "duplicate", "matched_invoice": other["invoice_id"],
            "matched_vendor_invoice_no": other["vendor_invoice_no"],
            "matched_total": round(float(other["total"]), 2),
            "days_apart": gap, "same_normalised_number": same_number,
            "already_paid": bool(payment),
        })
        break  # one confirmed duplicate is enough to escalate


def _blocked(ctx, out, inv, vendor) -> None:
    """5.2 invoices from a blocked vendor are never paid by AP."""
    status = (vendor.get("status") or "").lower()
    if status and status != "active":
        ctx.cite(inv["vendor_id"])
        out.findings.append(Finding(
            code="VENDOR_BLOCKED",
            status="fail",
            detail=(f"Vendor {inv['vendor_id']} ({vendor.get('name', 'unknown')}) "
                    f"has status '{status}'"),
            citations=[inv["vendor_id"]],
            clause=policy.CLAUSE["VENDOR_BLOCKED"],
            agent="risk_fraud",
        ))
        out.detail.append({"check": "vendor_status", "vendor_id": inv["vendor_id"],
                           "status": status})


def _bank_change(ctx, out, inv, vendor, invoice_date, total) -> None:
    """5.1 bank account changed within 30 days before the invoice AND total over the limit.

    Both limbs must hold. A change inside the window on a smaller invoice is not a
    risk, and a large invoice with an older change has already been call-back verified.
    """
    changed_on = vendor.get("bank_account_changed_on")
    if not changed_on:
        return
    age = (invoice_date - dt.date.fromisoformat(changed_on)).days
    in_window = 0 <= age <= policy.BANK_CHANGE_WINDOW_DAYS
    over_limit = total > policy.APPROVAL_LIMIT

    out.detail.append({
        "check": "bank_change", "vendor_id": inv["vendor_id"], "changed_on": changed_on,
        "days_before_invoice": age, "within_30_days": in_window,
        "invoice_total": round(total, 2), "over_5_lakh": over_limit,
    })

    if in_window and over_limit:
        ctx.cite(inv["vendor_id"])
        out.findings.append(Finding(
            code="BANK_CHANGE_RISK",
            status="fail",
            detail=(f"Vendor {inv['vendor_id']} bank account changed on {changed_on}, "
                    f"{age} days before the invoice date {inv['invoice_date']}, and the "
                    f"total Rs {total:,.2f} is above Rs {policy.APPROVAL_LIMIT:,.2f}"),
            citations=[inv["vendor_id"]],
            numbers=[total, float(age)],
            clause=policy.CLAUSE["BANK_CHANGE_RISK"],
            agent="risk_fraud",
        ))
    elif in_window:
        out.notes.append(
            f"Bank account changed {age} days before the invoice, but the total "
            f"Rs {total:,.2f} does not exceed Rs {policy.APPROVAL_LIMIT:,.2f}, so 5.1 does not apply."
        )
