import pytest

from field_ops_agent.tools import ToolError, User, build_tools, execute, find_anomalies

ENGINEER = User("eng", "engineer")
VIEWER = User("view", "viewer")


def test_seed_is_reproducible(tmp_path):
    from field_ops_agent.connectors import SqliteCMMS
    from field_ops_agent.seed import build_database

    a = SqliteCMMS(build_database(tmp_path / "a.db")).search_assets()
    b = SqliteCMMS(build_database(tmp_path / "b.db")).search_assets()
    assert a == b and len(a) > 50


def test_overdue_is_sorted_by_criticality_then_days(system):
    rows = system.overdue_inspections()
    rank = {"high": 0, "medium": 1, "low": 2}
    keys = [(rank[r["criticality"]], -r["days_overdue"]) for r in rows]
    assert keys == sorted(keys)
    assert all(r["days_overdue"] > 0 for r in rows)


def test_overdue_filters(system):
    seg = system.overdue_inspections(segment_id="SEG-02")
    assert seg and {r["segment_id"] for r in seg} == {"SEG-02"}
    st = system.overdue_inspections(station_id="S-23")
    assert {r["station_id"] for r in st} == {"S-23"}


def test_anomaly_detection_on_planted_patterns(system):
    assert find_anomalies(system.pressure_readings("S-23", 72))["status"] == "sustained_shift"
    assert find_anomalies(system.pressure_readings("S-31", 72))["status"] == "transient_spike"
    assert find_anomalies(system.pressure_readings("S-11", 72))["status"] == "normal"


def test_anomaly_needs_enough_data():
    assert find_anomalies([{"read_at": "x", "outlet_pressure_bar": 25.0}])["status"] == "insufficient_data"


def test_network_scan_returns_only_abnormal_stations(system):
    res = execute(build_tools(system), "detect_pressure_anomalies", {}, VIEWER)
    assert {r["station_id"] for r in res["results"]} == {"S-23", "S-31"}


@pytest.mark.parametrize(
    "args",
    [
        {"asset_id": "DROP TABLE assets"},
        {"asset_id": "V-12"},
        {"asset_id": "X-0001"},
    ],
)
def test_invalid_ids_are_rejected(system, args):
    with pytest.raises(ToolError, match="Invalid asset_id"):
        execute(build_tools(system), "get_asset", args, VIEWER)


def test_unknown_and_missing_arguments(system):
    tools = build_tools(system)
    with pytest.raises(ToolError, match="Unexpected arguments"):
        execute(tools, "get_asset", {"asset_id": "V-0001", "sql": "1=1"}, VIEWER)
    with pytest.raises(ToolError, match="Missing arguments"):
        execute(tools, "get_asset", {}, VIEWER)
    with pytest.raises(ToolError, match="Unknown tool"):
        execute(tools, "approve_work_order", {}, ENGINEER)


def test_viewer_cannot_create_work_orders(system):
    with pytest.raises(ToolError, match="Permission denied"):
        execute(build_tools(system), "create_work_order", {"asset_id": "V-0001", "priority": "P1", "summary": "gland leak found"}, VIEWER)
    assert system.list_work_orders() == []


def test_work_orders_are_always_pending(system):
    res = execute(
        build_tools(system), "create_work_order", {"asset_id": "V-0001", "priority": "P1", "summary": "gland leak found"}, ENGINEER
    )
    assert res["work_order"]["status"] == "pending_approval"
    assert res["work_order"]["requested_by"] == "eng"


def test_work_order_validation(system):
    tools = build_tools(system)
    with pytest.raises(ToolError, match="priority"):
        execute(tools, "create_work_order", {"asset_id": "V-0001", "priority": "urgent", "summary": "gland leak found"}, ENGINEER)
    with pytest.raises(ToolError, match="at least 10"):
        execute(tools, "create_work_order", {"asset_id": "V-0001", "priority": "P2", "summary": "leak"}, ENGINEER)
    with pytest.raises(ToolError, match="Unknown asset"):
        execute(tools, "create_work_order", {"asset_id": "V-9999", "priority": "P2", "summary": "gland leak found"}, ENGINEER)


def test_decide_work_order_once(system):
    wo = system.create_work_order("V-0001", "P2", "Paint damage on valve body", "eng")
    done = system.decide_work_order(wo["work_order_id"], "approve", "sup")
    assert done["status"] == "approved" and done["approved_by"] == "sup"
    with pytest.raises(ValueError, match="already approved"):
        system.decide_work_order(wo["work_order_id"], "reject", "sup")
