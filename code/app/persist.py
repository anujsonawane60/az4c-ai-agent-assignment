"""Writes. Nothing here runs until the decision is final.

Three destinations:

* `mock_system/erp_payment_status.jsonl` at the repository root: one line per
  decided invoice.
* `mock_system/outbox/<invoice_id>.md`: the letter to the vendor, for holds only.
* `code/out/traces/<trace_id>.json`: the full trace this run's `trace_id` points at.

The data pack itself is never written to.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent
MOCK_DIR = REPO_DIR / "mock_system"
TRACE_DIR = CODE_DIR / "out" / "traces"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_erp_status(invoice_id: str, decision: str, reason_code: str,
                      trace_id: str, when: str | None = None) -> Path:
    """Append the decision to the mock ERP's payment status log."""
    MOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = MOCK_DIR / "erp_payment_status.jsonl"
    entry = {
        "invoice_id": invoice_id,
        "status": decision,
        "reason": reason_code,
        "time": when or now_iso(),
        "trace_id": trace_id,
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


def write_vendor_email(invoice_id: str, body: str) -> Path:
    """Write the vendor letter for a held invoice (AP-POL 9.1)."""
    outbox = MOCK_DIR / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{invoice_id}.md"
    path.write_text(body, encoding="utf-8")
    return path


def write_trace(trace_id: str, payload: dict[str, Any]) -> Path:
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    path = TRACE_DIR / f"{trace_id}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
