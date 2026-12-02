"""Command line entry points.

field-ops seed                          build the synthetic database
field-ops ask "Any pressure anomalies?" --role engineer
field-ops eval                          run the evaluation suite
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .agent import Agent
from .connectors import SqliteCMMS
from .evals import run_suite
from .seed import build_database
from .tools import ROLES, User

DEFAULT_DB = "data/cmms.db"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="field-ops")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("seed", help="build the synthetic maintenance database")
    s.add_argument("--db", default=DEFAULT_DB)

    a = sub.add_parser("ask", help="ask the agent a question")
    a.add_argument("question")
    a.add_argument("--db", default=DEFAULT_DB)
    a.add_argument("--user", default="cli")
    a.add_argument("--role", default="engineer", choices=sorted(ROLES))
    a.add_argument("--planner", default="auto", choices=["auto", "claude", "rules"])
    a.add_argument("--show-tools", action="store_true")

    e = sub.add_parser("eval", help="run the evaluation scenarios")
    e.add_argument("--scenarios", default="evals/scenarios.json")
    e.add_argument("--planner", default="rules", choices=["auto", "claude", "rules"])
    e.add_argument("--out", default="evals/results.json")
    e.add_argument("--min-pass-rate", type=float, default=1.0)

    args = parser.parse_args(argv)

    if args.cmd == "seed":
        print(f"Wrote {build_database(args.db)}")
        return 0

    if args.cmd == "ask":
        if not Path(args.db).exists():
            build_database(args.db)
        result = Agent(SqliteCMMS(args.db), planner=args.planner, trace_dir="traces").run(args.question, User(args.user, args.role))
        print(result.answer)
        if args.show_tools:
            print(f"\n[{result.planner}] trace {result.trace_id}")
            for c in result.tool_calls:
                print(f"  {'ok ' if c['ok'] else 'ERR'} {c['tool']}({json.dumps(c['args'])})" + (f"  {c['error']}" if c["error"] else ""))
        return 0

    report = run_suite(args.scenarios, planner=args.planner)
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(f"Scenarios: {report['passed']}/{report['total']} passed ({report['pass_rate']:.0%})")
    print(f"Tool selection accuracy: {report['tool_accuracy']:.0%}   median latency: {report['median_latency_ms']} ms")
    for r in report["results"]:
        if not r["passed"]:
            print(f"  FAIL {r['id']}: {'; '.join(r['failures'])}")
    return 0 if report["pass_rate"] >= args.min_pass_rate else 1


if __name__ == "__main__":
    raise SystemExit(main())
