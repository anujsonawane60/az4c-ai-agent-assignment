"""The objects that move through the graph.

A Finding is what an agent returns: either a confirmed policy failure, or a check
it could not resolve. The adjudicator never sees raw documents, only Findings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["fail", "unresolved"]
Depth = Literal["shallow", "deep"]

SHALLOW: Depth = "shallow"
DEEP: Depth = "deep"

AGENTS = ("risk_fraud", "po_delivery", "pricing", "tax")


@dataclass
class Finding:
    """One policy check that did not pass.

    status "fail"       -> the check ran and the invoice breaches the clause.
    status "unresolved" -> the check could not be completed, so the invoice
                           cannot be certified. Never pay on an unresolved check.
    """
    code: str
    status: Status
    detail: str
    citations: list[str] = field(default_factory=list)
    numbers: list[float] = field(default_factory=list)
    clause: str = ""
    agent: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "status": self.status,
            "detail": self.detail,
            "citations": self.citations,
            "clause": self.clause,
            "agent": self.agent,
        }


@dataclass
class AgentResult:
    """What one specialist returns: its findings, plus the comparison detail that
    goes into the result's `lines` array so the numbers it used are visible."""
    agent: str
    findings: list[Finding] = field(default_factory=list)
    detail: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    """What ingest establishes before any agent runs.

    These are facts about data availability, not judgements. The planner reads
    them; it cannot change them.
    """
    invoice_id: str
    exists: bool = False
    vendor_id: str | None = None
    po_id: str | None = None
    invoice_date: str | None = None
    total: float | None = None
    line_count: int = 0
    po_exists: bool = False
    grn_exists: bool = False
    has_agreement: bool = False
    has_email: bool = False
    vendor_status: str | None = None
    bank_changed_on: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Plan:
    """What the planner decided, and what the floor forced.

    `clamps` records every time the planner tried to go below the mandatory
    floor and was overruled. It is written to the trace.
    """
    selected: list[str] = field(default_factory=list)
    depth: dict[str, Depth] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    hypotheses: list[dict[str, Any]] = field(default_factory=list)
    rationale: str = ""
    clamps: list[str] = field(default_factory=list)
    source: str = "deterministic"

    def as_dict(self) -> dict[str, Any]:
        return {
            "selected": self.selected,
            "runs_concurrently": True,
            "depth": self.depth,
            "skipped": self.skipped,
            "hypotheses": self.hypotheses,
            "rationale": self.rationale,
            "clamps": self.clamps,
            "source": self.source,
        }


@dataclass
class Verdict:
    """The adjudicated outcome."""
    decision: str
    reason_code: str
    other_reasons: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    needs_human: bool = False
    rationale: str = ""
