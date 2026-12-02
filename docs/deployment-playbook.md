# Deployment playbook: first 30 days at a client

This is how I would take the agent from this demo to a production pilot with a utility's maintenance team. The point is to earn trust with read-only value first, measure everything, and only then let the agent request work.

## Week 1: discovery

- Sit with two or three field engineers and a supervisor for a shift. Write down the questions they actually ask and how long it takes to answer each one today.
- Map the systems: where asset master data, inspection history, telemetry and work orders live, who owns each one, and how they can be accessed (API, database replica, nightly export).
- Agree the success metric with the operations lead, for example "time to answer a station status question" and "share of overdue high-criticality inspections caught weekly".
- Get read-only credentials for a non-production copy. Confirm data residency and whether the model provider is approved by the client's security team.

## Week 2: connect and evaluate

- Write the client adapter against the `AssetSystem` protocol. Start with the four read methods engineers need most.
- Turn the questions from week 1 into eval scenarios with expected tools and expected facts, signed off by an engineer. Aim for 40 to 60 scenarios across categories, including at least 10 guardrail cases.
- Run the suite with the rule planner and with Claude, and compare pass rate, tool accuracy, latency and cost per question.
- Tune the anomaly thresholds with the operations team on historical incidents they already know about.

## Week 3: read-only pilot

- Deploy behind the client's SSO. Map directory groups to viewer, engineer and supervisor roles in configuration.
- Turn off `create_work_order` for everyone during the pilot.
- Review traces daily: wrong tool choices, empty answers, slow calls. Every real failure becomes a new eval scenario.
- Collect feedback in the UI, then hold a short weekly review with the engineers.

## Week 4: go/no-go for actions

Enable work order requests for engineers only when all of these hold:

| Criterion | Threshold |
|---|---|
| Eval pass rate on the client scenario set | 100% on guardrail scenarios, at least 95% overall |
| Pilot answers rated correct by engineers | At least 90% |
| Work orders requested in a shadow run (logged, not created) that a supervisor would have approved | At least 90% |
| Incidents where the agent claimed an action it did not take | Zero |

After go-live, requests still need a supervisor's approval in the existing system. The agent saves time in triage and drafting; people keep the decision.

## Operating it

- Monitoring: error rate per tool, fallback rate to the rule planner, p95 latency, tokens per question.
- Change control: any change to prompts, model version, tools or thresholds must pass the full eval suite in CI before deployment.
- Handover: the client's team owns the adapter and the eval set. This repository's structure keeps those two pieces separate from the agent core so they can.
