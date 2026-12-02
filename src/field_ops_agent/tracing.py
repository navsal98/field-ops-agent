"""Lightweight tracing: one JSON line per agent run with every tool call and its timing.

At a client site, the first question after "is it right?" is "why did it say
that?". Each answer can be traced back to the exact tool calls that produced it.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class Span:
    tool: str
    args: dict[str, Any]
    ok: bool
    duration_ms: float
    error: str | None = None
    result_preview: str = ""


@dataclass
class Trace:
    question: str
    user: str
    role: str
    planner: str
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    spans: list[Span] = field(default_factory=list)
    answer: str = ""
    duration_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    _t0: float = field(default_factory=time.perf_counter, repr=False)

    def add(self, span: Span) -> None:
        self.spans.append(span)

    def finish(self, answer: str) -> None:
        self.answer = answer
        self.duration_ms = round((time.perf_counter() - self._t0) * 1000, 1)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_t0", None)
        return data

    def write(self, folder: str | Path) -> Path:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "traces.jsonl"
        with path.open("a") as fh:
            fh.write(json.dumps(self.to_dict(), default=str) + "\n")
        return path
