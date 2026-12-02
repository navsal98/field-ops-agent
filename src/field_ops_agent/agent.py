"""The agent: turns a field engineer's question into tool calls and a grounded answer.

Two planners share the same tools, guardrails and tracing:

* ClaudePlanner uses the Anthropic Messages API with tool use, so it handles
  open-ended questions and chains tools on its own.
* RulePlanner routes common intents with patterns. It needs no API key, is
  fully deterministic and is what the tests and CI evals run against. At a
  client it is also the fallback when the model is unavailable.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .connectors import AssetSystem
from .tools import Tool, ToolError, User, build_tools, execute
from .tracing import Span, Trace

DEFAULT_MODEL = os.environ.get("FIELD_OPS_MODEL", "claude-sonnet-5-5")
MAX_STEPS = 8

SYSTEM_PROMPT = """You are a maintenance assistant for a gas transmission network operator.
You answer field engineers' questions using only the tools provided.

Rules:
- Ground every statement in tool results. Quote asset, station and work order IDs exactly.
- If the tools do not return the information, say so. Never guess readings, dates or IDs.
- You may request a work order with create_work_order, but it is only a request: it stays
  pending_approval until a supervisor approves it. Never say work has been approved or scheduled.
- Choose priority P1 only for safety or supply risk (leaks, sustained pressure loss), P2 for defects,
  P3 for routine work.
- Keep answers short: a one-line summary, then the key items as a short list, then a next step."""


@dataclass
class AgentResult:
    answer: str
    planner: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    trace_id: str = ""


class _Runner:
    """Executes tool calls for a planner and records them on the trace."""

    def __init__(self, tools: dict[str, Tool], user: User, trace: Trace) -> None:
        self.tools, self.user, self.trace = tools, user, trace
        self.calls: list[dict[str, Any]] = []

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        args = {k: v for k, v in args.items() if v not in (None, "")}
        t0 = time.perf_counter()
        try:
            result = execute(self.tools, name, args, self.user)
            ok, error = True, None
        except ToolError as exc:
            result, ok, error = {"error": str(exc)}, False, str(exc)
        duration = round((time.perf_counter() - t0) * 1000, 2)
        preview = json.dumps(result, default=str)[:300]
        self.trace.add(Span(name, args, ok, duration, error, preview))
        self.calls.append({"tool": name, "args": args, "ok": ok, "error": error})
        return result


# ---------------------------------------------------------------------------
# Rule-based planner
# ---------------------------------------------------------------------------

ASSET_RE = re.compile(r"\b([VRMCF]-\d{4})\b", re.IGNORECASE)
STATION_RE = re.compile(r"\b(?:station\s+)?(S-\d{2})\b", re.IGNORECASE)
SEGMENT_RE = re.compile(r"\b(?:SEG-(\d{2})|segment\s+(\d{1,2}))\b", re.IGNORECASE)


def _segment(text: str) -> str | None:
    m = SEGMENT_RE.search(text)
    if not m:
        return None
    return f"SEG-{int(m.group(1) or m.group(2)):02d}"


def _priority(text: str) -> str:
    t = text.lower()
    if re.search(r"leak|gas smell|urgent|emergency|safety|pressure loss|loss of pressure", t):
        return "P1"
    if re.search(r"defect|fault|unstable|fail|hunting|corrosion|damage", t):
        return "P2"
    return "P3"


def _fmt_overdue(rows: list[dict[str, Any]], limit: int = 8) -> str:
    lines = [
        f"- {r['asset_id']} ({r['asset_type']}, {r['criticality']} criticality) at {r['station_id']}: "
        f"{r['days_overdue']} days overdue, last inspected {r['last_inspected']}"
        for r in rows[:limit]
    ]
    if len(rows) > limit:
        lines.append(f"- ...and {len(rows) - limit} more")
    return "\n".join(lines)


def _fmt_anomaly(r: dict[str, Any]) -> str:
    if r["status"] == "sustained_shift":
        return (
            f"- {r['station_id']}: sustained shift. Latest {r['latest_bar']} bar vs baseline {r['baseline_bar']} bar, "
            f"starting {r['first_outlier_at']}"
        )
    if r["status"] == "transient_spike":
        return f"- {r['station_id']}: short spike of up to {r['max_deviation_bar']} bar from baseline at {r['first_outlier_at']}, now back to normal"
    if r["status"] == "insufficient_data":
        return f"- {r['station_id']}: not enough readings in the window"
    return f"- {r['station_id']}: normal (baseline {r['baseline_bar']} bar, latest {r['latest_bar']} bar)"


class RulePlanner:
    name = "rules"

    def run(self, question: str, runner: _Runner) -> str:
        q = question.strip()
        ql = q.lower()
        asset = (ASSET_RE.search(q).group(1).upper()) if ASSET_RE.search(q) else None
        station = (STATION_RE.search(q).group(1).upper()) if STATION_RE.search(q) else None
        segment = _segment(q)

        if re.search(r"\b(raise|create|open|log|submit|request)\b.{0,30}\bwork order\b", ql):
            if not asset:
                return "Which asset should the work order be for? Give the asset ID, for example R-0007."
            summary = q.split(":", 1)[1].strip() if ":" in q else q
            res = runner.call("create_work_order", {"asset_id": asset, "priority": _priority(q), "summary": summary})
            if "error" in res:
                return f"I could not create the work order: {res['error']}"
            wo = res["work_order"]
            return (
                f"Requested work order {wo['work_order_id']} for {asset} at priority {wo['priority']}.\n"
                f"Status: pending_approval. A supervisor needs to approve it before work starts."
            )

        if re.search(r"pressure|anomal|spike|drop|sensor|reading", ql):
            res = runner.call("detect_pressure_anomalies", {"station_id": station, "hours": 72})
            if "error" in res:
                return f"I could not check pressure: {res['error']}"
            if not res["results"]:
                return f"No pressure anomalies in the last {res['window_hours']} hours across {res['stations_checked']} stations."
            flagged = [r for r in res["results"] if r["status"] in ("sustained_shift", "transient_spike")]
            head = (
                f"{len(flagged)} station(s) with abnormal outlet pressure in the last {res['window_hours']} hours:"
                if flagged
                else f"Outlet pressure at {station} looks normal over the last {res['window_hours']} hours:"
            )
            body = "\n".join(_fmt_anomaly(r) for r in res["results"])
            tail = ""
            if any(r["status"] == "sustained_shift" for r in res["results"]):
                tail = "\nNext step: check the regulators at the affected station; a sustained drop usually points to a regulator fault."
            return f"{head}\n{body}{tail}"

        if re.search(r"overdue|due for (an )?inspection|missed inspection|behind on inspection", ql):
            res = runner.call("overdue_inspections", {"segment_id": segment, "station_id": station})
            if "error" in res:
                return f"I could not check inspections: {res['error']}"
            scope = station or segment or "the network"
            if not res["count"]:
                return f"No overdue inspections in {scope}."
            high = sum(1 for r in res["overdue"] if r["criticality"] == "high")
            return f"{res['count']} assets in {scope} are overdue for inspection ({high} high criticality in the list below):\n{_fmt_overdue(res['overdue'])}"

        if asset:
            res = runner.call("get_asset", {"asset_id": asset})
            if "error" in res:
                return res["error"]
            a, hist = res["asset"], res["recent_inspections"]
            last = hist[0] if hist else None
            desc = a["description"][0].lower() + a["description"][1:]
            intro = (
                f"{a['asset_id']} is a {desc} ({a['criticality']} criticality, installed {a['install_year']}, "
                f"inspected every {a['inspection_interval_days']} days)."
            )
            lines = [intro]
            if last:
                lines.append(f"Last inspection {last['inspected_on']}: {last['result'].replace('_', ' ')} ({last['notes']}).")
            defects = [h for h in hist if h["result"] != "pass"]
            if defects:
                lines.append(f"{len(defects)} of the last {len(hist)} inspections found defects.")
            return "\n".join(lines)

        if re.search(r"work orders?", ql):
            status = "pending_approval" if "pending" in ql else None
            res = runner.call("list_work_orders", {"status": status})
            orders = res.get("work_orders", [])
            if not orders:
                return "There are no work orders" + (" pending approval." if status else ".")
            return "Work orders:\n" + "\n".join(
                f"- {w['work_order_id']} {w['asset_id']} {w['priority']} {w['status']}: {w['summary'][:80]}" for w in orders
            )

        if station:
            assets = runner.call("search_assets", {"station_id": station})
            overdue = runner.call("overdue_inspections", {"station_id": station})
            pressure = runner.call("detect_pressure_anomalies", {"station_id": station, "hours": 72})
            if "error" in assets:
                return assets["error"]
            p = pressure["results"][0] if pressure.get("results") else None
            lines = [f"{station}: {assets['count']} assets, {overdue.get('count', 0)} overdue for inspection."]
            if p:
                lines.append("Pressure: " + _fmt_anomaly(p).split(": ", 1)[1])
            for reg in [a for a in assets["assets"] if a["asset_type"] == "regulator"]:
                detail = runner.call("get_asset", {"asset_id": reg["asset_id"]})
                last = (detail.get("recent_inspections") or [None])[0]
                if last and last["result"] == "major_defect":
                    lines.append(f"Recent major defect: {reg['asset_id']} on {last['inspected_on']} ({last['notes']}).")
            if overdue.get("count"):
                lines.append(_fmt_overdue(overdue["overdue"], limit=5))
            return "\n".join(lines)

        if re.search(r"\bstations?\b", ql):
            res = runner.call("list_stations", {})
            return f"{len(res['stations'])} stations: " + ", ".join(s["station_id"] for s in res["stations"])

        return (
            "I can help with overdue inspections, pressure anomalies, asset history, station status and work order requests. "
            "Try: 'Which assets in segment 2 are overdue?' or 'Any pressure anomalies at S-23?'"
        )


# ---------------------------------------------------------------------------
# Claude planner
# ---------------------------------------------------------------------------


class ClaudePlanner:
    name = "claude"

    def __init__(self, model: str = DEFAULT_MODEL, client: Any = None) -> None:
        self.model = model
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client = client

    def run(self, question: str, runner: _Runner) -> str:
        allowed = [t.spec() for t in runner.tools.values() if runner.user.can(t.required_role)]
        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        for _ in range(MAX_STEPS):
            response = self.client.messages.create(
                model=self.model, max_tokens=1200, system=SYSTEM_PROMPT, tools=allowed, messages=list(messages)
            )
            usage = getattr(response, "usage", None)
            if usage:
                runner.trace.input_tokens += getattr(usage, "input_tokens", 0) or 0
                runner.trace.output_tokens += getattr(usage, "output_tokens", 0) or 0
            messages.append({"role": "assistant", "content": response.content})
            tool_uses = [b for b in response.content if getattr(b, "type", "") == "tool_use"]
            if response.stop_reason != "tool_use" or not tool_uses:
                return "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", "") == "text").strip()
            results = []
            for block in tool_uses:
                result = runner.call(block.name, dict(block.input or {}))
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result, default=str)[:12000],
                        "is_error": "error" in result,
                    }
                )
            messages.append({"role": "user", "content": results})
        return "I stopped after the maximum number of steps without a final answer. Please narrow the question."


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class Agent:
    def __init__(self, system: AssetSystem, planner: str = "auto", trace_dir: str | None = None, client: Any = None) -> None:
        self.system = system
        self.tools = build_tools(system)
        self.trace_dir = trace_dir
        self.planner_choice = planner
        self._client = client

    def _planner(self):
        use_claude = self.planner_choice == "claude" or (
            self.planner_choice == "auto" and (self._client is not None or os.environ.get("ANTHROPIC_API_KEY"))
        )
        if use_claude:
            try:
                return ClaudePlanner(client=self._client)
            except Exception:  # noqa: BLE001  missing package or credentials
                return RulePlanner()
        return RulePlanner()

    def run(self, question: str, user: User) -> AgentResult:
        planner = self._planner()
        trace = Trace(question=question, user=user.name, role=user.role, planner=planner.name)
        runner = _Runner(self.tools, user, trace)
        try:
            answer = planner.run(question, runner)
        except Exception as exc:
            if planner.name == "rules":
                raise
            trace.planner = "rules (fallback)"
            trace.add(Span("planner_error", {}, False, 0.0, f"{type(exc).__name__}: {exc}"))
            answer = RulePlanner().run(question, runner)
        trace.finish(answer)
        if self.trace_dir:
            trace.write(self.trace_dir)
        return AgentResult(answer=answer, planner=trace.planner, tool_calls=runner.calls, trace_id=trace.trace_id)
