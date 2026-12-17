"""Versioned history migrations: upgrades, rollback, concurrent start-up, too-new databases."""

import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from history_fixtures import EXPANDED_IPV6, RELEASES, SCAN_IDS, build
from scan_helpers import scan_args

import ipmg
from ipmg.cli import commands
from ipmg.core.engine import HostResult
from ipmg.exceptions import HistoryError, HistorySchemaError
from ipmg.infrastructure import database as database_module
from ipmg.infrastructure.database import SCHEMA_VERSION, Database
from ipmg.services.history_service import HistoryService
from ipmg.services.scan_service import run_scan
from ipmg.utils.helpers import console
from ipmg.web import server


@pytest.fixture(autouse=True)
def wide_console():
    """Keep rich from wrapping the one-line errors these tests read."""
    previous = console.width
    console.width = 400
    yield
    console.width = previous


def user_version(path) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def shape(path) -> dict[str, set]:
    """Every table's columns and every index, regardless of column order."""
    with sqlite3.connect(path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'sqlite_sequence'"
            )
        ]
        found = {
            table: {
                (name, kind, notnull, default, pk)
                for _, name, kind, notnull, default, pk in conn.execute(
                    f"PRAGMA table_info({table})"
                )
            }
            for table in tables
        }
        found["indexes"] = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
            )
        }
    return found


def dump(path, table: str) -> list[tuple]:
    with sqlite3.connect(path) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()


def add_step(monkeypatch, step) -> int:
    """Append ``step`` to the migrations as the next version, and return it."""
    number = database_module._MIGRATIONS[-1][0] + 1
    monkeypatch.setattr(
        database_module, "_MIGRATIONS", (*database_module._MIGRATIONS, (number, step))
    )
    return number


# ----------------------------------------------------------------- the steps


def test_migrations_are_numbered_from_one_without_gaps():
    numbers = [number for number, _ in database_module._MIGRATIONS]
    assert numbers == list(range(1, len(numbers) + 1))
    assert SCHEMA_VERSION == numbers[-1]


def test_a_new_database_is_stamped_with_the_current_version(tmp_path):
    path = tmp_path / "new.db"
    Database(path)
    assert user_version(path) == SCHEMA_VERSION


# ------------------------------------------------------ released databases


@pytest.mark.parametrize("release", list(RELEASES))
def test_a_database_from_each_release_upgrades_without_losing_data(tmp_path, release):
    path = build(tmp_path / f"{release}.db", release)
    before = {table: dump(path, table) for table in shape(path) if table != "indexes"}
    assert user_version(path) == 0

    db = Database(path)

    assert user_version(path) == SCHEMA_VERSION
    fresh = tmp_path / "fresh.db"
    Database(fresh)
    assert shape(path) == shape(fresh)

    # Every row is still there, with its id, and the values it had.
    for table, rows in before.items():
        assert len(dump(path, table)) == len(rows), table
    assert [scan["id"] for scan in db.list_scans()][::-1] == list(SCAN_IDS)
    results = db.get_results(SCAN_IDS[-1])
    assert {(r["ip"], r["status"], r["latency"], r["hostname"]) for r in results} == {
        ("10.0.0.1", "Active", 1.25, "router"),
        ("10.0.0.2", "Timeout", None, ""),
        ("2001:db8::1", "Active", 3.5, "v6-host"),  # canonicalised, as on every open
    }
    assert EXPANDED_IPV6 not in {row[1] for row in dump(path, "results")}

    # And the history works: compare, write, and pick up where it left off.
    diff = HistoryService(db).compare_with_previous(SCAN_IDS[-1])
    assert diff.baseline.id == SCAN_IDS[1]
    new_id = db.record_scan("targets.txt", [HostResult("10.0.0.1", "Active", 1.0)], {}, 1.0)
    assert new_id == SCAN_IDS[-1] + 1


def test_released_rows_in_newer_tables_survive_the_upgrade(tmp_path):
    path = build(tmp_path / "4.3.db", "4.3.0")

    db = Database(path)

    schedule = db.list_schedules()[0]
    assert (schedule["id"], schedule["name"], schedule["last_scan_id"]) == (7, "lab", 5)
    assert db.get_http_checks(5)[0]["status_code"] == 200
    assert db.get_snmp_devices(5)[0]["sys_name"] == "core-sw"
    assert dump(path, "host_sla") == [("10.0.0.1", 99.9, 50.0, "2026-01-01 09:00:00")]
    assert dump(path, "maintenance_windows")[0][0] == 3


def test_opening_an_upgraded_database_again_changes_nothing(tmp_path):
    path = build(tmp_path / "old.db", "1.6.0")
    Database(path)
    before = {table: dump(path, table) for table in ("scans", "results")}

    Database(path)

    assert {table: dump(path, table) for table in ("scans", "results")} == before
    assert user_version(path) == SCHEMA_VERSION


def test_the_history_command_reads_a_released_database(tmp_path, capsys):
    path = build(tmp_path / "old.db", "1.12.0")

    assert commands.run(["history", "--db", str(path)]) == commands.EXIT_OK

    assert "targets.txt" in capsys.readouterr().out
    assert user_version(path) == SCHEMA_VERSION


# ----------------------------------------------------------------- rollback


def test_a_failed_step_is_rolled_back_whole(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    db = Database(path)
    scan_id = db.record_scan("lab", [HostResult("10.0.0.1", "Active", 1.0)], {}, 1.0)
    before = (shape(path), dump(path, "scans"), dump(path, "results"))

    def half_done(conn):
        conn.execute("ALTER TABLE results ADD COLUMN extra TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE TABLE half (id INTEGER)")
        conn.execute("UPDATE results SET hostname = 'changed'")
        raise sqlite3.OperationalError("disk I/O error")

    number = add_step(monkeypatch, half_done)

    with pytest.raises(HistoryError, match=f"to schema version {number}: disk I/O error"):
        Database(path)

    assert user_version(path) == number - 1
    assert (shape(path), dump(path, "scans"), dump(path, "results")) == before
    assert db.get_results(scan_id)[0]["hostname"] == ""


def test_a_failed_upgrade_of_a_released_database_leaves_it_as_it_was(tmp_path, monkeypatch):
    path = build(tmp_path / "old.db", "3.2.0")
    before = (shape(path), dump(path, "results"))
    adopt = database_module._MIGRATIONS[0][1]

    def fails_at_the_end(conn):
        adopt(conn)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(database_module, "_MIGRATIONS", ((1, fails_at_the_end),))
    with pytest.raises(HistoryError, match="rolled back; the database is still at version 0"):
        Database(path)
    assert user_version(path) == 0
    assert (shape(path), dump(path, "results")) == before

    # The same IPMG, once whatever failed is fixed, upgrades it as usual.
    monkeypatch.undo()
    Database(path)
    assert user_version(path) == SCHEMA_VERSION


def test_steps_before_a_failure_are_kept(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    Database(path)

    def adds_a_table(conn):
        conn.execute("CREATE TABLE notes (id INTEGER)")

    def fails(conn):
        raise sqlite3.OperationalError("no")

    kept = add_step(monkeypatch, adds_a_table)
    add_step(monkeypatch, fails)

    with pytest.raises(HistoryError):
        Database(path)

    assert user_version(path) == kept
    assert "notes" in shape(path)


# --------------------------------------------------------- concurrent start


def test_threads_opening_a_new_database_at_once_migrate_it_once(tmp_path, monkeypatch):
    path = tmp_path / "shared.db"
    runs = []

    def slow_step(conn):
        runs.append(threading.get_ident())
        time.sleep(0.2)  # long enough for every other opener to be waiting
        conn.execute("ALTER TABLE scans ADD COLUMN note TEXT NOT NULL DEFAULT ''")

    number = add_step(monkeypatch, slow_step)
    start = threading.Barrier(8)
    errors = []

    def open_it():
        start.wait()
        try:
            Database(path).list_scans()
        except Exception as exc:  # pragma: no cover - the assertion reports it
            errors.append(exc)

    threads = [threading.Thread(target=open_it) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(runs) == 1
    assert user_version(path) == number


def test_processes_opening_a_new_database_at_once_all_succeed(tmp_path):
    path = tmp_path / "shared.db"
    go = tmp_path / "go"
    src = str(Path(ipmg.__file__).resolve().parents[1])
    script = (
        "import os, sys, time\n"
        f"sys.path.insert(0, {src!r})\n"
        "from ipmg.infrastructure.database import Database\n"
        f"while not os.path.exists({str(go)!r}): time.sleep(0.005)\n"
        f"db = Database({str(path)!r})\n"
        "db.record_scan('lab', [], {}, 1.0)\n"
    )
    workers = [subprocess.Popen([sys.executable, "-c", script]) for _ in range(6)]
    time.sleep(0.5)  # let every worker import and start waiting
    go.touch()

    assert [worker.wait(timeout=60) for worker in workers] == [0] * 6
    assert user_version(path) == SCHEMA_VERSION
    assert len(Database(path).list_scans()) == 6


def test_switching_to_wal_waits_out_another_process_doing_the_same(tmp_path, monkeypatch):
    """SQLite fails the switch at once, without waiting, when two openers race for it."""
    refusals = iter([True, True])

    class Racing(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode=WAL" and next(refusals, False):
                raise sqlite3.OperationalError("database is locked")
            return super().execute(sql, *args)

    real_connect = sqlite3.connect
    monkeypatch.setattr(
        database_module.sqlite3,
        "connect",
        lambda *args, **kwargs: real_connect(*args, factory=Racing, **kwargs),
    )

    Database(tmp_path / "raced.db")

    assert next(refusals, "used up") == "used up"
    assert user_version(tmp_path / "raced.db") == SCHEMA_VERSION


# ------------------------------------------------------- too-new databases


def from_the_future(tmp_path) -> Path:
    path = tmp_path / "future.db"
    Database(path).record_scan("lab", [HostResult("10.0.0.1", "Active", 1.0)], {}, 1.0)
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    return path


def test_a_database_from_a_newer_ipmg_is_refused_untouched(tmp_path):
    path = from_the_future(tmp_path)
    before = (shape(path), dump(path, "results"))

    with pytest.raises(HistorySchemaError) as error:
        Database(path)

    message = str(error.value)
    assert "newer IPMG" in message
    assert f"schema version {SCHEMA_VERSION + 1}" in message
    assert f"reads up to {SCHEMA_VERSION}" in message
    assert "\n" not in message
    assert (shape(path), dump(path, "results")) == before
    assert user_version(path) == SCHEMA_VERSION + 1


def test_a_newer_database_found_mid_upgrade_is_refused(tmp_path, monkeypatch):
    """Another, newer IPMG upgraded the file while this one waited for the lock."""
    path = tmp_path / "raced.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE scans (id INTEGER)")
    reads = iter([0, SCHEMA_VERSION + 1])
    monkeypatch.setattr(database_module, "schema_version", lambda conn: next(reads))

    with pytest.raises(HistorySchemaError):
        Database(path)


def test_the_cli_prints_one_line_for_a_newer_database(tmp_path, capsys):
    path = from_the_future(tmp_path)

    assert commands.run(["history", "--db", str(path)]) == commands.EXIT_ERROR

    out = capsys.readouterr().out
    assert "is from a newer IPMG" in out
    assert "Traceback" not in out


def test_a_scan_with_a_newer_database_still_runs_and_says_why_history_is_off(
    tmp_path, stub_scan, capsys
):
    path = from_the_future(tmp_path)
    stub_scan["statuses"] = {"10.0.0.1": ("Active", 1.0)}

    run_scan(scan_args(tmp_path, db=str(path), compare=True))

    out = capsys.readouterr().out
    assert "Scan history unavailable" in out
    assert "is from a newer IPMG" in out
    assert len(dump(path, "scans")) == 1


def test_ipmg_web_refuses_to_start_on_a_newer_database(tmp_path, monkeypatch, capsys):
    path = from_the_future(tmp_path)
    served = []
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **k: served.append(a))

    exit_code = commands.run(["web", "--db", str(path), "--no-browser"])

    assert exit_code == commands.EXIT_ERROR
    assert served == []
    out = capsys.readouterr().out
    assert "is from a newer IPMG" in out
    assert "Traceback" not in out


def test_a_file_that_is_not_a_database_is_a_history_error(tmp_path):
    path = tmp_path / "notes.db"
    path.write_text("not sqlite " * 200)

    with pytest.raises(HistoryError, match="Could not open the scan history database"):
        Database(path)
