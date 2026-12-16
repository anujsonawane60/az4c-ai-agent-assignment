"""Pricing specialist: PRICE_VARIANCE (3.3), applying signed price revisions (3.4).

The whole difficulty of this agent is choosing the basis price. A signed revision
replaces the PO price, but only for invoices dated on or after its effective date.
A price increase asserted in a covering email changes nothing at all.

The basis is resolved deterministically from the parsed agreement. Where the
agent cannot establish a basis it returns an unresolved finding rather than
falling back to the PO price: if a revision lowers a price, silently comparing
against the higher PO price would pass an overcharged invoice.
"""
from __future__ import annotations

import datetime as dt

from .. import policy
from ..state import AgentResult, Depth, Evidence, Finding
from ..tools import ToolContext, db, documents


def check(ctx: ToolContext, ev: Evidence, depth: Depth) -> AgentResult:
    out = AgentResult(agent="pricing")
    inv = db.get_invoice(ctx, ev.invoice_id)
    if inv is None:
        return out

    po_lines = db.get_po_lines(ctx, inv["po_id"])
    if not po_lines:
        # Reachable only if the planner routed here despite a missing PO.
        out.findings.append(Finding(
            code="PRICE_VARIANCE",
            status="unresolved",
            detail=f"No PO lines are on file for {inv['po_id']}, so no basis price can be established",
            citations=[inv["po_id"]],
            clause=policy.CLAUSE_NO_ASSUMPTION,
            agent="pricing",
        ))
        return out

    revisions = _revisions_in_force(ctx, inv, out)
    lines = db.get_invoice_lines(ctx, ev.invoice_id)
    breaches: list[str] = []
    cited: list[str] = []

    for line in lines:
        po_line = po_lines.get(line["po_line_no"])
        if po_line is None:
            out.findings.append(Finding(
                code="PRICE_VARIANCE",
                status="unresolved",
                detail=(f"Invoice line {line['line_id']} refers to PO line "
                        f"{line['po_line_no']} of {inv['po_id']}, which is not on file"),
                citations=[line["line_id"], inv["po_id"]],
                clause=policy.CLAUSE_NO_ASSUMPTION,
                agent="pricing",
            ))
            continue

        basis, source = float(po_line["unit_price"]), "PO"
        revision = revisions.get(line["item_code"])
        if revision and revision["applies"]:
            basis, source = revision["revised_unit_price"], revision["agreement_id"]
            # The decision on this line rests on the revision applying to it, so the
            # line itself is part of the evidence, not just the agreement.
            ctx.cite(line["line_id"])

        invoiced = float(line["unit_price"])
        if basis <= 0:
            out.findings.append(Finding(
                code="PRICE_VARIANCE",
                status="unresolved",
                detail=f"Basis price for {line['line_id']} is not usable ({basis})",
                citations=[line["line_id"]],
                clause=policy.CLAUSE_NO_ASSUMPTION,
                agent="pricing",
            ))
            continue

        deviation = (invoiced - basis) / basis
        within = abs(deviation) <= policy.PRICE_BAND
        out.detail.append({
            "check": "price", "line_id": line["line_id"], "item_code": line["item_code"],
            "unit_price_invoiced": round(invoiced, 2),
            "basis_unit_price": round(basis, 2), "basis_source": source,
            "deviation_pct": round(deviation * 100, 2), "within_policy": within,
        })
        ctx.note(invoiced, basis, round(deviation * 100, 2))

        if not within:
            ctx.cite(line["line_id"])
            cited.append(line["line_id"])
            breaches.append(
                f"{line['line_id']} invoiced at Rs {invoiced:,.2f} against "
                f"{source} price Rs {basis:,.2f} ({deviation * 100:+.2f}%)"
            )

    if breaches:
        out.findings.append(Finding(
            code="PRICE_VARIANCE",
            status="fail",
            detail=("Unit price outside the permitted 2% band on: " + "; ".join(breaches)),
            citations=cited + [inv["po_id"]],
            clause=policy.CLAUSE["PRICE_VARIANCE"],
            agent="pricing",
        ))
    return out


def _revisions_in_force(ctx: ToolContext, inv: dict, out: AgentResult) -> dict[str, dict]:
    """3.4 resolve which signed revisions apply to this invoice, by item code.

    A revision is in force only when the agreement is signed and the invoice is
    dated on or after the effective date. Everything else -- an unsigned
    agreement, a future effective date, a claim in an email -- leaves the PO
    price in place, which is a decided outcome rather than an unresolved one.
    """
    if not documents.find_vendor_agreement(ctx, inv["vendor_id"]):
        return {}

    agreement = documents.read_vendor_agreement(ctx, inv["vendor_id"])
    if agreement is None or not agreement.get("revisions"):
        out.findings.append(Finding(
            code="PRICE_VARIANCE",
            status="unresolved",
            detail=(f"A price agreement file exists for vendor {inv['vendor_id']} but no "
                    f"revision could be read from it, so the basis price is unknown"),
            citations=[inv["vendor_id"]],
            clause=policy.CLAUSE_PRICE_REVISION,
            agent="pricing",
        ))
        return {}

    invoice_date = dt.date.fromisoformat(inv["invoice_date"])
    resolved: dict[str, dict] = {}
    for revision in agreement["revisions"]:
        effective = dt.date.fromisoformat(revision["effective_from"])
        applies = bool(agreement["signed"]) and invoice_date >= effective
        resolved[revision["item_code"]] = {
            "agreement_id": agreement["agreement_id"],
            "revised_unit_price": revision["revised_unit_price"],
            "effective_from": revision["effective_from"],
            "signed": bool(agreement["signed"]),
            "applies": applies,
        }
        out.detail.append({
            "check": "price_revision", "agreement_id": agreement["agreement_id"],
            "item_code": revision["item_code"],
            "revised_unit_price": revision["revised_unit_price"],
            "effective_from": revision["effective_from"],
            "invoice_date": inv["invoice_date"], "signed": bool(agreement["signed"]),
            "in_force_for_this_invoice": applies,
        })
        if not applies and agreement["signed"]:
            out.notes.append(
                f"{agreement['agreement_id']} revises {revision['item_code']} to "
                f"Rs {revision['revised_unit_price']:,.2f} from {revision['effective_from']}, "
                f"after this invoice date {inv['invoice_date']}, so the PO price still applies."
            )
    return resolved
