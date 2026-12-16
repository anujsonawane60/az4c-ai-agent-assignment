"""The four specialists.

Each owns a disjoint set of reason codes and exposes the same entry point:

    check(ctx, evidence, depth) -> AgentResult

The deterministic rule layer is the whole of the check. `depth` controls whether
the agent also runs a model step to interpret documents; that step can add
context and can raise a check to "unresolved", but it never performs arithmetic
and never decides a reason code on its own.
"""
from __future__ import annotations

from . import po_delivery, pricing, risk_fraud, tax  # noqa: F401  (import for registry side effect)

CHECKS = {
    "risk_fraud": risk_fraud.check,
    "po_delivery": po_delivery.check,
    "pricing": pricing.check,
    "tax": tax.check,
}

OWNS = {
    "risk_fraud": ("DUPLICATE", "VENDOR_BLOCKED", "BANK_CHANGE_RISK"),
    "po_delivery": ("UNKNOWN_PO", "MISSING_GRN", "QTY_SHORT"),
    "pricing": ("PRICE_VARIANCE",),
    "tax": ("GST_MISMATCH",),
}
