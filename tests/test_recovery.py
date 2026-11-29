"""Recovery, independent dispatchers and orderly shutdown regressions.

These tests are prepared for the next requested verification run.
"""
import asyncio
from datetime import timedelta
import sqlite3

import pytest

from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.main import run_service
from pacer.scheduler import QueueItem, Scheduler
from pacer.slots import SlotPool
from pacer.store import EvidenceConflict, Store
from pacer.telephony import CallResult
from test_dispatcher import Clock, Vendor, setup


def test_two_connections_claim_once(tmp_path):
    async def run():
        clock, cfg, first, queue, vendor, slots, dispatcher = setup(tmp_path / "pacer.sqlite")
        second = Store(clock, tmp_path / "pacer.sqlite")
        try:
            other = Dispatcher(second, queue, vendor, SlotPool(1), clock, cfg)
            await asyncio.gather(dispatcher.handle(QueueItem(1, clock.now())),
                                 other.handle(QueueItem(1, clock.now())))
            assert vendor.calls == 1
            assert (await second.get(1)).attempts == 1
        finally:
            first.db.close()
            second.db.close()
    asyncio.run(run())


def test_expired_claim_releases_but_submitted_call_stays_held():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        clock.at += timedelta(seconds=cfg.claim_lease_s + 1)
        assert store.recover_expired() == {"released": 1, "held": 0}
        assert await store.begin_submission(claim, cfg) is None
        b = await store.get(1)
        claim = await store.claim_due_attempt(QueueItem(1, clock.now(), version=b.version), cfg)
        assert (await store.begin_submission(claim, cfg))[0]
        clock.at += timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s + 1)
        assert store.recover_expired() == {"released": 0, "held": 1}
        assert (await store.get(1)).status == "review"
        assert store.attempts_snapshot()[-1]["channel_held"] == 1
        assert await store.reconcile_attempt(claim, "not_placed", "carrier-query-001", cfg)
        assert not await store.reconcile_attempt(claim, "not_placed", "carrier-query-001", cfg)
        assert (await store.get(1)).status == "pending"
        assert (await store.get(1)).attempts == 0
        assert store.attempts_snapshot()[-1]["channel_held"] == 0
    asyncio.run(run())


def test_failed_completion_keeps_durable_intent():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        store.db.execute("""CREATE TRIGGER reject_completion BEFORE UPDATE OF ended_at ON call_attempts
                            BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            await dispatcher.handle(QueueItem(1, clock.now()))
        assert vendor.calls == 1
        assert slots.free == 1
        assert store.attempts_snapshot()[0]["state"] == "submitting"
        await dispatcher.handle(QueueItem(1, clock.now()))
        assert vendor.calls == 1
    asyncio.run(run())


def test_shared_capacity_and_rate_survive_reopening_store(tmp_path):
    async def run():
        clock, cfg, first, queue, vendor, slots, dispatcher = setup(tmp_path / "pacer.sqlite")
        cfg = PacerConfig(max_concurrency=1)
        first.seed([dict(id=3, lender_id="LENDER_A", name="Test", phone="test", amount_due=1,
                         next_attempt_at=clock.now().isoformat())])
        a = await first.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        assert (await first.begin_submission(a, cfg))[0]
        first.db.close()
        second = Store(clock, tmp_path / "pacer.sqlite")
        try:
            b = await second.claim_due_attempt(QueueItem(3, clock.now()), cfg)
            assert (await second.begin_submission(b, cfg))[0] is False
            await second.finish_attempt(a, "busy", cfg)
            assert (await second.begin_submission(b, cfg))[0] is False
            clock.at += timedelta(seconds=3)
            assert (await second.begin_submission(b, cfg))[0]
        finally:
            second.db.close()
    asyncio.run(run())


def test_delayed_permission_and_pause_stop_vendor_submission():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        assert (await store.begin_submission(claim, cfg))[0]
        clock.at += timedelta(seconds=cfg.grant_lifetime_s + 1)
        assert not store.submission_allowed(claim, cfg)
        await store.finish_attempt(claim, "cancelled", cfg)
        store.set_paused(cfg.lender_id, True)
        b = await store.get(1)
        await dispatcher.handle(QueueItem(1, clock.now(), version=b.version))
        assert vendor.calls == 0
        assert await Scheduler("test", store, queue, clock, cfg).tick() == 0
    asyncio.run(run())


def test_legacy_ptp_and_counter_recovery(tmp_path):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "old.sqlite")
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=3,status='in_progress' WHERE id=1")
        store.db.close()
        store = Store(clock, tmp_path / "old.sqlite")
        try:
            assert (await store.get(1)).status == "review"
            evidence = dict(reference="cdr-export-001", borrower_id=1, day=clock.now().date().isoformat(),
                            complete=True, lender_id=cfg.lender_id,
                            calls=[dict(vendor_call_id="call-001", started_at=clock.now().isoformat(),
                                        outcome="ptp")])
            store.set_paused(cfg.lender_id, True)
            assert store.reconcile_legacy(evidence, cfg)
            assert not store.reconcile_legacy(evidence, cfg)
            b = await store.get(1)
            assert (b.status, b.attempts, b.last_outcome) == ("done", 1, "ptp")
            store.set_paused(cfg.lender_id, False)
            other = Dispatcher(store, queue, vendor, SlotPool(1), clock, cfg)
            await other.handle(QueueItem(1, clock.now()))
            assert vendor.calls == 0
        finally:
            store.db.close()
    asyncio.run(run())


def test_legacy_ptp_hidden_by_later_busy_is_preserved(tmp_path):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "old.sqlite")
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=3,status='pending',last_outcome='busy' WHERE id=1")
            store.db.execute("""INSERT INTO call_attempts(borrower_id,attempt_no,started_at,outcome)
                                VALUES (1,1,?,'ptp')""", (clock.now().isoformat(),))
        store.db.close()
        reopened = Store(clock, tmp_path / "old.sqlite")
        try:
            b = await reopened.get(1)
            assert (b.status, b.last_outcome) == ("done", "ptp")
        finally:
            reopened.db.close()
    asyncio.run(run())


def test_unknown_attempt_cannot_be_overwritten_by_ordinary_completion():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        attempt = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        assert (await store.begin_submission(attempt, cfg))[0]
        await store.finish_attempt(attempt, "unknown", cfg)
        assert not await store.finish_attempt(attempt, "busy", cfg)
        b = await store.get(1)
        assert b.status == "review"
        assert store.attempts_snapshot()[0]["outcome"] == "unknown"
    asyncio.run(run())


def test_legacy_recovery_imports_over_cap_and_prevents_further_calls(tmp_path):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "overcap.sqlite")
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=4,status='in_progress' WHERE id=1")
        store.db.close()
        store = Store(clock, tmp_path / "overcap.sqlite")
        try:
            evidence = dict(
                reference="cdr-export-overcap", borrower_id=1,
                day=clock.now().date().isoformat(), complete=True, lender_id=cfg.lender_id,
                calls=[dict(vendor_call_id=f"call-{number}",
                            started_at=clock.now().isoformat(), outcome="busy")
                       for number in range(1, 5)],
            )
            store.set_paused(cfg.lender_id, True)
            assert store.reconcile_legacy(evidence, cfg)
            assert not store.reconcile_legacy(evidence, cfg)
            b = await store.get(1)
            assert b.attempts == 4
            assert len(store.attempts_snapshot()) == 4
            assert b.next_attempt_at == (clock.now() + timedelta(days=1)).replace(hour=8).isoformat()
            assert store.recovery_violation_counts(cfg.lender_id) == {"daily_attempt_cap_exceeded": 1}
            assert store.recovery_violation_counts("LENDER_B") == {}
            store.set_paused(cfg.lender_id, False)
            other = Dispatcher(store, queue, vendor, SlotPool(1), clock, cfg)
            await other.handle(QueueItem(1, clock.now(), version=b.version))
            assert vendor.calls == 0
        finally:
            store.db.close()
    asyncio.run(run())


@pytest.mark.parametrize("hour,minute,second,violations", [
    (7, 59, 0, {"outside_calling_window": 1}),
    (8, 0, 0, {}),
    (18, 59, 58, {}),
    (19, 0, 0, {"outside_calling_window": 1}),
    (19, 20, 0, {"outside_calling_window": 1}),
])
def test_legacy_recovery_imports_historical_start_times(tmp_path, hour, minute, second, violations):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "historical.sqlite")
        # Every supplied CDR is in the past, isolating the calling-window behavior.
        clock.at = clock.at.replace(hour=20)
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=1,status='in_progress' WHERE id=1")
        store.db.close()
        store = Store(clock, tmp_path / "historical.sqlite")
        try:
            recorded_start = clock.now().replace(hour=hour, minute=minute, second=second)
            evidence = dict(
                reference="cdr-export-historical", borrower_id=1,
                day=recorded_start.date().isoformat(), complete=True, lender_id=cfg.lender_id,
                calls=[dict(vendor_call_id="call-historical",
                            started_at=recorded_start.isoformat(), outcome="busy")],
            )
            store.set_paused(cfg.lender_id, True)
            assert store.reconcile_legacy(evidence, cfg)
            assert store.recovery_violation_counts(cfg.lender_id) == violations
            attempt = store.attempts_snapshot()[0]
            assert (attempt["started_at"], attempt["charged"]) == (recorded_start.isoformat(), 1)
            assert (await store.get(1)).attempts == 1
        finally:
            store.db.close()
    asyncio.run(run())


def test_historical_violation_preserves_ptp_after_restart(tmp_path):
    async def run():
        path = tmp_path / "ptp.sqlite"
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(path)
        clock.at = clock.at.replace(hour=20)
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=4,status='pending',last_outcome='busy' WHERE id=1")
            store.db.execute("""INSERT INTO call_attempts(borrower_id,attempt_no,started_at,outcome)
                                VALUES (1,1,?,'ptp')""",
                             (clock.now().replace(hour=18).isoformat(),))
        store.db.close()
        store = Store(clock, path)
        try:
            # No PTP in the supplied export. The existing PTP must still survive.
            evidence = dict(
                reference="cdr-export-ptp", borrower_id=1,
                day=clock.now().date().isoformat(), complete=True, lender_id=cfg.lender_id,
                calls=[dict(vendor_call_id=f"historical-{number}",
                            started_at=clock.now().replace(hour=19, minute=number).isoformat(),
                            outcome="busy") for number in range(4)],
            )
            store.set_paused(cfg.lender_id, True)
            assert store.reconcile_legacy(evidence, cfg)
            assert len(store.attempts_snapshot()) == 5  # Original history plus verified export.
            store.set_paused(cfg.lender_id, False)
        finally:
            store.db.close()
        store = Store(clock, path)
        try:
            b = await store.get(1)
            assert (b.status, b.last_outcome, b.attempts) == ("done", "ptp", 4)
            assert store.recovery_violation_counts(cfg.lender_id) == {
                "daily_attempt_cap_exceeded": 1, "outside_calling_window": 4}
            clock.at = (clock.at + timedelta(days=1)).replace(hour=10)
            other = Dispatcher(store, queue, vendor, SlotPool(1), clock, cfg)
            await other.handle(QueueItem(1, clock.now(), version=b.version))
            assert vendor.calls == 0
        finally:
            store.db.close()
    asyncio.run(run())


@pytest.mark.parametrize("invalid", [
    "duplicate", "future", "naive", "wrong_day", "unknown_outcome",
    "incomplete", "wrong_lender", "unpaused",
])
def test_legacy_recovery_still_rejects_invalid_evidence(tmp_path, invalid):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "invalid.sqlite")
        clock.at = clock.at.replace(hour=20)
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=1,status='in_progress' WHERE id=1")
        store.db.close()
        store = Store(clock, tmp_path / "invalid.sqlite")
        try:
            store.set_paused(cfg.lender_id, invalid != "unpaused")
            call = dict(vendor_call_id="call-001",
                        started_at=clock.now().replace(hour=19, minute=20).isoformat(), outcome="busy")
            evidence = dict(reference="invalid-export", borrower_id=1,
                            day=clock.now().date().isoformat(), complete=True,
                            lender_id=cfg.lender_id, calls=[call])
            if invalid == "duplicate":
                evidence["calls"].append(dict(call))
            elif invalid == "future":
                call["started_at"] = clock.now().replace(hour=21).isoformat()
            elif invalid == "naive":
                call["started_at"] = clock.now().replace(tzinfo=None).isoformat()
            elif invalid == "wrong_day":
                call["started_at"] = (clock.now() - timedelta(days=1)).isoformat()
            elif invalid == "unknown_outcome":
                call["outcome"] = "unknown"
            elif invalid == "incomplete":
                evidence["complete"] = False
            elif invalid == "wrong_lender":
                evidence["lender_id"] = "LENDER_B"
            before = store.snapshot()
            with pytest.raises(ValueError):
                store.reconcile_legacy(evidence, cfg)
            assert store.snapshot() == before
            assert store.attempts_snapshot() == []
            assert store.recovery_violation_counts(cfg.lender_id) == {}
        finally:
            store.db.close()
    asyncio.run(run())


def test_legacy_recovery_rolls_back_when_flag_write_fails(tmp_path):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(tmp_path / "rollback.sqlite")
        clock.at = clock.at.replace(hour=20)
        with store.transaction():
            store.db.execute("UPDATE borrowers SET attempts=1,status='in_progress' WHERE id=1")
        store.db.close()
        store = Store(clock, tmp_path / "rollback.sqlite")
        try:
            store.set_paused(cfg.lender_id, True)
            store.db.execute("""CREATE TRIGGER reject_violation BEFORE INSERT ON recovery_violations
                                BEGIN SELECT RAISE(ABORT,'injected'); END""")
            evidence = dict(reference="rollback-export", borrower_id=1,
                            day=clock.now().date().isoformat(), complete=True, lender_id=cfg.lender_id,
                            calls=[dict(vendor_call_id="call-001",
                                        started_at=clock.now().replace(hour=19, minute=20).isoformat(),
                                        outcome="busy")])
            before = store.snapshot()
            with pytest.raises(sqlite3.IntegrityError):
                store.reconcile_legacy(evidence, cfg)
            assert store.snapshot() == before
            assert store.attempts_snapshot() == []
            assert store.db.execute("SELECT COUNT(*) FROM recovery_evidence").fetchone()[0] == 0
        finally:
            store.db.close()
    asyncio.run(run())


def test_drain_finishes_active_call_and_leaves_backlog():
    async def run():
        entered = asyncio.Event()
        finish = asyncio.Event()
        class ControlledVendor(Vendor):
            async def dial(self, borrower_id, phone):
                self.calls += 1
                entered.set()
                await finish.wait()
                return CallResult("ptp", 1)
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(vendor=ControlledVendor())
        cfg = PacerConfig(workers=1, max_concurrency=1)
        queue.put_nowait(QueueItem(1, clock.now()))
        for _ in range(10):
            queue.put_nowait(QueueItem(1, clock.now()))
        stop = asyncio.Event()
        service = asyncio.create_task(run_service(store, queue, vendor, clock, cfg, stop, run_scheduler=False))
        await entered.wait()
        stop.set()
        await asyncio.sleep(0)
        finish.set()
        await service
        assert vendor.calls == 1
        assert queue.qsize() == 10
        assert (await store.get(1)).status == "done"
    asyncio.run(run())

def test_legacy_evidence_reference_conflict_survives_restart(tmp_path):
    path = tmp_path / "ledger.sqlite"
    clock, cfg, store, *_ = setup(path)
    with store.transaction():
        store.db.execute("UPDATE borrowers SET status='review' WHERE id=1")
    store.set_paused(cfg.lender_id, True)
    evidence = dict(reference="export-1", complete=True, lender_id=cfg.lender_id,
                    borrower_id=1, day=clock.now().date().isoformat(), calls=[])
    assert store.reconcile_legacy(evidence, cfg)
    store.db.close()
    store = Store(clock, path)
    assert not store.reconcile_legacy(evidence, cfg)
    evidence["calls"] = [dict(vendor_call_id="a", started_at=clock.now().isoformat(), outcome="ptp")]
    before = store.snapshot()
    with pytest.raises(EvidenceConflict):
        store.reconcile_legacy(evidence, cfg)
    assert store.snapshot() == before and store.attempts_snapshot() == []
    with store.transaction():
        store.db.execute("UPDATE recovery_evidence SET digest=NULL")
    with pytest.raises(EvidenceConflict):
        store.reconcile_legacy(dict(evidence, calls=[]), cfg)
    store.db.close()


def test_ptp_scope_for_two_ids_sharing_a_phone():
    async def run():
        clock, cfg, store, _, vendor, _, dispatcher = setup()
        store.seed([dict(store.snapshot()[0], id=3)])
        await dispatcher.handle(QueueItem(1, clock.now()))
        clock.at += timedelta(seconds=4)
        await dispatcher.handle(QueueItem(3, clock.now()))
        assert vendor.calls == 2
        assert (await store.get(1)).last_outcome == (await store.get(3)).last_outcome == "ptp"
    asyncio.run(run())


def test_equivalent_legacy_exports_and_operator_conflict(tmp_path):
    import json
    import subprocess
    import sys
    from datetime import timezone

    path = tmp_path / "legacy.sqlite"
    clock, cfg, store, *_ = setup(path)
    with store.transaction():
        store.db.execute("UPDATE borrowers SET status='review' WHERE id=1")
    store.set_paused(cfg.lender_id, True)
    calls = [dict(vendor_call_id=i, started_at=clock.now().isoformat(), outcome="busy")
             for i in ("first", "second")]
    evidence = dict(reference="ledger", complete=True, borrower_id=1, day=clock.now().date().isoformat(),
                    lender_id=cfg.lender_id, kind="legacy", calls=calls)
    assert store.reconcile_legacy(evidence, cfg)
    utc = clock.now().astimezone(timezone.utc).isoformat()
    assert not store.reconcile_legacy(dict(evidence, calls=[dict(c, started_at=utc)
                                      for c in reversed(calls)]), cfg)
    store.db.close()
    calls[0]["outcome"] = "ptp"
    payload = tmp_path / "evidence.json"
    payload.write_text(json.dumps(evidence))
    result = subprocess.run([sys.executable, "-m", "pacer.admin", "reconcile", "--apply",
                             "--store", str(path), "--evidence", str(payload)],
                            capture_output=True, text=True)
    assert result.returncode == 3 and "Evidence conflict" in result.stderr


def test_reconcile_legacy_multi_day_with_prior_ptp_and_idempotency(tmp_path):
    path = tmp_path / "multi_legacy.sqlite"
    clock, cfg, store, *_ = setup(path)
    now = clock.now()
    yesterday = now - timedelta(days=1)
    
    # Simulate legacy borrower with attempts recorded across multiple days
    with store.transaction():
        store.db.execute("UPDATE borrowers SET status='review', attempts=2 WHERE id=1")
        store.db.execute("INSERT INTO call_attempts(borrower_id, attempt_no, started_at, state) VALUES (1, 1, ?, 'legacy')",
                         (yesterday.isoformat(),))
        store.db.execute("INSERT INTO call_attempts(borrower_id, attempt_no, started_at, state) VALUES (1, 2, ?, 'legacy')",
                         (now.isoformat(),))
    
    store.set_paused(cfg.lender_id, True)

    # Multi-day carrier ledger covering both days, with a PTP on day 1
    calls = [
        dict(vendor_call_id="call-day1", started_at=yesterday.isoformat(), outcome="ptp"),
        dict(vendor_call_id="call-day2", started_at=now.isoformat(), outcome="busy"),
    ]
    evidence = dict(
        reference="multi-day-cdr-001",
        borrower_id=1,
        complete=True,
        lender_id=cfg.lender_id,
        multi_day=True,
        calls=calls,
    )

    # First ingestion succeeds atomically
    assert store.reconcile_legacy(evidence, cfg) is True

    # Borrower status must reflect terminal PTP even though day 2 had busy
    b = store.db.execute("SELECT * FROM borrowers WHERE id=1").fetchone()
    assert b["status"] == "done"
    assert b["last_outcome"] == "ptp"
    # Today's attempt count should be 1 (from day 2), not 2
    assert b["attempts"] == 1
    assert b["attempt_day"] == now.date().isoformat()

    # Replay of identical evidence is idempotent (returns False)
    assert store.reconcile_legacy(evidence, cfg) is False

    # Conflicting evidence under same reference raises EvidenceConflict
    conflicting = dict(evidence, calls=[dict(calls[0], outcome="refused"), calls[1]])
    with pytest.raises(EvidenceConflict):
        store.reconcile_legacy(conflicting, cfg)

    store.db.close()


def test_reconcile_legacy_multi_day_covered_day_zero_carrier_calls(tmp_path):
    path = tmp_path / "zero_calls.sqlite"
    clock, cfg, store, *_ = setup(path)
    now = clock.now()
    yesterday = now - timedelta(days=1)
    
    # Simulate legacy borrower with attempts on day 1 (yesterday) and day 2 (today) in local DB
    with store.transaction():
        store.db.execute("UPDATE borrowers SET status='review', attempts=2 WHERE id=1")
        store.db.execute("INSERT INTO call_attempts(borrower_id, attempt_no, started_at, state) VALUES (1, 1, ?, 'legacy')",
                         (yesterday.isoformat(),))
        store.db.execute("INSERT INTO call_attempts(borrower_id, attempt_no, started_at, state) VALUES (1, 2, ?, 'legacy')",
                         (now.isoformat(),))
    
    store.set_paused(cfg.lender_id, True)

    # Carrier evidence ledger explicitly covers both yesterday and today in 'days',
    # but has ZERO calls for yesterday (e.g. proof that call on day 1 never hit carrier)
    calls = [
        dict(vendor_call_id="call-today-001", started_at=now.isoformat(), outcome="busy"),
    ]
    evidence = dict(
        reference="carrier-zero-calls-day1",
        borrower_id=1,
        complete=True,
        lender_id=cfg.lender_id,
        days=[yesterday.date().isoformat(), now.date().isoformat()],
        calls=calls,
    )

    # Must succeed without rejecting the covered date that had zero carrier calls
    assert store.reconcile_legacy(evidence, cfg) is True

    b = store.db.execute("SELECT * FROM borrowers WHERE id=1").fetchone()
    assert b["status"] == "pending"
    assert b["attempts"] == 1
    assert b["attempt_day"] == now.date().isoformat()

    store.db.close()

