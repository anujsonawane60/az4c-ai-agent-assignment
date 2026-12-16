"""Turns findings into a decision. No model is involved at this step.

Order of business, from AP-POL 7 and 7.1:

1. Any unresolved mandatory check blocks payment. We cannot certify an invoice we
   could not finish checking, and 6.3 forbids filling in what we do not know.
   The invoice is escalated to the AP manager rather than held, because a hold
   obliges us to tell the vendor what we expected against what they invoiced
   (9.1), which is exactly what an unresolved check cannot state.
2. Otherwise, no failure is a clean match.
3. Otherwise, the main reason is the first failure in the 7.1 order and the rest
   are listed; the decision follows the main reason.
"""
from __future__ import annotations

from . import policy
from .state import Finding, Verdict


def adjudicate(findings: list[Finding], amount: float | None) -> Verdict:
    failures = [f for f in findings if f.status == "fail"]
    unresolved = [f for f in findings if f.status == "unresolved"]

    failed_codes = _ordered({f.code for f in failures})
    unresolved_codes = _ordered({f.code for f in unresolved})

    if unresolved_codes:
        reason = _ordered(set(failed_codes) | set(unresolved_codes))[0]
        return Verdict(
            decision="escalate",
            reason_code=reason,
            other_reasons=[c for c in failed_codes if c != reason],
            unresolved=unresolved_codes,
            needs_human=True,
            rationale=(
                "A mandatory check could not be completed, so the invoice cannot be "
                "certified for payment and goes to the AP manager: "
                + "; ".join(f.detail for f in unresolved)
            ),
        )

    if not failed_codes:
        decision = policy.decision_for("CLEAN_MATCH")
        return Verdict(
            decision=decision,
            reason_code="CLEAN_MATCH",
            needs_human=policy.needs_human(decision, amount),
            rationale=(
                "Quantity, price, GST, duplicate, vendor and document checks all pass, "
                "so this is a clean match under AP-POL 3.1."
            ),
        )

    reason = failed_codes[0]
    decision = policy.decision_for(reason)
    main = next(f for f in failures if f.code == reason)
    return Verdict(
        decision=decision,
        reason_code=reason,
        other_reasons=failed_codes[1:],
        needs_human=policy.needs_human(decision, amount),
        rationale=main.detail,
    )


def _ordered(codes: set[str]) -> list[str]:
    """Sort reason codes into the AP-POL 7.1 precedence order."""
    return sorted(codes, key=policy.rank)
