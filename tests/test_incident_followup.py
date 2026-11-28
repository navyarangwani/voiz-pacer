import asyncio
import io
import json
import subprocess
import sys
import time
from datetime import timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pacer import health
from pacer.protection import TaskProtection
from pacer.scheduler import QueueItem, Scheduler
from pacer.store import Store
from test_dispatcher import setup


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("offset, hours", [(timezone.utc, 2), (timezone(timedelta(hours=-10)), 22)])
def test_future_due_in_different_offset(tmp_path, legacy, offset, hours):
    async def run():
        db = tmp_path / "campaign.sqlite"
        clock, cfg, store, queue, vendor, _, dispatcher = setup(db)
        due = clock.now() + timedelta(hours=hours)
        stamp = due.astimezone(offset).isoformat()
        row = dict(store.snapshot()[0], id=3, next_attempt_at=stamp)
        store.seed([row])
        if legacy:
            with store.transaction():
                store.db.execute("UPDATE borrowers SET next_attempt_at=? WHERE id=3", (stamp,))
                store.db.execute("PRAGMA user_version=0")
            store.db.close()
            store = Store(clock, db)
            dispatcher.store = store
        with store.transaction():
            store.db.execute("UPDATE borrowers SET status='done' WHERE id=1")
        scheduler = Scheduler("test", store, queue, clock, cfg)
        assert await scheduler.tick() == 0
        await dispatcher.handle(QueueItem(3, clock.now()))
        assert vendor.calls == 0
        clock.at = due
        assert await scheduler.tick() == 1
        await dispatcher.handle(queue.get_nowait())
        assert vendor.calls == 1
        store.db.close()
    asyncio.run(run())


def test_naive_due_batch_rolls_back():
    clock, _, store, *_ = setup()
    row = store.snapshot()[0]
    with pytest.raises(ValueError):
        store.seed([dict(row, id=3), dict(row, id=4, next_attempt_at="2026-11-24T12:00:00")])
    assert len(store.snapshot()) == 2


@pytest.mark.parametrize("hour,pending,paused,stale,expected", [
    (10, True, False, True, 1), (10, False, False, False, 0),
    (20, True, False, False, 0), (10, True, True, False, 0)])
def test_service_health_sample(tmp_path, monkeypatch, hour, pending, paused, stale, expected):
    async def run():
        clock, cfg, store, *_ = setup()
        clock.at = clock.at.replace(hour=hour)
        if not pending:
            with store.transaction():
                store.db.execute("UPDATE borrowers SET status='done'")
        store.set_paused(cfg.lender_id, paused)
        event = asyncio.Event()
        observed = {}
        def record(values, lender):
            observed.update(values)
            event.set()
        monkeypatch.setattr(health, "publish", record)
        path = tmp_path / "heartbeat"
        scheduler = SimpleNamespace(last_success=time.monotonic() - (120 if stale else 0))
        vendor = SimpleNamespace(cdrs=[], rate_limited=0)
        observer = asyncio.create_task(health.monitor(store, vendor, cfg, scheduler, [], path, clock))
        await asyncio.wait_for(event.wait(), 2)
        assert observed["DemandWithoutStarts"] == expected
        assert health.healthy(path, time.time()) == (not stale)
        assert not health.healthy(path, time.time() + 200)
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
    asyncio.run(run())


def test_ecs_cohort_is_bounded_and_confirmed_before_dial(monkeypatch):
    async def run():
        clock, cfg, store, queue, vendor, _, dispatcher = setup()
        events = []
        now = [0]
        protection = TaskProtection("http://test", lambda: now[0])
        async def agent(enabled):
            events.append((enabled, vendor.calls))
        monkeypatch.setattr(protection, "_set", agent)
        dispatcher.protection = protection
        assert await protection.acquire()
        now[0] = 121
        await dispatcher.handle(QueueItem(1, clock.now()))
        assert vendor.calls == 0
        await protection.release()
        await dispatcher.handle(QueueItem(1, clock.now()))
        assert events == [(True, 0), (False, 0), (True, 0), (False, 1)]
    asyncio.run(run())


def test_protection_refusal_prevents_submission(monkeypatch):
    async def run():
        clock, _, store, _, vendor, slots, dispatcher = setup()
        protection = TaskProtection("http://test")
        async def denied(enabled):
            raise RuntimeError("agent unavailable")
        monkeypatch.setattr(protection, "_set", denied)
        dispatcher.protection = protection
        with pytest.raises(RuntimeError):
            await dispatcher.handle(QueueItem(1, clock.now()))
        assert vendor.calls == 0 and slots.free == 1
        assert await store.get(1) and not store.attempts_snapshot()
    asyncio.run(run())


def test_replacement_reconciles_after_abrupt_process_exit(tmp_path):
    root = Path(__file__).resolve().parents[1]
    ledger = tmp_path / "shared.sqlite"
    receipts = tmp_path / "carrier.txt"
    # Child accepts one synthetic call then disappears before finalizing its ledger.
    child = """
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, 'tests')
from test_dispatcher import setup
from pacer.scheduler import QueueItem
class Carrier:
    async def dial(self, borrower_id, phone):
        Path(sys.argv[2]).write_text('accepted')
        os._exit(23)
async def run():
    clock, cfg, store, queue, vendor, slots, dispatcher = setup(sys.argv[1], Carrier())
    await dispatcher.handle(QueueItem(1, clock.now()))
asyncio.run(run())
"""
    result = subprocess.run([sys.executable, "-c", child, str(ledger), str(receipts)],
                            cwd=root, timeout=10)
    assert result.returncode == 23 and receipts.read_text() == "accepted"
    async def replace():
        clock, cfg, _, _, vendor, _, dispatcher = setup()
        store = Store(clock, ledger)
        dispatcher.store = store
        clock.at += timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s + 1)
        assert store.recover_expired(cfg.lender_id)["held"] == 1
        await dispatcher.handle(QueueItem(1, clock.now()))
        attempt = store.attempts_snapshot()[0]
        assert attempt["channel_held"] and vendor.calls == 0
        assert await store.reconcile_attempt(attempt["id"], "ptp", "carrier-final", cfg)
        await dispatcher.handle(QueueItem(1, clock.now(), version=(await store.get(1)).version))
        assert vendor.calls == 0 and (await store.get(1)).status == "done"
        store.db.close()
    asyncio.run(replace())


@pytest.mark.parametrize("confirmed", [True, False])
def test_agent_acknowledgement_is_required(monkeypatch, confirmed):
    def reply(request, timeout):
        assert request.full_url == "http://agent/task-protection/v1/state"
        assert request.method == "PUT" and timeout > 0
        assert json.loads(request.data) == {"ProtectionEnabled": True, "ExpiresInMinutes": 15}
        payload = {"protection": {"ProtectionEnabled": True}} if confirmed else {"failure": {}}
        return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr("pacer.protection.urlopen", reply)
    protection = TaskProtection("http://agent")
    if confirmed:
        assert asyncio.run(protection.acquire()) and protection.active == 1
    else:
        with pytest.raises(RuntimeError):
            asyncio.run(protection.acquire())
        assert protection.active == 0


def test_metric_envelope_matches_alarm_dimensions(monkeypatch):
    records = []
    logger = SimpleNamespace(info=lambda msg: records.append(json.loads(msg)))
    monkeypatch.setattr(health, "logging", SimpleNamespace(getLogger=lambda name: logger))
    health.publish({"DemandWithoutStarts": 1}, "LENDER_A")
    record, = records
    declaration, = record["_aws"]["CloudWatchMetrics"]
    assert declaration == {"Namespace": "VOIZ/Pacer", "Dimensions": [["Lender"]],
                           "Metrics": [{"Name": "DemandWithoutStarts"}]}
    assert record["Lender"] == "LENDER_A" and record["DemandWithoutStarts"] == 1
