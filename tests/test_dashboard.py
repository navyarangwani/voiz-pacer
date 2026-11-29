"""Unit test suite for VOIZ Pacer Live Dashboard and Fail-Safe Observability.

Verifies:
1. Empty or zero-byte database reports UNAVAILABLE across all checks (no false-positive passes).
2. Database with missing tables reports UNAVAILABLE with the missing table identified.
3. Log redaction scanner detects unmasked phone numbers and flags BREACH.
4. Clean log stream returns PASSED (0).
5. Non-existent log file returns UNMEASURED (Log stream not found).
6. Confirmed starts accounting isolates 429 rate limit rejections from dials_placed.
"""
from datetime import datetime, time, timezone
import os
from pathlib import Path
import sqlite3
import pytest

from pacer.clock import IST
from pacer.config import PacerConfig
from pacer.dashboard import fetch_telemetry, render_dashboard, scan_log_redaction
from pacer.store import Store
from test_dispatcher import Clock, setup


def test_dashboard_empty_database_reports_unavailable(tmp_path):
    empty_db = tmp_path / "empty.sqlite"
    empty_db.write_bytes(b"")

    data = fetch_telemetry(empty_db)
    assert data["connected"] is False
    assert data["schema_valid"] is False

    rendered = render_dashboard(data)
    assert "DATABASE UNAVAILABLE / UNMIGRATED" in rendered
    assert "UNAVAILABLE" in rendered
    # Must NOT report false-positive passes
    assert "No Calls After 19:00 IST     : PASSED (0)" not in rendered


def test_dashboard_missing_table_reports_unavailable(tmp_path):
    broken_db = tmp_path / "broken.sqlite"
    conn = sqlite3.connect(broken_db)
    # Only create borrowers table, omit campaigns, call_attempts, trunks
    conn.execute("CREATE TABLE borrowers (id INTEGER PRIMARY KEY, lender_id TEXT)")
    conn.close()

    data = fetch_telemetry(broken_db)
    assert data["connected"] is False
    assert data["schema_valid"] is False

    rendered = render_dashboard(data)
    assert "DATABASE UNAVAILABLE / UNMIGRATED" in rendered
    assert "Missing table:" in rendered


def test_dashboard_log_redaction_breach_detection(tmp_path):
    log_file = tmp_path / "test_breach.log"
    log_file.write_text("2026-11-24 10:00:00 [ERROR] Dial failed for phone: +919876543210 (debt=50000)\n")

    status, text, color = scan_log_redaction(log_file)
    assert status == "BREACH"
    assert "1 unmasked" in text


def test_dashboard_log_redaction_clean_passed(tmp_path):
    log_file = tmp_path / "test_clean.log"
    log_file.write_text("2026-11-24 10:00:00 [INFO] Dial attempt admitted for borrower_id=42\n")

    status, text, color = scan_log_redaction(log_file)
    assert status == "PASSED"
    assert text == "PASSED (0)"


def test_dashboard_log_redaction_missing_unmeasured(tmp_path):
    missing_file = tmp_path / "non_existent.log"
    status, text, color = scan_log_redaction(missing_file)
    assert status == "UNMEASURED"
    assert "Log stream not found" in text


def test_dashboard_confirmed_starts_isolates_429_rejections(tmp_path):
    db_path = tmp_path / "pacer.sqlite"
    clock, cfg, store, *_ = setup(db_path)
    today = clock.now().date().isoformat()
    now_iso = clock.now().isoformat()

    # Simulate: 1 rate-limited rejection, 1 busy, 1 PTP, 1 cancelled
    with store.transaction():
        # Rate limited rejection (charged=0)
        store.db.execute("""INSERT INTO call_attempts(borrower_id, attempt_no, started_at, outcome, state, day, charged)
                            VALUES (1, 1, ?, 'rate_limited', 'finished', ?, 0)""", (now_iso, today))
        # Busy call (charged=1)
        store.db.execute("""INSERT INTO call_attempts(borrower_id, attempt_no, started_at, outcome, state, day, charged)
                            VALUES (1, 2, ?, 'busy', 'finished', ?, 1)""", (now_iso, today))
        # PTP call (charged=1)
        store.db.execute("""INSERT INTO call_attempts(borrower_id, attempt_no, started_at, outcome, state, day, charged)
                            VALUES (2, 1, ?, 'ptp', 'finished', ?, 1)""", (now_iso, today))
        # Cancelled call (charged=0)
        store.db.execute("""INSERT INTO call_attempts(borrower_id, attempt_no, started_at, outcome, state, day, charged)
                            VALUES (2, 2, ?, 'cancelled', 'finished', ?, 0)""", (now_iso, today))

    store.db.close()

    data = fetch_telemetry(db_path, lender_id="LENDER_A", now=clock.now())
    # Confirmed starts should strictly be 1 (busy) for LENDER_A, rate_limited should NOT inflate starts!
    assert data["starts_today"] == 1
    assert data["outcomes"].get("rate_limited") == 1
    assert data["outcomes"].get("busy") == 1


def test_dashboard_confirmed_starts_includes_callback(tmp_path):
    db_path = tmp_path / "pacer.sqlite"
    clock, cfg, store, *_ = setup(db_path)
    today = clock.now().date().isoformat()
    now_iso = clock.now().isoformat()

    with store.transaction():
        store.db.execute("""INSERT INTO call_attempts(borrower_id, attempt_no, started_at, outcome, state, day, charged)
                            VALUES (1, 1, ?, 'callback', 'finished', ?, 1)""", (now_iso, today))

    store.db.close()

    data = fetch_telemetry(db_path, lender_id="LENDER_A", now=clock.now())
    assert data["starts_today"] == 1
    assert data["outcomes"].get("callback") == 1

