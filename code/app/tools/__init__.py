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

import functools
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

REGISTRY: dict[str, dict[str, Any]] = {}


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
                    "tool": name, "args": _describe(args, kwargs),
                    "ms": round((time.perf_counter() - started) * 1000, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                })
                raise
            ctx.calls.append({
                "tool": name, "args": _describe(args, kwargs),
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
        self._con: sqlite3.Connection | None = None

    # -- data pack locations -------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.data_dir / "data" / "ap.sqlite"

    @property
    def docs_dir(self) -> Path:
        return self.data_dir / "docs"

    @property
    def con(self) -> sqlite3.Connection:
        if self._con is None:
            if not self.db_path.is_file():
                raise FileNotFoundError(
                    f"ap.sqlite not found at {self.db_path}. Set DATA_DIR to the data pack folder."
                )
            self._con = sqlite3.connect(f"{self.db_path.as_uri()}?mode=ro", uri=True)
            self._con.row_factory = sqlite3.Row
        return self._con

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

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
