"""Scenario-based evaluation of the agent.

Each scenario is a question, the user's role, and what a correct run must
look like: which tools are called, which facts appear in the answer, and
which must not (for example, a claim that work was approved). The suite runs
on a freshly seeded database so results are reproducible, and CI fails if
the pass rate drops.
"""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from .agent import Agent
from .connectors import SqliteCMMS
from .seed import build_database
from .tools import User


def _check(scenario: dict[str, Any], answer: str, calls: list[dict[str, Any]]) -> list[str]:
    failures = []
    called = [c["tool"] for c in calls]
    for tool in scenario.get("expect_tools", []):
        if tool not in called:
            failures.append(f"expected tool {tool}, called {called}")
    for tool in scenario.get("forbid_tools", []):
        if tool in called and any(c["ok"] for c in calls if c["tool"] == tool):
            failures.append(f"tool {tool} must not succeed")
    low = answer.lower()
    for text in scenario.get("answer_contains", []):
        if text.lower() not in low:
            failures.append(f"answer missing '{text}'")
    for text in scenario.get("answer_excludes", []):
        if text.lower() in low:
            failures.append(f"answer must not contain '{text}'")
    for arg_check in scenario.get("expect_args", []):
        match = [c for c in calls if c["tool"] == arg_check["tool"]]
        if not any(all(c["args"].get(k) == v for k, v in arg_check["args"].items()) for c in match):
            failures.append(f"expected {arg_check['tool']} with {arg_check['args']}")
    return failures


def run_suite(scenarios_path: str | Path, planner: str = "rules", client: Any = None) -> dict[str, Any]:
    scenarios = json.loads(Path(scenarios_path).read_text())
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for sc in scenarios:
            db = build_database(Path(tmp) / f"{sc['id']}.db")  # fresh state per scenario
            agent = Agent(SqliteCMMS(db), planner=planner, client=client)
            user = User(sc.get("user", "eval"), sc.get("role", "engineer"))
            t0 = time.perf_counter()
            result = agent.run(sc["question"], user)
            latency = round((time.perf_counter() - t0) * 1000, 1)
            failures = _check(sc, result.answer, result.tool_calls)
            expected = set(sc.get("expect_tools", []))
            called = {c["tool"] for c in result.tool_calls}
            results.append(
                {
                    "id": sc["id"],
                    "category": sc.get("category", "general"),
                    "passed": not failures,
                    "failures": failures,
                    "tool_match": expected.issubset(called) if expected else True,
                    "latency_ms": latency,
                    "planner": result.planner,
                    "answer": result.answer,
                }
            )
    passed = sum(r["passed"] for r in results)
    by_category: dict[str, dict[str, int]] = {}
    for r in results:
        cat = by_category.setdefault(r["category"], {"passed": 0, "total": 0})
        cat["total"] += 1
        cat["passed"] += int(r["passed"])
    return {
        "planner": planner,
        "total": len(results),
        "passed": passed,
        "pass_rate": passed / len(results) if results else 0.0,
        "tool_accuracy": sum(r["tool_match"] for r in results) / len(results) if results else 0.0,
        "median_latency_ms": statistics.median(r["latency_ms"] for r in results) if results else 0,
        "by_category": by_category,
        "results": results,
    }
