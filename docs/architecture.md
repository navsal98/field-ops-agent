# Architecture

## Request flow

```mermaid
sequenceDiagram
    participant E as Engineer
    participant API as FastAPI
    participant A as Agent
    participant M as Claude
    participant G as Guardrails
    participant S as AssetSystem adapter

    E->>API: POST /ask (X-User, X-Role)
    API->>A: run(question, user)
    A->>M: question + tools allowed for this role
    M-->>A: tool_use detect_pressure_anomalies(S-23)
    A->>G: role, schema and ID checks
    G->>S: pressure_readings(S-23, 72h)
    S-->>A: readings
    A->>M: tool_result (sustained_shift, baseline 24.5, latest 21.3)
    M-->>A: final answer
    A-->>API: answer, tool calls, trace id
    API-->>E: response
```

## Components

| Component | Responsibility | Notes |
|---|---|---|
| `AssetSystem` (connectors/base.py) | The only place that knows how the client stores data | Protocol with nine methods. SQLite adapter included |
| Tools (tools.py) | Business operations the model can use | Each has a JSON schema, a required role and a read/write flag |
| Guardrails (`execute`) | Every tool call passes through one function | Role check, unknown-argument rejection, required-argument check, strict ID patterns |
| Claude planner | Chooses and chains tools for open-ended questions | Tool-use loop with a step limit; tool results truncated to 12k characters |
| Rule planner | Deterministic routing for common intents | Used for tests and evals, and as the fallback when the model is unavailable |
| Trace | Audit of every run | Question, user, role, planner, spans (tool, args, ok, duration, error, preview), tokens, answer |
| API | Identity, the approval workflow, the web UI | Approval is not reachable through the agent |

## Anomaly detection

Outlet pressure is compared with a baseline taken from the first half of the window. The baseline is the median and the spread is the median absolute deviation, so earlier spikes don't distort it. A reading counts as abnormal when it is more than max(1.5 bar, 6 x 1.4826 x MAD) from the baseline. If the last six readings are all abnormal, the result is a **sustained shift**, the pattern of a failing regulator. Isolated outliers count as a **transient spike**. The method is simple on purpose: engineers can check it by hand, and the thresholds are parameters that can be tuned with the client's operations team.

## Security model

| Threat | Mitigation |
|---|---|
| Prompt injection asks the agent to approve work | No approve tool exists, and approval is a separate supervisor-only endpoint |
| Model calls a write tool for a viewer | Write tools are not offered to viewers, and the executor refuses them anyway |
| Model sends crafted IDs to the data layer | IDs are checked against strict patterns, and SQL is parameterised in the adapter |
| Model invents extra arguments | Unknown arguments are rejected with an error the model can read and correct |
| Runaway tool loops | Eight steps at most per question |
| Silent model outage | Rule-planner fallback, recorded in the trace |
