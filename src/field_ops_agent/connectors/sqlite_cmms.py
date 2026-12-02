"""Adapter for the synthetic SQLite maintenance system."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..seed import REFERENCE_DATE


class NotFoundError(LookupError):
    pass


class SqliteCMMS:
    def __init__(self, path: str | Path, today: date = REFERENCE_DATE) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"Database not found: {self.path}. Run `field-ops seed` first.")
        self.today = today

    def _query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, params).fetchall()]
        finally:
            con.close()

    def _execute(self, sql: str, params: tuple = ()) -> None:
        con = sqlite3.connect(self.path)
        try:
            con.execute(sql, params)
            con.commit()
        finally:
            con.close()

    # ---- reads ---------------------------------------------------------------

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT a.*, s.segment_id, s.region FROM assets a JOIN stations s USING (station_id) WHERE a.asset_id = ?",
            (asset_id,),
        )
        return rows[0] if rows else None

    def search_assets(self, station_id=None, asset_type=None, criticality=None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM assets WHERE 1=1"
        params: list[Any] = []
        for column, value in (("station_id", station_id), ("asset_type", asset_type), ("criticality", criticality)):
            if value:
                sql += f" AND {column} = ?"
                params.append(value)
        return self._query(sql + " ORDER BY asset_id", tuple(params))

    def maintenance_history(self, asset_id: str, limit: int = 5) -> list[dict[str, Any]]:
        return self._query(
            "SELECT inspected_on, result, notes FROM inspections WHERE asset_id = ? ORDER BY inspected_on DESC LIMIT ?",
            (asset_id, limit),
        )

    def overdue_inspections(self, segment_id=None, station_id=None) -> list[dict[str, Any]]:
        sql = """
            SELECT a.asset_id, a.asset_type, a.station_id, s.segment_id, a.criticality,
                   a.inspection_interval_days, MAX(i.inspected_on) AS last_inspected
            FROM assets a
            JOIN stations s USING (station_id)
            LEFT JOIN inspections i USING (asset_id)
            WHERE 1=1
        """
        params: list[Any] = []
        if segment_id:
            sql += " AND s.segment_id = ?"
            params.append(segment_id)
        if station_id:
            sql += " AND a.station_id = ?"
            params.append(station_id)
        sql += " GROUP BY a.asset_id"
        rows = self._query(sql, tuple(params))
        overdue = []
        for r in rows:
            last = date.fromisoformat(r["last_inspected"]) if r["last_inspected"] else None
            due = (last + timedelta(days=r["inspection_interval_days"])) if last else self.today
            days_overdue = (self.today - due).days
            if days_overdue > 0:
                overdue.append({**r, "due_on": due.isoformat(), "days_overdue": days_overdue})
        rank = {"high": 0, "medium": 1, "low": 2}
        return sorted(overdue, key=lambda r: (rank[r["criticality"]], -r["days_overdue"]))

    def pressure_readings(self, station_id: str, hours: int = 48) -> list[dict[str, Any]]:
        end = datetime.combine(self.today, datetime.min.time())
        start = end - timedelta(hours=hours)
        return self._query(
            "SELECT read_at, outlet_pressure_bar FROM sensor_readings WHERE station_id = ? AND read_at >= ? AND read_at < ? "
            "ORDER BY read_at",
            (station_id, start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes")),
        )

    def list_stations(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM stations ORDER BY station_id")

    def list_work_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            return self._query("SELECT * FROM work_orders WHERE status = ? ORDER BY created_at", (status,))
        return self._query("SELECT * FROM work_orders ORDER BY created_at")

    # ---- writes ----------------------------------------------------------------

    def create_work_order(self, asset_id: str, priority: str, summary: str, requested_by: str) -> dict[str, Any]:
        if not self.get_asset(asset_id):
            raise NotFoundError(f"Unknown asset {asset_id}")
        n = len(self._query("SELECT work_order_id FROM work_orders")) + 1
        wo_id = f"WO-{n:05d}"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._execute(
            "INSERT INTO work_orders (work_order_id, asset_id, priority, summary, status, requested_by, created_at) "
            "VALUES (?,?,?,?, 'pending_approval', ?, ?)",
            (wo_id, asset_id, priority, summary, requested_by, now),
        )
        return self._query("SELECT * FROM work_orders WHERE work_order_id = ?", (wo_id,))[0]

    def decide_work_order(self, work_order_id: str, decision: str, decided_by: str) -> dict[str, Any]:
        rows = self._query("SELECT * FROM work_orders WHERE work_order_id = ?", (work_order_id,))
        if not rows:
            raise NotFoundError(f"Unknown work order {work_order_id}")
        if rows[0]["status"] != "pending_approval":
            raise ValueError(f"{work_order_id} is already {rows[0]['status']}")
        status = {"approve": "approved", "reject": "rejected"}[decision]
        self._execute(
            "UPDATE work_orders SET status = ?, approved_by = ?, decided_at = ? WHERE work_order_id = ?",
            (status, decided_by, datetime.now(timezone.utc).isoformat(timespec="seconds"), work_order_id),
        )
        return self._query("SELECT * FROM work_orders WHERE work_order_id = ?", (work_order_id,))[0]
