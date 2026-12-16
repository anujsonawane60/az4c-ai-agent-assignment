"""Read-only accessors for the tables in data/ap.sqlite."""
from __future__ import annotations

import re
from typing import Any

from . import ToolContext, tool


def _row(r) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


@tool("get_invoice", "Fetch one invoice header by invoice_id.")
def get_invoice(ctx: ToolContext, invoice_id: str) -> dict[str, Any] | None:
    rows = ctx.query("SELECT * FROM invoices WHERE invoice_id = ?", (invoice_id,))
    if not rows:
        return None
    inv = dict(rows[0])
    ctx.cite(invoice_id)
    ctx.note(inv.get("total"), inv.get("subtotal"), inv.get("gst_amount"))
    return inv


@tool("get_invoice_lines", "Fetch every line of an invoice, in line order.")
def get_invoice_lines(ctx: ToolContext, invoice_id: str) -> list[dict[str, Any]]:
    rows = ctx.query(
        "SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY line_no", (invoice_id,)
    )
    lines = [dict(r) for r in rows]
    for ln in lines:
        ctx.note(ln.get("qty"), ln.get("unit_price"), ln.get("line_amount"),
                 ln.get("gst_rate"), ln.get("gst_amount"))
    return lines


@tool("get_vendor", "Fetch a vendor master record, including status and bank change date.")
def get_vendor(ctx: ToolContext, vendor_id: str) -> dict[str, Any] | None:
    rows = ctx.query("SELECT * FROM vendors WHERE vendor_id = ?", (vendor_id,))
    return _row(rows[0]) if rows else None


@tool("get_purchase_order", "Fetch a purchase order header, or None when the PO does not exist.")
def get_purchase_order(ctx: ToolContext, po_id: str) -> dict[str, Any] | None:
    # Cited either way: an absent PO is itself the evidence for UNKNOWN_PO.
    ctx.cite(po_id)
    rows = ctx.query("SELECT * FROM purchase_orders WHERE po_id = ?", (po_id,))
    return _row(rows[0]) if rows else None


@tool("get_po_lines", "Fetch the PO lines for a PO, keyed by line_no.")
def get_po_lines(ctx: ToolContext, po_id: str) -> dict[int, dict[str, Any]]:
    rows = ctx.query("SELECT * FROM po_lines WHERE po_id = ? ORDER BY line_no", (po_id,))
    out = {r["line_no"]: dict(r) for r in rows}
    for pl in out.values():
        ctx.note(pl.get("qty"), pl.get("unit_price"))
    return out


@tool("get_goods_receipts", "List the goods receipt notes recorded against a PO.")
def get_goods_receipts(ctx: ToolContext, po_id: str) -> list[dict[str, Any]]:
    rows = ctx.query("SELECT * FROM goods_receipts WHERE po_id = ? ORDER BY grn_id", (po_id,))
    grns = [dict(r) for r in rows]
    ctx.cite(*[g["grn_id"] for g in grns])
    return grns


@tool("get_received_quantities",
      "Total quantity received per PO line across every GRN for that PO.")
def get_received_quantities(ctx: ToolContext, po_id: str) -> dict[int, int]:
    rows = ctx.query(
        """SELECT l.po_line_no AS po_line_no, SUM(l.qty_received) AS qty
             FROM grn_lines l
             JOIN goods_receipts g ON g.grn_id = l.grn_id
            WHERE g.po_id = ?
         GROUP BY l.po_line_no""",
        (po_id,),
    )
    out = {r["po_line_no"]: int(r["qty"] or 0) for r in rows}
    ctx.note(*out.values())
    return out


@tool("get_item", "Fetch an item master record, including its GST rate.")
def get_item(ctx: ToolContext, item_code: str) -> dict[str, Any] | None:
    rows = ctx.query("SELECT * FROM items WHERE item_code = ?", (item_code,))
    if not rows:
        return None
    item = dict(rows[0])
    ctx.note(item.get("gst_rate"))
    return item


def normalise_invoice_no(value: str | None) -> str:
    """4.1 ignore spaces, dashes, slashes and capitals when comparing numbers."""
    return re.sub(r"[\s\-/]", "", value or "").upper()


@tool("find_candidate_duplicates",
      "Find other invoices from the same vendor for the same total, for duplicate testing.")
def find_candidate_duplicates(
    ctx: ToolContext, vendor_id: str, total: float, exclude_invoice_id: str
) -> list[dict[str, Any]]:
    rows = ctx.query(
        """SELECT * FROM invoices
            WHERE vendor_id = ? AND invoice_id <> ? AND ABS(total - ?) <= 0.01
         ORDER BY invoice_date""",
        (vendor_id, exclude_invoice_id, total),
    )
    return [dict(r) for r in rows]


@tool("get_payment", "Fetch the payment record for an invoice, if one exists.")
def get_payment(ctx: ToolContext, invoice_id: str) -> dict[str, Any] | None:
    rows = ctx.query("SELECT * FROM payments WHERE invoice_id = ?", (invoice_id,))
    return _row(rows[0]) if rows else None
