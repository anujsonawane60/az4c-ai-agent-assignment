"""Ingest and planning.

`probe` establishes facts about data availability. `floor` turns those facts into
the two things the planner may not override: the checks that must run, and the
minimum investigation depth for each agent.

The planner itself decides execution order, how deep each agent investigates,
which hypotheses to pursue, and whether a second round is worth running. Those
are real decisions -- depth determines whether an agent reads documents and
spends a model call at all. What the planner cannot do is drop a check that the
data supports, or investigate less deeply than the evidence demands. `clamp`
enforces that and records every override in the plan's `clamps` list.
"""
from __future__ import annotations

from .agents import OWNS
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
    """The plan used when no model is available, and the starting point for the model.

    Cheapest-first ordering: the checks that can escalate on header data alone run
    before the ones that walk every line.
    """
    required, min_depth = floor(ev)
    order = [a for a in ("risk_fraud", "po_delivery", "pricing", "tax") if a in required]
    plan = Plan(
        order=order,
        depth={a: min_depth[a] for a in order},
        skipped={a: "no rule of this agent is supported by the available data"
                 for a in AGENTS if a not in required},
        rationale="Deterministic baseline: run every check the data supports, "
                  "cheapest first, at the minimum depth the evidence requires.",
        source="deterministic",
    )
    return clamp(plan, ev)


def clamp(plan: Plan, ev: Evidence) -> Plan:
    """Force a plan back up to the mandatory floor, recording each override.

    The planner may always add scrutiny: extra agents, deeper investigation. It
    may never remove a runnable check or investigate below the floor.
    """
    required, min_depth = floor(ev)

    for agent in required:
        if agent not in plan.order:
            plan.order.append(agent)
            plan.clamps.append(
                f"{agent} was not in the plan but its checks {required[agent]} are "
                f"supported by the data; added"
            )
        plan.skipped.pop(agent, None)

    for agent in list(plan.order):
        if agent not in required:
            plan.order.remove(agent)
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
