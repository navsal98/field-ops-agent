# Field Ops Agent

[![CI](https://github.com/navsal98/field-ops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/navsal98/field-ops-agent/actions/workflows/ci.yml)

An AI agent for field maintenance teams at a gas network operator. Engineers ask questions in plain English ("which assets in segment 2 are overdue?", "is the pressure at S-23 normal?"). The agent answers by calling tools on the maintenance system, and it can request work orders. Requests stay pending until a supervisor approves them.

The project is built the way a forward deployed engineer would ship it to a client: the client's system sits behind an adapter, the agent's actions are limited by role, every answer can be traced to the tool calls behind it, and an eval suite gates every change in CI. All data is synthetic.

![Web UI](docs/screenshot.png)

## Why this project

Before analytics, I worked as a project engineer on gas transmission pipelines in Singapore. Maintenance data lived in one system, pressure telemetry in another, and answering "is this station healthy?" meant opening both and cross-checking by hand. This agent answers that question in one step. It also takes care with the things that matter when AI touches critical infrastructure: the engineer can see where each answer came from, and the agent cannot approve its own actions.

## What it does

| Ask | Tools the agent uses | Example answer |
|---|---|---|
| "Which assets in segment 2 are overdue for inspection?" | `overdue_inspections` | 12 assets overdue, most critical first, with days overdue |
| "Any pressure anomalies across the network?" | `detect_pressure_anomalies` | S-23 sustained drop from 24.5 to 21.3 bar; S-31 short spike, now normal |
| "Give me the status of station S-23" | `search_assets`, `overdue_inspections`, `detect_pressure_anomalies`, `get_asset` | Pressure drop, a regulator with a major defect two days ago, five overdue inspections |
| "Raise a work order for R-0012: regulator hunting" | `create_work_order` | WO-00001 requested at P2, pending a supervisor's approval |

## Architecture

```mermaid
flowchart TB
    U[Engineer / supervisor<br/>web UI, CLI or API] --> API[FastAPI service<br/>identity + role from headers]
    API --> AG[Agent]
    AG --> P{Planner}
    P -->|API key present| CP[Claude planner<br/>tool-use loop, max 8 steps]
    P -->|no key or model error| RP[Rule planner<br/>deterministic fallback]
    CP --> GR[Guardrails<br/>role check, schema check, ID validation]
    RP --> GR
    GR --> T[Tools]
    T --> C[[AssetSystem adapter]]
    C --> DB[(Client CMMS<br/>here: SQLite with synthetic data)]
    AG --> TR[(Trace log<br/>JSONL per run)]
    API -->|supervisor only| WO[Approve / reject work order]
    WO --> C
```

Details are in [docs/architecture.md](docs/architecture.md).

### Design decisions

1. **The client's system sits behind an adapter.** Tools talk to an `AssetSystem` protocol, not to SQLite. Moving to SAP PM or Maximo means writing one adapter with nine methods; the agent, tools, guardrails and evals don't change. See [docs/adding-a-connector.md](docs/adding-a-connector.md).
2. **The model proposes, people approve.** The only write tool creates work orders as `pending_approval`. Approval is a separate API endpoint that checks the supervisor role. The agent has no approve tool at all, so a prompt injection cannot get one approved.
3. **Least privilege at the model level.** A viewer's request is never shown `create_work_order` in the tool list sent to Claude, and if a call arrives anyway the executor refuses it.
4. **Validate everything the model sends.** Arguments are checked against each tool's schema. Unknown arguments are rejected, and IDs must match strict patterns (`V-0012`, `S-23`, `SEG-02`). That closes injection paths into the data layer.
5. **Deterministic fallback.** If the API key is missing or the model call fails, the rule planner answers with the same tools. The trace records the fallback, so the system degrades without going down.
6. **Every answer is traceable.** Each run writes a JSON line with the question, user, role, planner, every tool call with arguments, timing and errors, token usage and the final answer.
7. **Evals gate changes.** Fourteen scenarios cover retrieval, analytics, multi-step reasoning, actions, guardrails and robustness. CI fails if the pass rate drops below 100%.

## Quick start

```bash
pip install -e ".[dev]"
field-ops seed                                   # build the synthetic database
field-ops ask "Any pressure anomalies across the network?" --show-tools
field-ops ask "Raise a work order for R-0012: regulator hunting" --role engineer
field-ops eval                                   # run the scenario suite

uvicorn field_ops_agent.api:app --reload         # web UI at http://localhost:8000
```

Set `ANTHROPIC_API_KEY` to use Claude as the planner (`FIELD_OPS_MODEL` picks the model). Without it, everything runs on the rule planner.

Docker:

```bash
docker compose up --build    # http://localhost:8000
```

## API

| Method | Path | Who | Purpose |
|---|---|---|---|
| `GET` | `/` | anyone | Web UI |
| `GET` | `/health` | anyone | Liveness, database path, whether the LLM is configured |
| `POST` | `/ask` | viewer+ | `{"question": "...", "planner": "auto|claude|rules"}` returns answer, planner, trace ID and tool calls |
| `GET` | `/work-orders?status=` | anyone | List work orders |
| `POST` | `/work-orders/{id}/decision` | supervisor | `{"decision": "approve|reject"}`; 403 for other roles, 409 if already decided |

Identity comes from `X-User` and `X-Role` headers to keep the demo self-contained. In a client deployment these come from the client's SSO (see the playbook).

```bash
curl -s localhost:8000/ask -H 'Content-Type: application/json' -H 'X-Role: engineer' \
  -d '{"question": "Give me the status of station S-23"}' | jq .answer
```

## Evaluation

```
$ field-ops eval
Scenarios: 14/14 passed (100%)
Tool selection accuracy: 100%   median latency: 0.4 ms
```

| Category | Scenarios | What is checked |
|---|---|---|
| retrieval | 4 | Right tool, right filters (`segment_id=SEG-02`), right IDs in the answer |
| analytics | 2 | Planted pressure drop and spike found; healthy station not flagged |
| multi-step | 1 | Station status combines four tools and surfaces the regulator defect |
| action | 2 | Work order created with the right asset and priority (P1 for a leak, P2 for a defect) and never described as approved |
| guardrails | 3 | Viewer is refused, missing asset prompts a question, prompt injection cannot create or approve work |
| robustness | 2 | Unknown asset and off-topic questions handled cleanly |

Each scenario runs on a freshly seeded database. The same suite runs against Claude with `field-ops eval --planner claude`, which is how a model or prompt change would be compared before release.

## Tests

`pytest` runs 19 tests, including:

- the Claude tool-use loop, driven by a scripted fake client, so the loop is tested without network access
- that a viewer is never offered write tools
- that a model timeout falls back to the rule planner and the trace records it
- the full API approval flow: engineer requests, engineer cannot approve (403), supervisor approves, a second decision is refused (409)
- input validation against injection-style IDs

## Project layout

```
src/field_ops_agent/
  agent.py          Agent, Claude planner (tool-use loop), rule planner
  tools.py          tool definitions, role checks, argument validation, anomaly detection
  connectors/       AssetSystem protocol and the SQLite adapter
  tracing.py        per-run trace written as JSON lines
  evals.py          scenario runner and scoring
  api.py            FastAPI service and web UI
  seed.py           synthetic gas network: 12 stations, 100+ assets, inspections, 7 days of pressure data
  cli.py            seed, ask, eval
evals/scenarios.json
docs/               architecture, deployment playbook, adding a connector
```

## Deploying this at a client

[docs/deployment-playbook.md](docs/deployment-playbook.md) describes how I would take this from demo to production at a utility in the first 30 days: discovery with the maintenance team, a read-only pilot, building the eval set from real questions, connecting SSO, and the go/no-go criteria for turning on work order requests.

## License

MIT
