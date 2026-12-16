"""Scoring, mirroring the semantics the pack documents for the hidden cases.

An expected file lists only what is scored: `decision`, `reason_code` (one or
more accepted codes), `amount` with a tolerance, `must_cite` (IDs our citations
must include), `key_numbers` (which must appear among the numbers in the result)
and `needs_human`. Each field present in the expected file carries equal weight.

Deliberately not lenient: a scorer that is kinder than the grader tells us
nothing useful.
"""
from __future__ import annotations

from typing import Any

NUMBER_TOLERANCE = 1.0


def collect_numbers(node: Any, found: list[float] | None = None) -> list[float]:
    """Every number anywhere in the result, which is what `key_numbers` matches against."""
    found = [] if found is None else found
    if isinstance(node, bool):
        return found
    if isinstance(node, (int, float)):
        found.append(float(node))
    elif isinstance(node, dict):
        for value in node.values():
            collect_numbers(value, found)
    elif isinstance(node, (list, tuple)):
        for value in node:
            collect_numbers(value, found)
    return found


def score_case(result: dict, expected: dict) -> float:
    """Score one result from 0 to 1 over the fields the expected file specifies."""
    checks: list[bool] = []

    if "decision" in expected:
        checks.append(result.get("decision") == expected["decision"])

    if "reason_code" in expected:
        accepted = expected["reason_code"]
        accepted = [accepted] if isinstance(accepted, str) else list(accepted)
        checks.append(result.get("reason_code") in accepted)

    if "amount" in expected:
        checks.append(_amount_ok(result.get("amount"), expected["amount"]))

    if "must_cite" in expected:
        citations = {str(c) for c in result.get("citations") or []}
        checks.append(all(str(c) in citations for c in expected["must_cite"]))

    if "key_numbers" in expected:
        numbers = collect_numbers(result)
        checks.append(all(
            any(abs(float(k) - n) <= NUMBER_TOLERANCE for n in numbers)
            for k in expected["key_numbers"]
        ))

    if "needs_human" in expected:
        checks.append(bool(result.get("needs_human")) == bool(expected["needs_human"]))

    if not checks:
        return 0.0
    return round(sum(1 for c in checks if c) / len(checks), 4)


def explain(result: dict, expected: dict) -> list[str]:
    """Per-field pass/fail, for working out why a case scored what it did."""
    out: list[str] = []
    if "decision" in expected:
        ok = result.get("decision") == expected["decision"]
        out.append(f"{'ok ' if ok else 'BAD'} decision: {result.get('decision')} "
                   f"(expected {expected['decision']})")
    if "reason_code" in expected:
        accepted = expected["reason_code"]
        accepted = [accepted] if isinstance(accepted, str) else list(accepted)
        ok = result.get("reason_code") in accepted
        out.append(f"{'ok ' if ok else 'BAD'} reason_code: {result.get('reason_code')} "
                   f"(accepted {accepted})")
    if "amount" in expected:
        ok = _amount_ok(result.get("amount"), expected["amount"])
        out.append(f"{'ok ' if ok else 'BAD'} amount: {result.get('amount')} "
                   f"(expected {expected['amount']})")
    if "must_cite" in expected:
        citations = {str(c) for c in result.get("citations") or []}
        missing = [c for c in expected["must_cite"] if str(c) not in citations]
        out.append(f"{'ok ' if not missing else 'BAD'} must_cite"
                   + (f": missing {missing}" if missing else ""))
    if "key_numbers" in expected:
        numbers = collect_numbers(result)
        missing = [k for k in expected["key_numbers"]
                   if not any(abs(float(k) - n) <= NUMBER_TOLERANCE for n in numbers)]
        out.append(f"{'ok ' if not missing else 'BAD'} key_numbers"
                   + (f": missing {missing}" if missing else ""))
    if "needs_human" in expected:
        ok = bool(result.get("needs_human")) == bool(expected["needs_human"])
        out.append(f"{'ok ' if ok else 'BAD'} needs_human: {result.get('needs_human')} "
                   f"(expected {expected['needs_human']})")
    return out


def _amount_ok(actual: Any, expected_amount: Any) -> bool:
    if actual is None:
        return expected_amount is None
    if isinstance(expected_amount, dict):
        target = float(expected_amount.get("value", 0.0))
        tolerance = float(expected_amount.get("tolerance", 0.0))
    else:
        target, tolerance = float(expected_amount), 0.0
    return abs(float(actual) - target) <= tolerance
