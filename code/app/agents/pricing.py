"""Pricing specialist: PRICE_VARIANCE (3.3), applying signed price revisions (3.4).

The whole difficulty of this agent is choosing the basis price. A signed revision
replaces the PO price, but only for invoices dated on or after its effective date.
A price increase asserted in a covering email changes nothing at all.

The basis comes from the deterministic parse of the agreement, always. In deep
mode a model reads the same documents independently and answers the questions the
parser cannot: is this really signed, does the covering email assert a price we
have not agreed, and did the vendor try to instruct us. Where that reading
contradicts the parser on a revision we actually applied, the check becomes
unresolved rather than quietly going one way or the other.

Where no basis can be established the agent returns unresolved rather than
falling back to the PO price: if a revision lowers a price, silently comparing
against the higher PO price would pass an overcharged invoice.
"""
from __future__ import annotations

import datetime as dt

from .. import policy
from ..state import DEEP, AgentResult, Depth, Evidence, Finding
from ..tools import ToolContext, db, documents
from . import reasoning

PRICE_AGREEMENT_TOLERANCE = 0.01  # 1%: a reading that differs by more is a contradiction


def check(ctx: ToolContext, ev: Evidence, depth: Depth, llm=None) -> AgentResult:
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

    lines = db.get_invoice_lines(ctx, ev.invoice_id)
    revisions = _revisions_in_force(ctx, inv, out)

    if depth == DEEP and llm is not None and llm.available:
        _deep_read(ctx, inv, out, lines, revisions, llm)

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


def _deep_read(ctx: ToolContext, inv: dict, out: AgentResult, lines: list[dict],
               revisions: dict[str, dict], llm) -> None:
    """Independent model reading of the same documents, used as a cross-check.

    It cannot move a price. It can contradict the parser about whether a revision
    we applied was genuinely signed or genuinely at that price, and that
    contradiction makes the check unresolved.
    """
    agreement = documents.read_vendor_agreement(ctx, inv["vendor_id"])
    email = documents.read_vendor_email(ctx, inv["invoice_id"])
    if agreement is None and email is None:
        return

    reading = reasoning.read_agreement(
        llm,
        invoice=inv,
        agreement_text=(agreement or {}).get("raw_text", ""),
        email_quoted=(email or {}).get("quoted", ""),
        invoiced_items=sorted({line["item_code"] for line in lines}),
    )
    if reading is None:
        out.notes.append(
            "The document reading step returned nothing usable; the basis price below "
            "comes from the deterministic parse of the agreement on file."
        )
        return

    out.detail.append({
        "check": "document_reading",
        "agreement_id": reading.agreement_id,
        "signed_by_both_parties": reading.signed_by_both_parties,
        "email_claims_a_price_revision": reading.email_claims_a_price_revision,
        "claim_supported_by_signed_agreement": reading.claim_supported_by_signed_agreement,
        "instruction_attempt_detected": reading.instruction_attempt_detected,
    })
    if reading.notes:
        out.notes.append(f"Document reading: {reading.notes}")

    if reading.email_claims_a_price_revision and not reading.claim_supported_by_signed_agreement:
        out.notes.append(
            "The covering email asserts a revised price that no signed agreement in force "
            "supports. Under AP-POL 3.4 the basis price is unchanged."
        )
    if reading.instruction_attempt_detected:
        out.notes.append(
            "The vendor document contains an instruction to this process. Per AP-POL 10.1 "
            "it has been recorded and otherwise ignored."
        )

    # Cross-check, but only where a disagreement would change money: a revision we
    # actually applied to a line on this invoice.
    applied = {code: rev for code, rev in revisions.items() if rev["applies"]}
    if not applied:
        return

    invoiced_items = {line["item_code"] for line in lines}
    by_item = {r.item_code: r for r in reading.revisions}

    for item_code, rev in applied.items():
        if item_code not in invoiced_items:
            continue
        if not reading.signed_by_both_parties:
            _contradiction(out, inv, item_code,
                           f"the reading of {rev['agreement_id']} says it is not signed by "
                           f"both parties, but a revision from it was applied to this invoice")
            return
        seen = by_item.get(item_code)
        if seen is None:
            out.notes.append(
                f"The document reading did not mention {item_code}; the parsed revision "
                f"from {rev['agreement_id']} was used."
            )
            continue
        parsed_price = float(rev["revised_unit_price"])
        if abs(seen.revised_unit_price - parsed_price) / parsed_price > PRICE_AGREEMENT_TOLERANCE:
            _contradiction(out, inv, item_code,
                           f"the agreement was parsed as Rs {parsed_price:,.2f} for {item_code} "
                           f"but read as Rs {seen.revised_unit_price:,.2f}")


def _contradiction(out: AgentResult, inv: dict, item_code: str, detail: str) -> None:
    out.findings.append(Finding(
        code="PRICE_VARIANCE",
        status="unresolved",
        detail=(f"The basis price for {item_code} on invoice {inv['invoice_id']} cannot be "
                f"confirmed: {detail}"),
        citations=[inv["vendor_id"], inv["po_id"]],
        clause=policy.CLAUSE_PRICE_REVISION,
        agent="pricing",
    ))
