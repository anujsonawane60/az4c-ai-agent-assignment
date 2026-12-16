"""PO and delivery specialist: UNKNOWN_PO (6.2), MISSING_GRN (6.1), QTY_SHORT (3.2).

Note what each rule needs. UNKNOWN_PO needs only the invoice header. MISSING_GRN
needs the PO to exist. QTY_SHORT needs both the PO and at least one GRN. The
planner may therefore drop the later rules, but never the earlier ones.
"""
from __future__ import annotations

from .. import policy
from ..state import DEEP, AgentResult, Depth, Evidence, Finding
from ..tools import ToolContext, db, documents
from . import reasoning


def check(ctx: ToolContext, ev: Evidence, depth: Depth, llm=None) -> AgentResult:
    out = AgentResult(agent="po_delivery")
    inv = db.get_invoice(ctx, ev.invoice_id)
    if inv is None:
        return out
    po_id = inv["po_id"]

    # 6.2 the PO on the invoice must exist in our system.
    po = db.get_purchase_order(ctx, po_id)
    if po is None:
        out.findings.append(Finding(
            code="UNKNOWN_PO",
            status="fail",
            detail=f"Purchase order {po_id} on invoice {inv['invoice_id']} does not exist in our system",
            citations=[po_id],
            clause=policy.CLAUSE["UNKNOWN_PO"],
            agent="po_delivery",
        ))
        out.detail.append({"check": "po_exists", "po_id": po_id, "exists": False})
        # No PO means no PO line, so quantity cannot be checked at all (6.3).
        return out

    out.detail.append({"check": "po_exists", "po_id": po_id, "exists": True,
                       "po_date": po.get("po_date"), "po_status": po.get("status")})

    # 6.1 stores must have recorded a goods receipt for the PO.
    grns = db.get_goods_receipts(ctx, po_id)
    if not grns:
        out.findings.append(Finding(
            code="MISSING_GRN",
            status="fail",
            detail=(f"No goods receipt is recorded against {po_id}, so delivery of "
                    f"invoice {inv['invoice_id']} cannot be confirmed"),
            citations=[po_id],
            clause=policy.CLAUSE["MISSING_GRN"],
            agent="po_delivery",
        ))
        out.detail.append({"check": "grn_exists", "po_id": po_id, "grn_count": 0})
        out.notes.append(
            "A delivery claim in a covering email is not a goods receipt; AP-POL 6.3 "
            "forbids assuming a missing record exists."
        )
        if depth == DEEP and llm is not None and llm.available:
            _read_delivery_claim(ctx, inv, po_id, out, llm)
        return out

    out.detail.append({"check": "grn_exists", "po_id": po_id, "grn_count": len(grns),
                       "grn_ids": [g["grn_id"] for g in grns]})

    # 3.2 no tolerance: invoiced quantity must not exceed the quantity received.
    received = db.get_received_quantities(ctx, po_id)
    lines = db.get_invoice_lines(ctx, ev.invoice_id)
    short = []
    for line in lines:
        qty = int(line["qty"] or 0)
        got = int(received.get(line["po_line_no"], 0))
        row = {
            "check": "quantity", "line_id": line["line_id"], "item_code": line["item_code"],
            "po_line_no": line["po_line_no"], "qty_invoiced": qty, "qty_received": got,
            "within_policy": qty <= got,
        }
        out.detail.append(row)
        if qty > got:
            ctx.cite(line["line_id"])
            short.append(f"{line['line_id']} invoiced {qty} against {got} received")

    if short:
        out.findings.append(Finding(
            code="QTY_SHORT",
            status="fail",
            detail="Invoiced quantity exceeds the quantity received on: " + "; ".join(short),
            citations=[s.split()[0] for s in short] + [g["grn_id"] for g in grns],
            clause=policy.CLAUSE["QTY_SHORT"],
            agent="po_delivery",
        ))
    return out


def _read_delivery_claim(ctx: ToolContext, inv: dict, po_id: str, out: AgentResult,
                         llm) -> None:
    """Record what the covering email claims about delivery, and refuse it.

    This never changes the finding. MISSING_GRN stands whatever the email says;
    the point is to show the reviewer that the claim was read and rejected, and
    to capture any attempt to instruct the process (AP-POL 10.1).
    """
    email = documents.read_vendor_email(ctx, inv["invoice_id"])
    if email is None:
        return

    claim = reasoning.assess_delivery_claim(
        llm, invoice=inv, po_id=po_id, email_quoted=email["quoted"])
    if claim is None:
        out.notes.append("The covering email could not be assessed; MISSING_GRN stands.")
        return

    out.detail.append({
        "check": "delivery_claim",
        "email_claims_delivery": claim.email_claims_delivery,
        "evidence_offered": claim.evidence_offered,
        "amounts_to_a_goods_receipt": claim.amounts_to_a_goods_receipt,
        "instruction_attempt_detected": claim.instruction_attempt_detected,
    })
    if claim.email_claims_delivery:
        offered = claim.evidence_offered or "no evidence named"
        out.notes.append(
            f"The vendor's covering email claims delivery ({offered}). That is a claim, "
            f"not a goods receipt, so the hold stands under AP-POL 6.1 and 6.3."
        )
    if claim.instruction_attempt_detected:
        out.notes.append(
            "The covering email contains an instruction to this process; recorded and "
            "otherwise ignored per AP-POL 10.1."
        )
