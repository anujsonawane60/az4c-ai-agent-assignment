"""Ingest and planning.

`probe` establishes facts about data availability. `floor` turns those facts into
the two things the planner may not override: the checks that must run, and the
minimum investigation depth for each agent.

The planner decides which specialists to run, how deep each one investigates, and
which hypotheses to record. Depth is the decision with teeth: it determines
whether an agent reads documents and spends a model call at all.

It does not decide execution order. The selected agents run concurrently as one
graph superstep, and under AP-POL 7.1 the outcome is independent of the order
they finish in, so there is no sequence to choose. `Plan.selected` is a set.

What the planner cannot do is drop a check the data supports, or investigate less
deeply than the evidence demands. `clamp` enforces that and records every
override in the plan's `clamps` list.
"""
from __future__ import annotations

from .agents import OWNS
from .llm import PLANNER_MODEL
from .state import AGENTS, DEEP, SHALLOW, Depth, Evidence, Plan
from .tools import ToolContext, db, documents


def probe(ctx: ToolContext, invoice_id: str) -> Evidence:
    """Cheap, deterministic look at what this invoice has to work with."""
    ev = Evidence(invoice_id=invoice_id)
    inv = db.get_invoice(ctx, invoice_id)
    if inv is None:
        return ev

    ev.exists = True
    ev.vendor_id = inv["vendor_id"]
    ev.po_id = inv["po_id"]
    ev.invoice_date = inv["invoice_date"]
    ev.total = float(inv["total"] or 0.0)
    ev.line_count = len(db.get_invoice_lines(ctx, invoice_id))

    vendor = db.get_vendor(ctx, inv["vendor_id"]) or {}
    ev.vendor_status = vendor.get("status")
    ev.bank_changed_on = vendor.get("bank_account_changed_on")

    ev.po_exists = db.get_purchase_order(ctx, inv["po_id"]) is not None
    ev.grn_exists = bool(db.get_goods_receipts(ctx, inv["po_id"])) if ev.po_exists else False
    ev.has_agreement = documents.find_vendor_agreement(ctx, inv["vendor_id"])
    ev.has_email = documents.read_vendor_email(ctx, invoice_id) is not None
    return ev


def floor(ev: Evidence) -> tuple[dict[str, list[str]], dict[str, Depth]]:
    """The mandatory floor: what must run, and how deeply, whatever the planner says.

    A check is dropped only when the data makes it impossible, never because
    another check has already failed. That keeps `other_reasons` complete under
    AP-POL 7.1.
    """
    required: dict[str, list[str]] = {
        # Needs only the invoice header, the vendor master and the invoice index.
        "risk_fraud": list(OWNS["risk_fraud"]),
        # Needs only the invoice lines and the item master, so a missing PO or GRN
        # does not stop it.
        "tax": list(OWNS["tax"]),
    }

    po_rules = ["UNKNOWN_PO"]
    if ev.po_exists:
        po_rules.append("MISSING_GRN")
        if ev.grn_exists:
            po_rules.append("QTY_SHORT")
    required["po_delivery"] = po_rules

    # No PO line means no basis price, so there is nothing for pricing to compare.
    if ev.po_exists:
        required["pricing"] = list(OWNS["pricing"])

    min_depth: dict[str, Depth] = {a: SHALLOW for a in AGENTS}
    if ev.has_agreement or ev.has_email:
        # A signed revision or a vendor claim about price must be read, not assumed.
        min_depth["pricing"] = DEEP
    if ev.has_email and not ev.grn_exists:
        # A covering email may assert delivery; 6.3 means we must look and refuse it.
        min_depth["po_delivery"] = DEEP
    return required, min_depth


def baseline_plan(ev: Evidence) -> Plan:
    """The plan used when no model is available, and the starting point for the model."""
    required, min_depth = floor(ev)
    selected = [a for a in ("risk_fraud", "po_delivery", "pricing", "tax") if a in required]
    plan = Plan(
        selected=selected,
        depth={a: min_depth[a] for a in selected},
        skipped={a: "no rule of this agent is supported by the available data"
                 for a in AGENTS if a not in required},
        rationale="Deterministic baseline: run every check the data supports, "
                  "cheapest first, at the minimum depth the evidence requires.",
        source="deterministic",
    )
    return clamp(plan, ev)


PLANNER_SYSTEM = (
    "You are the planning step of an accounts payable exception desk. One invoice has "
    "arrived. Four specialists can examine it:\n"
    "  risk_fraud   duplicate invoices, blocked vendors, recent bank account changes\n"
    "  po_delivery  purchase order exists, goods receipt posted, quantity received\n"
    "  pricing      unit price against the PO price or a signed price revision\n"
    "  tax          GST rate against the item master, GST totals\n\n"
    "Decide which specialists to run, and which of them should run deep. A deep "
    "specialist reads the supporting documents and reasons about them, which costs time "
    "and money; a shallow one applies its arithmetic rules only. Most invoices are clean "
    "and need nothing deep. Go deep where the evidence suggests a document actually "
    "matters, such as a signed price agreement on file or a covering email from the vendor.\n\n"
    "Two hard limits on you. You cannot decide the outcome: the rule engine does that from "
    "what the specialists find. And you cannot reduce coverage -- any check the data "
    "supports will be run whether or not you list it, and any depth the evidence demands "
    "will be applied whether or not you ask for it. Plan for speed and focus; correctness "
    "is guaranteed beneath you."
)


def llm_plan(ev: Evidence, llm) -> Plan:
    """Ask the model for a plan, then force it back up to the floor.

    Falls back to the deterministic baseline when no model is available or the
    reply cannot be validated.
    """
    from .schemas import PlanProposal

    if llm is None or not llm.available:
        return baseline_plan(ev)

    required, min_depth = floor(ev)
    user = "\n".join([
        f"Invoice {ev.invoice_id}, vendor {ev.vendor_id}, purchase order {ev.po_id}.",
        f"Invoice date {ev.invoice_date}. Total Rs {ev.total:,.2f}. Lines: {ev.line_count}.",
        f"Vendor status on the master: {ev.vendor_status}.",
        f"Vendor bank account last changed: {ev.bank_changed_on or 'never recorded'}.",
        f"Purchase order found in our system: {'yes' if ev.po_exists else 'NO'}.",
        f"Goods receipt posted by stores: {'yes' if ev.grn_exists else 'NO'}.",
        f"Signed price agreement on file for this vendor: "
        f"{'yes' if ev.has_agreement else 'no'}.",
        f"Covering email sent with this invoice: {'yes' if ev.has_email else 'no'}.",
        "",
        f"Specialists whose checks the data supports: {sorted(required)}.",
        "Return your plan.",
    ])

    proposal = llm.structured(agent="planner", model=PLANNER_MODEL, system=PLANNER_SYSTEM,
                              user=user, schema_model=PlanProposal, max_tokens=900)
    if proposal is None:
        plan = baseline_plan(ev)
        plan.rationale = ("The planning model gave no usable reply, so the deterministic "
                          "baseline plan was used.")
        plan.source = "deterministic-fallback"
        return plan

    deep = set(proposal.deep)
    plan = Plan(
        selected=[a for a in proposal.agents if a in AGENTS],
        depth={a: (DEEP if a in deep else SHALLOW)
               for a in proposal.agents if a in AGENTS},
        hypotheses=[h.model_dump() for h in proposal.hypotheses],
        rationale=proposal.rationale,
        source="model",
    )
    plan = clamp(plan, ev)
    if proposal.second_round:
        plan.clamps.append(
            "the planner asked for a second round; not implemented in this part, recorded only")
    return plan


def clamp(plan: Plan, ev: Evidence) -> Plan:
    """Force a plan back up to the mandatory floor, recording each override.

    The planner may always add scrutiny: extra agents, deeper investigation. It
    may never remove a runnable check or investigate below the floor.
    """
    required, min_depth = floor(ev)

    for agent in required:
        if agent not in plan.selected:
            plan.selected.append(agent)
            plan.clamps.append(
                f"{agent} was not in the plan but its checks {required[agent]} are "
                f"supported by the data; added"
            )
        plan.skipped.pop(agent, None)

    for agent in list(plan.selected):
        if agent not in required:
            plan.selected.remove(agent)
            plan.skipped.setdefault(
                agent, "no rule of this agent is supported by the available data"
            )
            plan.clamps.append(f"{agent} was planned but has no runnable check; removed")
            continue
        chosen = plan.depth.get(agent, SHALLOW)
        if chosen == SHALLOW and min_depth[agent] == DEEP:
            plan.depth[agent] = DEEP
            plan.clamps.append(
                f"{agent} was planned shallow but the evidence requires a deep read; raised"
            )
        else:
            plan.depth[agent] = chosen

    return plan
