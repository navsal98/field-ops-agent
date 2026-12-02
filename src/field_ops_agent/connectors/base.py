"""The interface every customer system adapter implements.

A forward deployed engineer rarely gets to choose the client's maintenance
system. Keeping the agent behind this interface means a new client (SAP PM,
IBM Maximo, a spreadsheet export) needs one new adapter, not a new agent.
"""

from __future__ import annotations

from typing import Any, Protocol


class AssetSystem(Protocol):
    def get_asset(self, asset_id: str) -> dict[str, Any] | None: ...

    def search_assets(
        self, station_id: str | None = None, asset_type: str | None = None, criticality: str | None = None
    ) -> list[dict[str, Any]]: ...

    def maintenance_history(self, asset_id: str, limit: int = 5) -> list[dict[str, Any]]: ...

    def overdue_inspections(self, segment_id: str | None = None, station_id: str | None = None) -> list[dict[str, Any]]: ...

    def pressure_readings(self, station_id: str, hours: int = 48) -> list[dict[str, Any]]: ...

    def list_stations(self) -> list[dict[str, Any]]: ...

    def create_work_order(self, asset_id: str, priority: str, summary: str, requested_by: str) -> dict[str, Any]: ...

    def decide_work_order(self, work_order_id: str, decision: str, decided_by: str) -> dict[str, Any]: ...

    def list_work_orders(self, status: str | None = None) -> list[dict[str, Any]]: ...
