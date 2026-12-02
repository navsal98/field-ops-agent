# Adding a connector for a new client system

The agent depends only on the `AssetSystem` protocol in `src/field_ops_agent/connectors/base.py`. To support a new maintenance system, write a class with these methods and pass it to `Agent`.

| Method | Returns | Typical source in SAP PM | Typical source in Maximo |
|---|---|---|---|
| `get_asset(asset_id)` | asset dict or None | Equipment master (IE03) | ASSET |
| `search_assets(station_id, asset_type, criticality)` | list of assets | Equipment by functional location | ASSET with LOCATION filter |
| `maintenance_history(asset_id, limit)` | recent inspections | Notifications and orders by equipment | WORKORDER history |
| `overdue_inspections(segment_id, station_id)` | overdue assets with days overdue | Maintenance plan call dates (IP10, IP24) | PM next due date |
| `pressure_readings(station_id, hours)` | time series | Measurement documents, or the historian (PI) | Meter readings |
| `list_stations()` | stations | Functional locations | LOCATIONS |
| `create_work_order(...)` | new order, pending | Notification (IW21) in a "for approval" status | Work order in WAPPR status |
| `decide_work_order(...)` | updated order | Release by planner | Status change to APPR |
| `list_work_orders(status)` | orders | Order list | WORKORDER query |

## Steps

1. Copy `sqlite_cmms.py` as a starting point and keep the same return shapes; the tools and the rule planner rely on the keys.
2. Map the client's identifiers to the ID patterns in `tools.py`, or extend `ID_PATTERNS` with the client's formats.
3. Keep `create_work_order` creating records in an approval-pending state in the client system, so the approval step stays with people.
4. Add an eval scenario for every method, using real (anonymised) examples, and run `field-ops eval` against the new adapter.

```python
from field_ops_agent import Agent, User
from my_client_adapter import SapPmAdapter

agent = Agent(SapPmAdapter(base_url=..., token=...), trace_dir="traces")
print(agent.run("Which assets at station S-23 are overdue?", User("j.doe", "engineer")).answer)
```
