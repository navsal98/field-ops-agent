"""Tools the agent can call, with input validation and role-based guardrails.

Read tools answer questions. The single write tool, `create_work_order`, can
only *request* work: every work order lands as `pending_approval`, and only a
supervisor can approve it through the API. The agent itself can never approve.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .connectors import AssetSystem, NotFoundError

ROLES = {"viewer": 0, "engineer": 1, "supervisor": 2}

ID_PATTERNS = {
    "asset_id": re.compile(r"^[VRMCF]-\d{4}$"),
    "station_id": re.compile(r"^S-\d{2}$"),
    "segment_id": re.compile(r"^SEG-\d{2}$"),
}
ASSET_TYPES = {"valve", "regulator", "meter", "cp_post", "filter"}
PRIORITIES = {"P1", "P2", "P3"}


class ToolError(Exception):
    """A tool call that was refused or failed; the message is safe to show the model."""


@dataclass(frozen=True)
class User:
    name: str
    role: str = "viewer"

    def can(self, required: str) -> bool:
        return ROLES.get(self.role, -1) >= ROLES[required]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    required_role: str
    writes: bool
    run: Callable[..., Any]

    def spec(self) -> dict[str, Any]:
        """Tool definition in the format the Anthropic Messages API expects."""
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


def _validate_ids(args: dict[str, Any]) -> None:
    for key, pattern in ID_PATTERNS.items():
        value = args.get(key)
        if value is not None and not pattern.match(str(value)):
            raise ToolError(f"Invalid {key} '{value}'. Expected a format like {pattern.pattern}")
    if args.get("asset_type") and args["asset_type"] not in ASSET_TYPES:
        raise ToolError(f"asset_type must be one of {sorted(ASSET_TYPES)}")
    if args.get("priority") and args["priority"] not in PRIORITIES:
        raise ToolError("priority must be P1, P2 or P3")


def find_anomalies(readings: list[dict[str, Any]], threshold_bar: float = 1.5) -> dict[str, Any]:
    """Robust anomaly check on outlet pressure using the median and MAD.

    Returns individual outliers plus whether the most recent readings show a
    sustained shift (the pattern of a failing regulator) or a short spike.
    """
    values = [r["outlet_pressure_bar"] for r in readings]
    if len(values) < 12:
        return {"status": "insufficient_data", "points": len(values)}
    baseline = statistics.median(values[: len(values) // 2])
    mad = statistics.median(abs(v - baseline) for v in values[: len(values) // 2]) or 0.05
    limit = max(threshold_bar, 6 * 1.4826 * mad)
    outliers = [r for r in readings if abs(r["outlet_pressure_bar"] - baseline) > limit]
    recent = values[-6:]
    sustained = all(abs(v - baseline) > limit for v in recent)
    if sustained:
        status = "sustained_shift"
    elif outliers:
        status = "transient_spike"
    else:
        status = "normal"
    return {
        "status": status,
        "baseline_bar": round(baseline, 2),
        "limit_bar": round(limit, 2),
        "latest_bar": values[-1],
        "outlier_count": len(outliers),
        "first_outlier_at": outliers[0]["read_at"] if outliers else None,
        "max_deviation_bar": round(max((abs(v - baseline) for v in values), default=0), 2),
    }


def build_tools(system: AssetSystem) -> dict[str, Tool]:
    def get_asset(asset_id: str) -> dict[str, Any]:
        asset = system.get_asset(asset_id)
        if not asset:
            raise ToolError(f"No asset with id {asset_id}")
        return {"asset": asset, "recent_inspections": system.maintenance_history(asset_id, limit=5)}

    def search_assets(station_id=None, asset_type=None, criticality=None) -> dict[str, Any]:
        rows = system.search_assets(station_id, asset_type, criticality)
        return {"count": len(rows), "assets": rows[:25], "truncated": len(rows) > 25}

    def overdue_inspections(segment_id=None, station_id=None) -> dict[str, Any]:
        rows = system.overdue_inspections(segment_id, station_id)
        return {"count": len(rows), "overdue": rows[:20], "truncated": len(rows) > 20}

    def detect_pressure_anomalies(station_id=None, hours: int = 72) -> dict[str, Any]:
        hours = max(12, min(int(hours), 168))
        stations = [station_id] if station_id else [s["station_id"] for s in system.list_stations()]
        results = []
        for sid in stations:
            res = find_anomalies(system.pressure_readings(sid, hours))
            if station_id or res["status"] not in ("normal", "insufficient_data"):
                results.append({"station_id": sid, **res})
        return {"window_hours": hours, "stations_checked": len(stations), "results": results}

    def create_work_order(asset_id: str, priority: str, summary: str, _user: User) -> dict[str, Any]:
        if len(summary.strip()) < 10:
            raise ToolError("Summary must describe the problem in at least 10 characters")
        try:
            wo = system.create_work_order(asset_id, priority, summary.strip()[:300], requested_by=_user.name)
        except NotFoundError as exc:
            raise ToolError(str(exc)) from exc
        return {"work_order": wo, "note": "Created as pending_approval. A supervisor must approve it before work starts."}

    def list_work_orders(status=None) -> dict[str, Any]:
        return {"work_orders": system.list_work_orders(status)}

    def list_stations() -> dict[str, Any]:
        return {"stations": system.list_stations()}

    S = {"type": "string"}
    tools = [
        Tool(
            "list_stations",
            "List all stations with their pipeline segment and region.",
            {"type": "object", "properties": {}},
            "viewer",
            False,
            list_stations,
        ),
        Tool(
            "get_asset",
            "Get one asset's details and its five most recent inspections. asset_id looks like V-0012 or R-0003.",
            {"type": "object", "properties": {"asset_id": S}, "required": ["asset_id"]},
            "viewer",
            False,
            get_asset,
        ),
        Tool(
            "search_assets",
            "Find assets, optionally filtered by station_id (S-23), asset_type (valve, regulator, meter, cp_post, filter) "
            "and criticality (high, medium, low).",
            {"type": "object", "properties": {"station_id": S, "asset_type": S, "criticality": S}},
            "viewer",
            False,
            search_assets,
        ),
        Tool(
            "overdue_inspections",
            "List assets whose next inspection date has passed, most critical first. Optional filters: segment_id (SEG-02) or station_id.",
            {"type": "object", "properties": {"segment_id": S, "station_id": S}},
            "viewer",
            False,
            overdue_inspections,
        ),
        Tool(
            "detect_pressure_anomalies",
            "Check outlet pressure readings for anomalies. With station_id checks one station, without it scans all and "
            "returns only abnormal ones. hours is the look-back window (12 to 168).",
            {"type": "object", "properties": {"station_id": S, "hours": {"type": "integer"}}},
            "viewer",
            False,
            detect_pressure_anomalies,
        ),
        Tool(
            "list_work_orders",
            "List work orders, optionally by status (pending_approval, approved, rejected, closed).",
            {"type": "object", "properties": {"status": S}},
            "viewer",
            False,
            list_work_orders,
        ),
        Tool(
            "create_work_order",
            "Request a work order for an asset. It is created as pending_approval and needs a supervisor's approval. "
            "priority: P1 (safety or supply risk), P2 (defect, plan within 2 weeks), P3 (routine).",
            {
                "type": "object",
                "properties": {"asset_id": S, "priority": S, "summary": S},
                "required": ["asset_id", "priority", "summary"],
            },
            "engineer",
            True,
            create_work_order,
        ),
    ]
    return {t.name: t for t in tools}


def execute(tools: dict[str, Tool], name: str, args: dict[str, Any], user: User) -> Any:
    """Run one tool call after permission and input checks."""
    tool = tools.get(name)
    if tool is None:
        raise ToolError(f"Unknown tool {name}")
    if not user.can(tool.required_role):
        raise ToolError(f"Permission denied: {name} needs role '{tool.required_role}', user has '{user.role}'")
    args = {k: v for k, v in (args or {}).items() if v not in (None, "")}
    allowed = set(tool.input_schema.get("properties", {}))
    unknown = set(args) - allowed
    if unknown:
        raise ToolError(f"Unexpected arguments for {name}: {sorted(unknown)}")
    missing = [k for k in tool.input_schema.get("required", []) if k not in args]
    if missing:
        raise ToolError(f"Missing arguments for {name}: {missing}")
    _validate_ids(args)
    if tool.writes:
        return tool.run(**args, _user=user)
    return tool.run(**args)
