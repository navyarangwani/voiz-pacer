import asyncio
from argparse import Namespace
import json
import sqlite3

from pacer.admin import execute
from pacer.clock import IST
from test_dispatcher import setup


def test_status_preview_preserves_original_database(tmp_path):
    async def run():
        path = tmp_path / "campaign.sqlite"
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(path)
        store.db.close()
        before = path.read_bytes()
        args = Namespace(store=str(path), apply=False, lender=cfg.lender_id, command="pause", evidence=None)
        result = await execute(args)
        assert result["paused"] is True
        assert result["applied"] is False
        assert path.read_bytes() == before
        text = json.dumps(result)
        for private in ("PRIVATE NAME", "9876543210", "54321"):
            assert private not in text
        args.apply = True
        await execute(args)
        args.apply = False
        args.command = "status"
        assert (await execute(args))["paused"] is True
    asyncio.run(run())


def test_original_schema_can_be_previewed_without_migration_on_disk(tmp_path):
    async def run():
        path = tmp_path / "legacy.sqlite"
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE borrowers (
                id INTEGER PRIMARY KEY,lender_id TEXT,name TEXT,phone TEXT,amount_due INTEGER,
                status TEXT,attempts INTEGER,next_attempt_at TEXT,last_outcome TEXT);
            CREATE TABLE call_attempts (
                id INTEGER PRIMARY KEY,borrower_id INTEGER,attempt_no INTEGER,
                started_at TEXT,ended_at TEXT,outcome TEXT);
            INSERT INTO borrowers VALUES
                (1,'LENDER_A','PRIVATE NAME','9876543210',54321,
                 'in_progress',3,'2026-11-24T10:00:00+05:30',NULL);
        """)
        db.close()
        before = path.read_bytes()
        args = Namespace(store=str(path), apply=False, lender="LENDER_A", command="status", evidence=None)
        result = await execute(args)
        assert result["status_counts"] == {"review": 1}
        assert path.read_bytes() == before
    asyncio.run(run())


def test_legacy_violation_preview_and_apply_are_private_and_idempotent(tmp_path):
    async def run():
        from datetime import datetime, timedelta

        path = tmp_path / "incident.sqlite"
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(path)
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=4,status='in_progress' WHERE id=1")
        store.set_paused(cfg.lender_id, True)
        store.db.close()
        started = (datetime.now(IST) - timedelta(days=1)).replace(hour=19, minute=20)
        evidence = {
            "kind": "legacy", "reference": "audit-export-001", "borrower_id": 1,
            "lender_id": cfg.lender_id, "day": started.date().isoformat(), "complete": True,
            "calls": [{"vendor_call_id": f"call-{i}", "started_at": started.isoformat(),
                       "outcome": "busy"} for i in range(4)],
        }
        evidence_path = tmp_path / "evidence.json"
        evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
        args = Namespace(store=str(path), apply=False, lender=cfg.lender_id,
                         command="reconcile", evidence=str(evidence_path))
        before = path.read_bytes()
        expected = {"daily_attempt_cap_exceeded": 1, "outside_calling_window": 4}
        preview = await execute(args)
        assert preview["legacy_policy_violations"] == expected
        assert path.read_bytes() == before
        args.apply = True
        applied = await execute(args)
        assert applied["legacy_policy_violations"] == expected
        assert (await execute(args))["legacy_policy_violations"] == expected
        args.apply = False
        args.command = "status"
        assert (await execute(args))["legacy_policy_violations"] == expected
        for private in ("PRIVATE NAME", "9876543210", "54321", "audit-export-001"):
            assert private not in json.dumps(applied)
    asyncio.run(run())


def test_admin_dashboard_renders_without_pii(tmp_path):
    path = tmp_path / "dash.sqlite"
    clock, cfg, store, queue, vendor, slots, dispatcher = setup(path)
    store.db.close()
    from pacer.dashboard import fetch_telemetry, render_dashboard
    data = fetch_telemetry(path, cfg.lender_id)
    text = render_dashboard(data, cfg.lender_id)
    assert "VOIZ PACER REAL-TIME OPERATIONS DASHBOARD" in text
    assert "Trunk Channels" in text
    assert "REGULATORY INVARIANTS" in text
    for private in ("PRIVATE NAME", "9876543210", "54321"):
        assert private not in text

