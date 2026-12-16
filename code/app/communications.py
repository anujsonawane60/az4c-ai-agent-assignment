"""The letter to the vendor, per AP-POL 9.1.

A held invoice gets an email naming the affected lines, what we expected, what
was invoiced and what we need back. Escalations are internal and are never
shared with the vendor, so nothing here is called for them.

This builds the email deterministically from the findings. A model may later be
asked to phrase it, but it is given only these resolved facts to work from, never
the vendor's own email.
"""
from __future__ import annotations

from .state import Finding

ASK = {
    "QTY_SHORT": "a credit note for the quantity not delivered, or proof of delivery "
                 "for the balance recorded by our stores",
    "PRICE_VARIANCE": "a corrected invoice at the agreed price, or a credit note for "
                      "the difference",
    "GST_MISMATCH": "a corrected invoice showing the correct GST rate and totals",
    "MISSING_GRN": "proof of delivery, so that our stores can post the goods receipt",
}


def draft_hold_email(invoice: dict, reason_code: str, findings: list[Finding],
                     other_reasons: list[str]) -> str:
    relevant = [f for f in findings if f.status == "fail"]
    lines_cited = sorted({c for f in relevant for c in f.citations if "-L" in c})

    body = [
        f"# Invoice {invoice['invoice_id']} is on hold",
        "",
        f"**To:** {invoice.get('vendor_id', '')}",
        f"**Invoice:** {invoice['invoice_id']} "
        f"(your reference {invoice.get('vendor_invoice_no', 'n/a')})",
        f"**Invoice date:** {invoice.get('invoice_date', 'n/a')}",
        f"**Purchase order:** {invoice.get('po_id', 'n/a')}",
        f"**Invoice total:** Rs {float(invoice.get('total') or 0):,.2f}",
        "",
        "Dear Sir/Madam,",
        "",
        "We have checked the invoice above against the purchase order and the goods "
        "received, and cannot release it for payment yet.",
        "",
        "## What we found",
        "",
    ]

    for finding in relevant:
        body.append(f"- **{finding.code}** ({finding.clause}): {finding.detail}")
    if lines_cited:
        body += ["", f"**Invoice lines affected:** {', '.join(lines_cited)}"]

    asks = [ASK[c] for c in [reason_code, *other_reasons] if c in ASK]
    if asks:
        body += ["", "## What we need from you", ""]
        body += [f"- Please send {a}." for a in dict.fromkeys(asks)]

    body += [
        "",
        "Once we have this we will complete the check and release payment if it agrees "
        "with our records.",
        "",
        "Regards,",
        "Accounts Payable",
        "Kestrel Auto Components Pvt Ltd",
        "",
    ]
    return "\n".join(body)
