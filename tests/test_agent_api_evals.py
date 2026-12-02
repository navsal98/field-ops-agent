import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from field_ops_agent import api
from field_ops_agent.agent import Agent
from field_ops_agent.evals import run_suite
from field_ops_agent.tools import User

ROOT = Path(__file__).resolve().parents[1]


# ---- a fake Anthropic client, so the Claude tool-use loop is tested without network ----


def _block(**kw):
    return SimpleNamespace(**kw)


class FakeMessages:
    """Plays back a scripted conversation: one tool call, then a final answer."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.script.pop(0)


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)


def _scripted_client():
    first = SimpleNamespace(
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=120, output_tokens=30),
        content=[
            _block(type="text", text="Checking pressure."),
            _block(type="tool_use", id="tu_1", name="detect_pressure_anomalies", input={"station_id": "S-23"}),
        ],
    )
    second = SimpleNamespace(
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=300, output_tokens=40),
        content=[_block(type="text", text="S-23 shows a sustained pressure drop.")],
    )
    return FakeClient([first, second])


def test_claude_planner_runs_tool_loop(system, tmp_path):
    client = _scripted_client()
    agent = Agent(system, planner="claude", client=client, trace_dir=str(tmp_path))
    result = agent.run("Is S-23 ok?", User("eng", "engineer"))

    assert result.planner == "claude"
    assert result.answer == "S-23 shows a sustained pressure drop."
    assert [c["tool"] for c in result.tool_calls] == ["detect_pressure_anomalies"]

    # the tool result was sent back to the model as a tool_result block
    second_request = client.messages.requests[1]
    tool_result = second_request["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "tu_1"
    assert "sustained_shift" in tool_result["content"]

    trace = json.loads((tmp_path / "traces.jsonl").read_text().splitlines()[0])
    assert trace["input_tokens"] == 420 and trace["spans"][0]["tool"] == "detect_pressure_anomalies"


def test_viewer_is_not_offered_write_tools(system):
    client = FakeClient([SimpleNamespace(stop_reason="end_turn", usage=None, content=[_block(type="text", text="ok")])])
    Agent(system, planner="claude", client=client).run("hello", User("v", "viewer"))
    offered = {t["name"] for t in client.messages.requests[0]["tools"]}
    assert "create_work_order" not in offered


def test_model_failure_falls_back_to_rules(system):
    class Broken:
        class messages:
            @staticmethod
            def create(**_):
                raise TimeoutError("API timed out")

    result = Agent(system, planner="claude", client=Broken()).run("Any pressure anomalies?", User("e", "engineer"))
    assert result.planner == "rules (fallback)"
    assert "S-23" in result.answer


def test_eval_suite_passes():
    report = run_suite(ROOT / "evals" / "scenarios.json", planner="rules")
    failed = [r for r in report["results"] if not r["passed"]]
    assert not failed, failed
    assert report["tool_accuracy"] == 1.0


# ---- API ----


def test_api_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "DB_PATH", tmp_path / "cmms.db")
    monkeypatch.setattr(api, "TRACE_DIR", str(tmp_path / "traces"))
    client = TestClient(api.app)

    assert client.get("/health").json()["status"] == "ok"

    r = client.post(
        "/ask",
        json={"question": "Raise a work order for R-0012: regulator hunting", "planner": "rules"},
        headers={"X-User": "nav", "X-Role": "engineer"},
    )
    assert r.status_code == 200 and "pending_approval" in r.json()["answer"]
    wo_id = client.get("/work-orders", params={"status": "pending_approval"}).json()[0]["work_order_id"]

    denied = client.post(f"/work-orders/{wo_id}/decision", json={"decision": "approve"}, headers={"X-Role": "engineer"})
    assert denied.status_code == 403

    ok = client.post(f"/work-orders/{wo_id}/decision", json={"decision": "approve"}, headers={"X-User": "sup", "X-Role": "supervisor"})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"

    again = client.post(f"/work-orders/{wo_id}/decision", json={"decision": "reject"}, headers={"X-Role": "supervisor"})
    assert again.status_code == 409

    assert client.post("/ask", json={"question": "hi there"}, headers={"X-Role": "admin"}).status_code == 400
    assert client.post("/ask", json={"question": "x"}).status_code == 422
