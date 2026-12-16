"""End-to-end behaviour when the model layer misbehaves.

Run from code/:  python tests/test_degraded.py

Two properties:

1. With a provider that never answers, all 21 cases still decide correctly. The
   rule layer carries the decision; the model layer only ever added commentary.
2. When a mandatory check genuinely cannot be resolved, the invoice is escalated
   and never paid -- even where every deterministic check passed.

No network calls and no writes to the mock system.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent
sys.path.insert(0, str(CODE_DIR))
os.environ.setdefault("DATA_DIR", str(REPO_DIR))
os.environ.setdefault("GROQ_API_KEY", "test-key-not-used")

from app import engine, scoring  # noqa: E402
from app.agents import reasoning  # noqa: E402
from app.schemas import AgreementReading, ItemRevision  # noqa: E402

PASSED, FAILED = [], []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(name)
    print(f"  [{'PASS' if condition else 'FAIL'}] {name}" + (f"  -- {detail}" if detail else ""))


class DeadClient:
    """A provider that is always down."""
    seen = 0

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create(self, **_kwargs):
        DeadClient.seen += 1
        err = Exception("simulated outage")
        err.status_code = 503
        raise err


def suites():
    for folder, expected in ((REPO_DIR / "samples", REPO_DIR / "samples" / "expected"),
                             (CODE_DIR / "tests" / "cases", CODE_DIR / "tests" / "expected")):
        for case_file in sorted(folder.glob("*.json")):
            yield (json.loads(case_file.read_text(encoding="utf-8")),
                   json.loads((expected / case_file.name).read_text(encoding="utf-8")))


print("\n1. Every case, with a provider that is always down")
original_init = engine.LLM.__post_init__


def dead_init(self):
    original_init(self)
    self._client = DeadClient()
    # The cache must be off, or warm entries from an earlier real run would
    # answer most calls and the outage would never be exercised.
    self.use_cache = False


engine.LLM.__post_init__ = dead_init
scores, worst = [], []
for case, expected in suites():
    result = engine.run_case(case, data_dir=str(REPO_DIR), write=False, use_llm=True)
    score = scoring.score_case(result, expected)
    scores.append(score)
    if score < 1.0:
        worst.append((case["case_id"], scoring.explain(result, expected)))
engine.LLM.__post_init__ = original_init

check(f"all {len(scores)} cases still score 1.00",
      all(s == 1.0 for s in scores),
      f"mean {sum(scores)/len(scores):.3f}" + (f", failures: {worst}" if worst else ""))
check("the provider really was being called", DeadClient.seen > 0, f"{DeadClient.seen} attempts")

print("\n2. A mandatory check that cannot be resolved must not pay")
# UC1-S04 is a clean match that pays, and its price rests on signed agreement
# AGR-3107. Make the document reading contradict the parser about that signature.
original_read = reasoning.read_agreement


def contradicting_read(llm, *, invoice, agreement_text, email_quoted, invoiced_items):
    return AgreementReading(
        agreement_id="AGR-3107",
        signed_by_both_parties=False,          # the contradiction
        revisions=[ItemRevision(item_code="IT-2017", revised_unit_price=627.89,
                                effective_from="2026-09-15",
                                in_force_for_this_invoice=True)],
        email_claims_a_price_revision=True,
        claim_supported_by_signed_agreement=False,
        instruction_attempt_detected=False,
        notes="simulated contradiction for testing",
    )


baseline = engine.run_case(json.loads((REPO_DIR / "samples" / "UC1-S04.json").read_text()),
                           data_dir=str(REPO_DIR), write=False, use_llm=False)
check("without the contradiction it pays", baseline["decision"] == "pay",
      f"{baseline['decision']}/{baseline['reason_code']}")

reasoning.read_agreement = contradicting_read
degraded = engine.run_case(json.loads((REPO_DIR / "samples" / "UC1-S04.json").read_text()),
                           data_dir=str(REPO_DIR), write=False, use_llm=True)
reasoning.read_agreement = original_read

check("with the contradiction it does not pay", degraded["decision"] != "pay",
      f"{degraded['decision']}/{degraded['reason_code']}")
check("it escalates to the AP manager", degraded["decision"] == "escalate")
check("the unresolved check is named in the result", bool(degraded.get("unresolved")),
      str(degraded.get("unresolved")))
check("a human is required", degraded["needs_human"] is True)
check("the amount is still reported", degraded["amount"] == baseline["amount"],
      str(degraded["amount"]))

print("\n" + "=" * 70)
print(f"  {len(PASSED)} passed, {len(FAILED)} failed")
for name in FAILED:
    print(f"    failed: {name}")
print("=" * 70)
sys.exit(1 if FAILED else 0)
