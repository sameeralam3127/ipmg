"""Host statuses: one typed HostStatus, and what scans write, store, and serve.

The golden files in ``tests/snapshots/host_status`` were written before
statuses became a typed enum, from the fixed scan below: every report format,
``--json`` on stdout, the Prometheus metrics page, ``/api/v1`` responses, and
a diff of ``history-4.5.db``, a history database IPMG 4.5 wrote. A change in
how statuses are represented must leave all of them as they are.

After an intentional output change, regenerate them with::

    UPDATE_STATUS_SNAPSHOTS=1 pytest tests/test_host_status.py

and review the diff.
"""

import io
import json
import os
import re
import shutil
import sqlite3
import zipfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ipmg import __version__
from ipmg.core.diff import ChangeType, HostSnapshot
from ipmg.core.engine import HostResult, ScanConfig, execute_scan
from ipmg.core.status import REACHABLE_STATUSES, HostStatus
from ipmg.infrastructure.database import Database
from ipmg.infrastructure.file_io import render_report
from ipmg.infrastructure.incremental import load_partial_report
from ipmg.reporting.diff_report import render_diff
from ipmg.reporting.frames import results_table
from ipmg.reporting.machine import write_array
from ipmg.reporting.metrics import render_metrics
from ipmg.services.history_service import HistoryService
from ipmg.web.app import create_app
from ipmg.web.schemas import HostResultModel, ResultEvent

SNAPSHOTS = Path(__file__).parent / "snapshots" / "host_status"
STATIC_JS = Path(__file__).parent.parent / "src" / "ipmg" / "web" / "static" / "js"
LEGACY_DB = SNAPSHOTS / "history-4.5.db"

#: Every host status a scan can report, as text.
STATUS_TEXT = ["Active", "Timeout", "Inactive", "Unreachable", "Invalid IP", "Error"]

BATCH = datetime(2026, 11, 30, 12, 0, 0)
NOW = "2026-11-30 12:00:05"

#: One host in each status, plus a second responding host. The golden files
#: were written from this scan with each status as plain text.
RESULTS = [
    HostResult("10.0.0.1", HostStatus.ACTIVE, 1.25, "gw.lan", open_ports=(22, 443)),
    HostResult("10.0.0.2", HostStatus.TIMEOUT, None),
    HostResult("10.0.0.3", HostStatus.INACTIVE, None, "printer.lan"),
    HostResult("10.0.0.4", HostStatus.UNREACHABLE, None),
    HostResult("10.0.0.5", HostStatus.INVALID_IP, None),
    HostResult("10.0.0.6", HostStatus.ERROR, None),
    HostResult("10.0.0.7", HostStatus.ACTIVE, 3.5),
]

API_PATHS = [
    "/api/v1/stats",
    "/api/v1/assets",
    "/api/v1/scans/1",
    "/api/v1/scans/1/results",
    "/api/v1/scans/1/results?status=Active",
    "/api/v1/scans/1/results?status=Invalid%20IP",
    "/api/v1/hosts/10.0.0.1",
    "/api/v1/hosts/10.0.0.1/results",
]


def check_golden(name: str, data: bytes) -> None:
    """Compare ``data`` with ``snapshots/host_status/<name>``."""
    path = SNAPSHOTS / name
    if os.environ.get("UPDATE_STATUS_SNAPSHOTS"):
        path.write_bytes(data)
    assert data == path.read_bytes(), f"{name} differs from its golden file"


def xlsx_sheet(data: bytes) -> bytes:
    """The worksheet of an xlsx file: its cells, without when and by what it was written."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read("xl/worksheets/sheet1.xml")


@pytest.fixture()
def fixed_now(monkeypatch):
    monkeypatch.setattr("ipmg.infrastructure.database._now", lambda: NOW)


@pytest.fixture()
def database(tmp_path, fixed_now):
    database = Database(tmp_path / "history.db")
    HistoryService(database).record_scan(
        source="lan.txt",
        results=RESULTS,
        config=ScanConfig(scan_ports=True, ports=(22, 443)),
        duration_s=4.321,
    )
    return database


# ------------------------------------------------------------------- enum


def test_values_are_the_status_text():
    assert [status.value for status in HostStatus] == STATUS_TEXT
    assert [HostStatus(text) for text in STATUS_TEXT] == list(HostStatus)


@pytest.mark.parametrize("status", list(HostStatus), ids=lambda status: status.name)
def test_a_status_reads_as_its_text_everywhere(status):
    """On Python 3.11+ a mixed-in enum would print as "HostStatus.ACTIVE" without the overrides."""
    text = status.value

    assert status == text
    assert str(status) == text
    assert f"{status}" == text
    assert f"{status:>12}|" == f"{text:>12}|"
    assert "%s" % status == text  # noqa: UP031 (the old way of formatting it)
    assert json.dumps(status) == json.dumps(text)
    assert json.dumps({status: 1}) == json.dumps({text: 1})
    assert {status: 1}[text] == 1
    assert {text: 1}[status] == 1


def test_only_active_is_reachable():
    assert REACHABLE_STATUSES == {HostStatus.ACTIVE}
    assert "Active" in REACHABLE_STATUSES
    assert HostSnapshot("10.0.0.1", HostStatus.ACTIVE).reachable
    assert not any(HostSnapshot("10.0.0.1", s).reachable for s in HostStatus if s != "Active")


def test_the_web_ui_knows_every_status():
    """charts.js keeps its own copy of the statuses, to order and colour them."""
    charts = (STATIC_JS / "charts.js").read_text(encoding="utf-8")
    order = re.search(r"STATUS_ORDER = \[(.*?)\]", charts, re.S).group(1)
    colors = re.search(r"STATUS_COLORS = \{(.*?)\}", charts, re.S).group(1)

    assert sorted(re.findall(r'"([^"]+)"', order)) == sorted(STATUS_TEXT)
    assert sorted(re.findall(r'^\s*"?([A-Za-z ]+?)"?:', colors, re.M)) == sorted(STATUS_TEXT)


def test_the_web_demo_uses_real_statuses():
    demo = (STATIC_JS / "demo.js").read_text(encoding="utf-8")
    # Its hosts, ["ip", "hostname", "status", latency], and its scans' status counts.
    in_hosts = re.findall(r'\["[\d.]+", "[^"]+", "([^"]+)"', demo)
    in_counts = re.findall(r"(\w+): \d+", " ".join(re.findall(r"status_counts: \{(.*?)\}", demo)))

    assert in_hosts and in_counts
    assert set(in_hosts) | set(in_counts) <= set(STATUS_TEXT)


def test_a_failed_probe_is_an_error(monkeypatch):
    def ping(ip, _timeout, _count):
        if ip == "10.0.0.2":
            raise RuntimeError("boom")
        return HostStatus.ACTIVE, 1.0

    monkeypatch.setattr("ipmg.core.engine.ping_ip", ping)

    results = {
        result.ip: result.status for result in execute_scan(["10.0.0.1", "10.0.0.2"], ScanConfig())
    }

    assert results == {"10.0.0.1": HostStatus.ACTIVE, "10.0.0.2": HostStatus.ERROR}
    assert all(type(status) is HostStatus for status in results.values())


def test_a_websocket_result_event_carries_the_status_text():
    def event(status):
        result = asdict(HostResult("10.0.0.1", status, 1.25, open_ports=(22,)))
        model = HostResultModel(**result)
        return json.dumps(ResultEvent(scan_id=1, completed=1, total=1, result=model).model_dump())

    assert event(HostStatus.INVALID_IP) == event("Invalid IP")
    assert '"status": "Invalid IP"' in event(HostStatus.INVALID_IP)


def test_resuming_skips_a_row_with_an_unknown_status(tmp_path):
    report = tmp_path / "results_20261130_120000.jsonl"
    rows = [
        {"IP Address": "10.0.0.1", "Status": "Active", "Latency": 1.0},
        {"IP Address": "10.0.0.2", "Status": "Down", "Latency": None},
    ]
    report.write_text("".join(json.dumps(row) + "\n" for row in rows))

    partial = load_partial_report(str(report))

    assert [(result.ip, result.status) for result in partial.results] == [
        ("10.0.0.1", HostStatus.ACTIVE)
    ]


# ------------------------------------------------------------ golden output


@pytest.mark.parametrize("fmt", ["csv", "json", "jsonl", "md"])
def test_text_reports_match_their_golden_files(fmt):
    table = results_table(RESULTS, BATCH, 4.321)
    data = render_report(table, fmt)
    if fmt == "csv":
        # _render_csv uses os.linesep (CRLF on Windows), while .gitattributes keeps
        # the golden file LF on every platform.
        linesep = os.linesep.encode("ascii")
        assert linesep in data
        data = data.replace(linesep, b"\n")
    check_golden(f"report.{fmt}", data)


def test_xlsx_report_matches_its_golden_file():
    data = render_report(results_table(RESULTS, BATCH, 4.321), "xlsx")
    path = SNAPSHOTS / "report.xlsx"
    if os.environ.get("UPDATE_STATUS_SNAPSHOTS"):
        path.write_bytes(data)
    assert xlsx_sheet(data) == xlsx_sheet(path.read_bytes())


def test_json_stdout_matches_its_golden_file(capsys):
    write_array(results_table(RESULTS, BATCH, 4.321))
    check_golden("stdout.json", capsys.readouterr().out.encode("utf-8"))


def test_metrics_match_their_golden_file(database):
    text = render_metrics(database).replace(__version__, "VERSION")
    # The finish time is read as local time, so its epoch value depends on the time zone.
    text = re.sub(r"^(ipmg_scan_timestamp_seconds\{.*\}) \S+$", r"\1 TIMESTAMP", text, flags=re.M)
    check_golden("metrics.txt", text.encode("utf-8"))


def test_api_responses_match_their_golden_file(database):
    app = create_app(database, token="test-token")
    with TestClient(app, headers={"Authorization": "Bearer test-token"}) as client:
        responses = {}
        for path in API_PATHS:
            response = client.get(path)
            assert response.status_code == 200, path
            responses[path] = response.text
    check_golden("api.json", (json.dumps(responses, indent=2) + "\n").encode("utf-8"))


# ------------------------------------------------------------------ history


@pytest.fixture()
def legacy(tmp_path):
    """A copy of the history database IPMG 4.5 wrote, before statuses were typed."""
    path = tmp_path / "history.db"
    shutil.copyfile(LEGACY_DB, path)
    return Database(path)


def test_legacy_history_reads_without_a_migration(legacy):
    statuses = {snapshot.ip: snapshot.status for snapshot in legacy.snapshot(1)}

    assert all(type(status) is HostStatus for status in statuses.values())

    assert statuses == {
        "10.0.0.1": "Active",
        "10.0.0.2": "Active",
        "10.0.0.3": "Timeout",
        "10.0.0.4": "Timeout",
        "10.0.0.5": "Inactive",
        "10.0.0.6": "Error",
        "10.0.0.7": "Invalid IP",
    }
    assert legacy.get_scan(2)["status_counts"] == {
        "Active": 2,
        "Error": 1,
        "Inactive": 1,
        "Invalid IP": 1,
        "Timeout": 1,
        "Unreachable": 1,
    }
    summary = legacy.host_summary("10.0.0.1")
    assert summary["avg_latency"] == pytest.approx(1.625)
    assert summary["first_seen"] == "2026-11-30 12:00:00"
    assert summary["last_seen"] == "2026-11-30 13:00:00"


def test_legacy_history_diffs_as_before(legacy):
    diff = HistoryService(legacy).compare(1, 2)

    changes = {change.ip: change for change in diff.changes}
    assert changes["10.0.0.2"].type == ChangeType.HOST_OFFLINE
    assert changes["10.0.0.3"].type == ChangeType.HOST_ONLINE
    assert changes["10.0.0.4"].type == ChangeType.SERVICE_CHANGED
    assert changes["10.0.0.4"].describe() == "Status changed: Timeout -> Unreachable"
    for fmt in ("json", "csv", "md"):
        check_golden(f"legacy-diff.{fmt}", render_diff(diff, fmt).encode("utf-8"))


def test_new_rows_store_the_same_status_text(legacy, fixed_now):
    scan_id = HistoryService(legacy).record_scan(
        source="lan.txt", results=RESULTS, config=ScanConfig(), duration_s=1.0
    )

    with sqlite3.connect(legacy.path) as conn:
        stored = conn.execute(
            "SELECT ip, status, typeof(status) FROM results WHERE scan_id = ? ORDER BY rowid",
            (scan_id,),
        ).fetchall()
    assert stored == [(result.ip, str(result.status), "text") for result in RESULTS]
    assert [status for _ip, status, _type in stored] == [
        "Active",
        "Timeout",
        "Inactive",
        "Unreachable",
        "Invalid IP",
        "Error",
        "Active",
    ]
