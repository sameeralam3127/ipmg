"""History databases as released IPMG versions left them, for migration tests.

Every release before schema versioning (1.6.0 to 4.4.0) stored an unversioned
database (``PRAGMA user_version`` 0). The schema changed five times; each
entry of :data:`RELEASES` is one of those shapes, its DDL copied from
``src/ipmg/infrastructure/database.py`` (``src/ipmg/web/db.py`` in 1.6) at
the first tag that had it, and filled with rows the way that release wrote
them, so a test can check that an upgrade keeps every one.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

_SCANS = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_s REAL,
    source TEXT NOT NULL,
    total INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    config TEXT NOT NULL DEFAULT '{}',
    error TEXT
);
"""

_RESULTS_1_6 = """
CREATE TABLE IF NOT EXISTS results (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    status TEXT NOT NULL,
    latency REAL,
    hostname TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL
);
"""

_RESULTS_1_12 = """
CREATE TABLE IF NOT EXISTS results (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    status TEXT NOT NULL,
    latency REAL,
    hostname TEXT NOT NULL DEFAULT '',
    open_ports TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL
);
"""

_RESULTS_3_2 = """
CREATE TABLE IF NOT EXISTS results (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    status TEXT NOT NULL,
    latency REAL,
    hostname TEXT NOT NULL DEFAULT '',
    open_ports TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    mac TEXT NOT NULL DEFAULT '',
    vendor TEXT NOT NULL DEFAULT ''
);
"""

_RESULTS_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_results_scan ON results(scan_id);
CREATE INDEX IF NOT EXISTS idx_results_ip ON results(ip);
"""

_HTTP_CHECKS = """
CREATE TABLE IF NOT EXISTS http_checks (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    ok INTEGER NOT NULL,
    status_code INTEGER,
    response_ms REAL,
    final_url TEXT NOT NULL DEFAULT '',
    failure TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    cert_expires TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_http_checks_scan ON http_checks(scan_id);
"""

_SNMP = """
CREATE TABLE IF NOT EXISTS snmp_devices (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    ok INTEGER NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    sys_name TEXT NOT NULL DEFAULT '',
    sys_descr TEXT NOT NULL DEFAULT '',
    sys_object_id TEXT NOT NULL DEFAULT '',
    sys_location TEXT NOT NULL DEFAULT '',
    uptime_s REAL,
    response_ms REAL,
    failure TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    polled_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snmp_devices_scan ON snmp_devices(scan_id);
CREATE INDEX IF NOT EXISTS idx_snmp_devices_ip ON snmp_devices(ip);

CREATE TABLE IF NOT EXISTS snmp_interfaces (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    if_index INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    alias TEXT NOT NULL DEFAULT '',
    admin_status TEXT NOT NULL DEFAULT '',
    oper_status TEXT NOT NULL DEFAULT '',
    speed_mbps INTEGER,
    in_octets INTEGER,
    out_octets INTEGER
);

CREATE INDEX IF NOT EXISTS idx_snmp_interfaces_scan ON snmp_interfaces(scan_id, ip);
"""

_AVAILABILITY = """
CREATE TABLE IF NOT EXISTS host_sla (
    ip TEXT PRIMARY KEY,
    availability_target REAL NOT NULL,
    latency_p95_ms REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS maintenance_windows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip TEXT,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_maintenance_ip ON maintenance_windows(ip);
"""

_SCHEDULES = """
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    targets TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    interval_minutes INTEGER,
    cron TEXT,
    paused INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    next_run_at TEXT,
    last_run_at TEXT,
    last_scan_id INTEGER,
    last_skipped_at TEXT,
    last_skip_reason TEXT
);
"""

#: The first release of each schema shape, and its DDL. Each shape lasted
#: until the next key: 1.6.0-1.11.0, 1.12.0-3.1.4, 3.2.0-4.0.0, 4.1.0-4.2.1, 4.3.0-4.4.0.
RELEASES: dict[str, str] = {
    "1.6.0": _SCANS + _RESULTS_1_6 + _RESULTS_INDEXES,
    "1.12.0": _SCANS + _RESULTS_1_12 + _RESULTS_INDEXES,
    "3.2.0": _SCANS + _RESULTS_3_2 + _RESULTS_INDEXES + _HTTP_CHECKS + _SCHEDULES,
    "4.1.0": _SCANS + _RESULTS_3_2 + _RESULTS_INDEXES + _HTTP_CHECKS + _SNMP + _SCHEDULES,
    "4.3.0": (
        _SCANS + _RESULTS_3_2 + _RESULTS_INDEXES + _HTTP_CHECKS + _SNMP + _AVAILABILITY + _SCHEDULES
    ),
}

#: Scans in every fixture. Id 3 and 4 were pruned, so ids have a gap to keep.
SCAN_IDS = (1, 2, 5)

#: A target typed in an expanded form, stored as typed before 4.3.
EXPANDED_IPV6 = "2001:0db8:0:0:0:0:0:1"


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def build(path: Path, release: str, scans: int = 0, hosts_per_scan: int = 0) -> Path:
    """Write a database shaped like ``release`` left it, with a few known rows.

    ``scans`` and ``hosts_per_scan`` add that many more scans of that many
    hosts each, for timing an upgrade of a realistically sized history.
    """
    conn = sqlite3.connect(path)
    try:
        conn.executescript(RELEASES[release])
        _fill(conn, scans, hosts_per_scan)
        conn.commit()
    finally:
        conn.close()
    return path


def _fill(conn: sqlite3.Connection, scans: int, hosts_per_scan: int) -> None:
    results = _columns(conn, "results")
    tables = _tables(conn)
    for scan_id in SCAN_IDS:
        conn.execute(
            "INSERT INTO scans (id, started_at, finished_at, duration_s, source, total,"
            " completed, status, config) VALUES (?, ?, ?, 1.5, 'targets.txt', 3, 3,"
            " 'complete', '{\"timeout\": 1}')",
            (scan_id, f"2026-01-0{scan_id} 10:00:00", f"2026-01-0{scan_id} 10:00:02"),
        )
        rows = [
            ("10.0.0.1", "Active", 1.25, "router", "22,80"),
            ("10.0.0.2", "Timeout", None, "", ""),
            (EXPANDED_IPV6, "Active", 3.5, "v6-host", ""),
        ]
        for ip, status, latency, hostname, ports in rows:
            values = {
                "scan_id": scan_id,
                "ip": ip,
                "status": status,
                "latency": latency,
                "hostname": hostname,
                "checked_at": f"2026-01-0{scan_id} 10:00:01",
                "open_ports": ports,
                "method": "icmp",
                "mac": "aa:bb:cc:dd:ee:ff" if ip == "10.0.0.1" else "",
                "vendor": "Acme" if ip == "10.0.0.1" else "",
            }
            _insert(conn, "results", {k: v for k, v in values.items() if k in results})
        if "http_checks" in tables:
            conn.execute(
                "INSERT INTO http_checks (scan_id, url, ok, status_code, response_ms,"
                " checked_at) VALUES (?, 'https://example.test/', 1, 200, 12.0, ?)",
                (scan_id, f"2026-01-0{scan_id} 10:00:01"),
            )
        if "snmp_devices" in tables:
            conn.execute(
                "INSERT INTO snmp_devices (scan_id, ip, ok, version, sys_name, polled_at)"
                " VALUES (?, '10.0.0.1', 1, 'v2c', 'core-sw', ?)",
                (scan_id, f"2026-01-0{scan_id} 10:00:01"),
            )
            conn.execute(
                "INSERT INTO snmp_interfaces (scan_id, ip, if_index, name, oper_status,"
                " in_octets, out_octets) VALUES (?, '10.0.0.1', 1, 'eth0', 'up', 100, 200)",
                (scan_id,),
            )
    if "schedules" in tables:
        conn.execute(
            "INSERT INTO schedules (id, name, targets, interval_minutes, created_at,"
            " last_scan_id) VALUES (7, 'lab', '10.0.0.0/30', 15, '2026-01-01 09:00:00', 5)"
        )
    if "host_sla" in tables:
        conn.execute("INSERT INTO host_sla VALUES ('10.0.0.1', 99.9, 50.0, '2026-01-01 09:00:00')")
        conn.execute(
            "INSERT INTO maintenance_windows (id, ip, starts_at, ends_at, reason, created_at)"
            " VALUES (3, '10.0.0.1', '2026-01-02 00:00:00', '2026-01-02 01:00:00',"
            " 'patching', '2026-01-01 09:00:00')"
        )
    for number in range(scans):
        cursor = conn.execute(
            "INSERT INTO scans (started_at, source, total, completed, status)"
            " VALUES ('2026-02-01 10:00:00', 'bulk', ?, ?, 'complete')",
            (hosts_per_scan, hosts_per_scan),
        )
        scan_id = cursor.lastrowid
        for host in range(hosts_per_scan):
            values = {
                "scan_id": scan_id,
                "ip": f"10.{number % 250}.{host // 250}.{host % 250 + 1}",
                "status": "Active" if host % 3 else "Timeout",
                "latency": 1.0 + host % 7,
                "hostname": "",
                "checked_at": "2026-02-01 10:00:01",
                "open_ports": "",
            }
            _insert(conn, "results", {k: v for k, v in values.items() if k in results})


def _insert(conn: sqlite3.Connection, table: str, values: dict[str, object]) -> None:
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values()))
