"""The tool layer. Agents reach the data pack only through these functions.

Two things every tool does, and nothing else in the system does:

* it records the IDs it read, so `citations` is a by-product of what the run
  actually looked at rather than something a model nominates;
* it records the numbers it read, so `key_numbers` scoring has something to
  match against.

Tools are read-only. The SQLite connection is opened in read-only mode so that
"never change the source data" is enforced by the driver, not by convention.
"""
from __future__ import annotations

import contextvars
import functools
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

REGISTRY: dict[str, dict[str, Any]] = {}

# Which agent is calling. The graph runs specialists concurrently, so the call log
# would otherwise interleave with no way to attribute a read to the agent that made
# it. LangGraph runs each node in a copied context, so a ContextVar set inside a
# node stays isolated to that node.
CURRENT_AGENT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_agent", default="orchestrator")


def tool(name: str, description: str) -> Callable:
    """Register a tool and log every call against the run's trace."""

    def decorate(fn: Callable) -> Callable:
        REGISTRY[name] = {"name": name, "description": description, "fn": fn}

        @functools.wraps(fn)
        def wrapper(ctx: "ToolContext", *args, **kwargs):
            started = time.perf_counter()
            try:
                out = fn(ctx, *args, **kwargs)
            except Exception as exc:  # recorded, then re-raised for the agent to turn into a Finding
                ctx.calls.append({
                    "agent": CURRENT_AGENT.get(), "tool": name,
                    "args": _describe(args, kwargs),
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                })
                raise
            ctx.calls.append({
                "agent": CURRENT_AGENT.get(), "tool": name,
                "args": _describe(args, kwargs),
                "ms": round((time.perf_counter() - started) * 1000, 2),
                "rows": _size(out),
            })
            return out

        return wrapper

    return decorate


def _describe(args: tuple, kwargs: dict) -> dict[str, Any]:
    return {"positional": [str(a) for a in args], **{k: str(v) for k, v in kwargs.items()}}


def _size(out: Any) -> int | None:
    if out is None:
        return 0
    if isinstance(out, (list, tuple, dict)):
        return len(out)
    return 1


class ToolContext:
    """Per-run handle on the data pack, plus the citation and number ledger."""

    def __init__(self, data_dir: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir or os.environ.get("DATA_DIR", ".")).resolve()
        self.citations: set[str] = set()
        self.numbers: list[float] = []
        self.calls: list[dict[str, Any]] = []
        # The graph runs parallel branches in worker threads and SQLite connections
        # are bound to the thread that opened them, so each thread gets its own.
        self._local = threading.local()
        self._opened: list[sqlite3.Connection] = []

    # -- data pack locations -------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.data_dir / "data" / "ap.sqlite"

    @property
    def docs_dir(self) -> Path:
        return self.data_dir / "docs"

    @property
    def con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            if not self.db_path.is_file():
                raise FileNotFoundError(
                    f"ap.sqlite not found at {self.db_path}. Set DATA_DIR to the data pack folder."
                )
            con = sqlite3.connect(f"{self.db_path.as_uri()}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            self._local.con = con
            self._opened.append(con)
        return con

    def close(self) -> None:
        for con in self._opened:
            try:
                con.close()
            except sqlite3.Error:
                pass
        self._opened.clear()
        self._local = threading.local()

    # -- ledger --------------------------------------------------------------
    def cite(self, *ids: str | None) -> None:
        for i in ids:
            if i:
                self.citations.add(str(i))

    def note(self, *values: Any) -> None:
        for v in values:
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, (int, float)):
                self.numbers.append(round(float(v), 2))

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.con.execute(sql, params).fetchall()
