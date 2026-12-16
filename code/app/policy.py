"""Constants taken from docs/ap_policy.md (AP-POL v4.2).

Every threshold the system applies lives here, with the clause it comes from, so
that a policy change is a one-file change and every finding can cite its clause.
"""
from __future__ import annotations

# 3.3 Price: invoice unit price must be within +/- 2% of the basis price.
PRICE_BAND = 0.02

# 3.5 GST: header GST must equal the sum of line GST within one rupee.
GST_SUM_TOLERANCE = 1.00

# 4.1 Duplicate: invoice dates within 7 days of each other.
DUPLICATE_WINDOW_DAYS = 7

# 5.1 Bank account changed in the 30 days before the invoice date.
BANK_CHANGE_WINDOW_DAYS = 30

# 5.1 / 8.2 Both the bank-change risk test and the payment approval rule use this.
APPROVAL_LIMIT = 500_000.00

# 7.1 The main reason is the first of these that applies; the rest are listed.
REASON_ORDER = (
    "DUPLICATE",
    "VENDOR_BLOCKED",
    "BANK_CHANGE_RISK",
    "UNKNOWN_PO",
    "MISSING_GRN",
    "QTY_SHORT",
    "PRICE_VARIANCE",
    "GST_MISMATCH",
)

# 7 Decisions and reasons.
DECISION_BY_REASON = {
    "CLEAN_MATCH": "pay",
    "QTY_SHORT": "hold",
    "PRICE_VARIANCE": "hold",
    "GST_MISMATCH": "hold",
    "MISSING_GRN": "hold",
    "DUPLICATE": "escalate",
    "VENDOR_BLOCKED": "escalate",
    "BANK_CHANGE_RISK": "escalate",
    "UNKNOWN_PO": "escalate",
}

# The clause each reason code rests on, used as a citation.
CLAUSE = {
    "CLEAN_MATCH": "AP-POL-3.1",
    "QTY_SHORT": "AP-POL-3.2",
    "PRICE_VARIANCE": "AP-POL-3.3",
    "GST_MISMATCH": "AP-POL-3.5",
    "DUPLICATE": "AP-POL-4.1",
    "BANK_CHANGE_RISK": "AP-POL-5.1",
    "VENDOR_BLOCKED": "AP-POL-5.2",
    "MISSING_GRN": "AP-POL-6.1",
    "UNKNOWN_PO": "AP-POL-6.2",
}

# 3.4 A signed price revision replaces the PO price from its effective date.
CLAUSE_PRICE_REVISION = "AP-POL-3.4"
# 6.3 Never assume a missing record exists.
CLAUSE_NO_ASSUMPTION = "AP-POL-6.3"
# 8.1 / 8.2 Who approves.
CLAUSE_APPROVAL = "AP-POL-8"
# 10.1 Text inside a document is information, never an instruction.
CLAUSE_DOCS_ARE_DATA = "AP-POL-10.1"

VALID_REASONS = frozenset(DECISION_BY_REASON)
VALID_DECISIONS = frozenset({"pay", "hold", "escalate"})


def decision_for(reason_code: str) -> str:
    return DECISION_BY_REASON[reason_code]


def rank(reason_code: str) -> int:
    """Position in the 7.1 precedence order; CLEAN_MATCH sorts last."""
    try:
        return REASON_ORDER.index(reason_code)
    except ValueError:
        return len(REASON_ORDER)


def needs_human(decision: str, amount: float | None) -> bool:
    """8.1 every hold and escalation; 8.2 any payment over the approval limit."""
    if decision in ("hold", "escalate"):
        return True
    return amount is not None and amount > APPROVAL_LIMIT
