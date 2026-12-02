"""Generate a synthetic gas network maintenance database.

Everything here is invented: station names, assets, readings and work
orders. The structure mirrors what a utility's maintenance system (CMMS)
typically holds, so the agent can be demonstrated without client data.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE stations (
    station_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    segment_id TEXT NOT NULL,
    region TEXT NOT NULL
);
CREATE TABLE assets (
    asset_id TEXT PRIMARY KEY,
    asset_type TEXT NOT NULL,
    station_id TEXT NOT NULL REFERENCES stations(station_id),
    description TEXT NOT NULL,
    install_year INTEGER NOT NULL,
    criticality TEXT NOT NULL CHECK (criticality IN ('high','medium','low')),
    inspection_interval_days INTEGER NOT NULL
);
CREATE TABLE inspections (
    inspection_id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    inspected_on TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('pass','minor_defect','major_defect')),
    notes TEXT NOT NULL
);
CREATE TABLE sensor_readings (
    station_id TEXT NOT NULL REFERENCES stations(station_id),
    read_at TEXT NOT NULL,
    outlet_pressure_bar REAL NOT NULL
);
CREATE TABLE work_orders (
    work_order_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    priority TEXT NOT NULL CHECK (priority IN ('P1','P2','P3')),
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending_approval','approved','rejected','closed')),
    requested_by TEXT NOT NULL,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX idx_inspections_asset ON inspections(asset_id, inspected_on);
CREATE INDEX idx_readings_station ON sensor_readings(station_id, read_at);
"""

ASSET_TYPES = {
    "valve": ("Line valve", 180, "V"),
    "regulator": ("Pressure regulator", 90, "R"),
    "meter": ("Custody transfer meter", 365, "M"),
    "cp_post": ("Cathodic protection test post", 365, "C"),
    "filter": ("Gas filter separator", 120, "F"),
}

NOTES = {
    "pass": ["No issues found", "Operation normal", "Function test passed"],
    "minor_defect": ["Minor corrosion on bolting", "Paint coating damaged", "Signage missing"],
    "major_defect": ["Gland leak detected", "Actuator failed to stroke", "Reading outside tolerance"],
}

# Fixed "today" so the demo data, tests and evals are reproducible.
REFERENCE_DATE = date(2026, 11, 30)


def build_database(path: str | Path, seed: int = 7, today: date = REFERENCE_DATE) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)

    stations = []
    for seg in range(1, 5):
        for n in range(1, 4):
            sid = f"S-{seg}{n}"
            stations.append((sid, f"Station {sid}", f"SEG-{seg:02d}", ["West", "North", "East", "Central"][seg - 1]))
    con.executemany("INSERT INTO stations VALUES (?,?,?,?)", stations)

    assets, inspections = [], []
    counter = {k: 0 for k in ASSET_TYPES}
    for sid, *_ in stations:
        for atype, (label, interval, prefix) in ASSET_TYPES.items():
            for _ in range(rng.randint(1, 3)):
                counter[atype] += 1
                aid = f"{prefix}-{counter[atype]:04d}"
                crit = rng.choices(["high", "medium", "low"], weights=[3, 5, 2])[0]
                assets.append((aid, atype, sid, f"{label} at {sid}", rng.randint(1995, 2022), crit, interval))
                # history: last inspection between 0.2 and 1.6 intervals ago
                last = today - timedelta(days=int(interval * rng.uniform(0.2, 1.6)))
                for k in range(3):
                    when = last - timedelta(days=interval * k)
                    result = rng.choices(["pass", "minor_defect", "major_defect"], weights=[80, 15, 5])[0]
                    inspections.append((aid, when.isoformat(), result, rng.choice(NOTES[result])))
    con.executemany("INSERT INTO assets VALUES (?,?,?,?,?,?,?)", assets)
    con.executemany("INSERT INTO inspections (asset_id, inspected_on, result, notes) VALUES (?,?,?,?)", inspections)

    # Hourly outlet pressure for 7 days, with two planted anomalies.
    readings = []
    start = datetime.combine(today - timedelta(days=7), datetime.min.time())
    for sid, *_ in stations:
        base = rng.uniform(24.0, 26.0)
        for h in range(7 * 24):
            ts = start + timedelta(hours=h)
            value = base + rng.gauss(0, 0.15)
            if sid == "S-23" and h >= 150:
                value -= 3.2  # sustained pressure drop
            if sid == "S-31" and h in (96, 97):
                value += 4.0  # short spike
            readings.append((sid, ts.isoformat(timespec="minutes"), round(value, 2)))
    con.executemany("INSERT INTO sensor_readings VALUES (?,?,?)", readings)

    # A planted known defect for demos: last inspection of the first regulator at S-23 is a major defect.
    reg = next(a for a in assets if a[1] == "regulator" and a[2] == "S-23")
    con.execute(
        "INSERT INTO inspections (asset_id, inspected_on, result, notes) VALUES (?,?,?,?)",
        (reg[0], (today - timedelta(days=2)).isoformat(), "major_defect", "Regulator hunting, outlet pressure unstable"),
    )
    con.commit()
    con.close()
    return path


if __name__ == "__main__":
    out = build_database(Path("data") / "cmms.db")
    print(f"Wrote {out}")
