"""Exhaustive edge-case validation for the Three Critical Concerns:
1. No sensitive borrower data leakage (PII, numbers, names, amounts in logs/tracebacks).
2. Strict calling window enforcement (No calls after 19:00 IST, closing margin, timezone handling).
3. Zero duplicate calls (Atomic claiming, PTP suppression, daily cap, retry spacing, worker race).
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import pytest

from pacer.clock import IST
from pacer.compliance import can_submit, within_calling_window
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.logging_utils import setup_logging
from pacer.scheduler import QueueItem, Scheduler
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import CallResult, RateLimited, TelephonyError
from sim.report import PHONE_RE


class MockClock:
    def __init__(self, dt):
        self.at = dt
        self.speed = 1.0

    def now(self):
        return self.at

    async def sleep(self, seconds):
        await asyncio.sleep(0)


class MockVendor:
    def __init__(self, outcome="ptp", delay=0):
        self.outcome = outcome
        self.delay = delay
        self.calls = []

    async def dial(self, borrower_id, phone):
        self.calls.append({"borrower_id": borrower_id, "phone": phone})
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return CallResult(self.outcome, 1.0)


def create_env(clock_time, vendor_outcome="ptp", vendor_delay=0):
    clock = MockClock(clock_time)
    cfg = PacerConfig()
    store = Store(clock, ":memory:")
    # Seed 3 synthetic borrowers
    store.seed([
        {"id": 1, "lender_id": "LENDER_A", "name": "Aarav Sharma", "phone": "9876543210", "amount_due": 45000, "next_attempt_at": clock_time.isoformat()},
        {"id": 2, "lender_id": "LENDER_A", "name": "Pooja Patel", "phone": "9123456789", "amount_due": 12000, "next_attempt_at": clock_time.isoformat()},
        {"id": 3, "lender_id": "LENDER_B", "name": "Other Lender", "phone": "9555555555", "amount_due": 30000, "next_attempt_at": clock_time.isoformat()},
    ])
    queue = asyncio.Queue()
    vendor = MockVendor(vendor_outcome, vendor_delay)
    slots = SlotPool(10)
    dispatcher = Dispatcher(store, queue, vendor, slots, clock, cfg)
    return clock, cfg, store, queue, vendor, slots, dispatcher


# ==============================================================================
# CONCERN 1: NO SENSITIVE CALL DATA LEAK (PII, Names, Phones, Debt Amounts)
# ==============================================================================

@pytest.mark.parametrize("error_payload", [
    "Telephony failure for 9876543210 Aarav Sharma INR 45000",
    "SIP 503 Carrier timeout: +919876543210 debt=45000",
    "RateLimited on phone 9123456789 name=Pooja Patel",
])
def test_pii_never_leaks_in_exception_or_error_logs(tmp_path, error_payload):
    """Verify that when the telephony vendor raises errors containing raw PII,
    neither dispatcher error handlers nor application loggers output phone numbers or names."""
    async def run():
        log_path = tmp_path / "pacer_test.log"
        logger = setup_logging(str(log_path))
        dt = datetime(2026, 11, 24, 11, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(
            dt, vendor_outcome=TelephonyError(error_payload)
        )
        try:
            # Handle borrower 1 whose name is 'Aarav Sharma', phone is '9876543210', amount is 45000
            await dispatcher.handle(QueueItem(1, clock.now()))
            
            # Read all generated log output
            content = log_path.read_text(encoding="utf-8")
            
            # Verify structured event codes are logged
            assert "event=submitting" in content or "event=dispatch_failed" in content
            
            # Scan with official Indian phone regex from sim/report.py
            matches = PHONE_RE.findall(content)
            assert matches == [], f"Found raw phone numbers in logs: {matches}"
            
            # Verify borrower name and phone do not appear anywhere in plain text
            assert "Aarav Sharma" not in content
            assert "9876543210" not in content
            assert "45000" not in content
            assert "Pooja Patel" not in content
        finally:
            for h in logger.handlers[:]:
                h.close()
                logger.removeHandler(h)

    asyncio.run(run())


def test_pii_never_leaks_in_worker_unhandled_crash(tmp_path):
    """Verify that if a worker crashes on unexpected exception, tracebacks and logs are redacted."""
    async def run():
        log_path = tmp_path / "crash.log"
        logger = setup_logging(str(log_path))
        dt = datetime(2026, 11, 24, 11, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt)
        
        # Inject an unexpected runtime error that includes sensitive data
        class MaliciousStoreWrapper:
            def __getattr__(self, name):
                if name == "get":
                    raise RuntimeError("Crash on borrower 9876543210 Aarav Sharma")
                return getattr(store, name)

        dispatcher.store = MaliciousStoreWrapper()
        stop = asyncio.Event()
        try:
            await queue.put(QueueItem(1, dt))
            worker_task = asyncio.create_task(dispatcher.worker(0, stop))
            await queue.join()
            stop.set()
            await worker_task
            
            content = log_path.read_text(encoding="utf-8")
            # Must log opaque worker failure without sensitive payload
            assert "event=dispatch_failed" in content
            assert "9876543210" not in content
            assert "Aarav Sharma" not in content
        finally:
            for h in logger.handlers[:]:
                h.close()
                logger.removeHandler(h)

    asyncio.run(run())


# ==============================================================================
# CONCERN 2: STRICT 7 PM IST CALLING RESTRICTION (No Calls After 19:00 IST)
# ==============================================================================

@pytest.mark.parametrize("hour,minute,second,allowed", [
    (7, 59, 59, False),   # 1 second before 08:00 IST -> BLOCKED
    (8, 0, 0, True),      # Exact 08:00:00 IST -> ALLOWED
    (12, 0, 0, True),     # Mid-day 12:00:00 IST -> ALLOWED
    (18, 59, 54, True),   # 6 seconds before 19:00 IST (> 5s closing margin) -> ALLOWED
    (18, 59, 55, False),  # Exactly 5 seconds before 19:00 IST -> BLOCKED by closing margin
    (18, 59, 59, False),  # 1 second before 19:00 IST -> BLOCKED by closing margin
    (19, 0, 0, False),    # Exact 19:00:00 IST -> BLOCKED
    (19, 20, 0, False),   # Reported INC-2411 violation time -> BLOCKED
    (19, 41, 0, False),   # Reported INC-2411 violation time -> BLOCKED
    (23, 59, 59, False),  # Night -> BLOCKED
    (0, 0, 0, False),     # Midnight -> BLOCKED
])
def test_strict_calling_window_boundaries_in_ist(hour, minute, second, allowed):
    """Verify that can_submit enforces the exact calling window including closing margin."""
    cfg = PacerConfig()
    dt = datetime(2026, 11, 24, hour, minute, second, tzinfo=IST)
    assert can_submit(dt, cfg) is allowed


def test_utc_timestamps_correctly_converted_to_ist():
    """Verify that a server running in UTC is correctly evaluated in IST.
    13:29:54 UTC == 18:59:54 IST (Allowed).
    13:30:00 UTC == 19:00:00 IST (Blocked).
    14:11:00 UTC == 19:41:00 IST (Blocked)."""
    cfg = PacerConfig()
    allowed_utc = datetime(2026, 11, 24, 13, 29, 54, tzinfo=timezone.utc)
    blocked_utc_1 = datetime(2026, 11, 24, 13, 30, 0, tzinfo=timezone.utc)
    blocked_utc_2 = datetime(2026, 11, 24, 14, 11, 0, tzinfo=timezone.utc)
    
    assert can_submit(allowed_utc, cfg) is True
    assert can_submit(blocked_utc_1, cfg) is False
    assert can_submit(blocked_utc_2, cfg) is False


def test_call_delayed_at_channel_boundary_crosses_7pm_is_aborted():
    """Critical Edge Case: Borrower is queued at 18:55. Worker waits for a channel slot.
    Channel frees up at 19:00:02 IST.
    The worker must re-verify calling hours immediately before vendor dial and ABORT."""
    async def run():
        start_time = datetime(2026, 11, 24, 18, 55, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(start_time)
        
        # Occupy all slots so worker must wait
        await slots.acquire()
        
        # Worker attempts handle
        task = asyncio.create_task(dispatcher.handle(QueueItem(1, clock.now())))
        await asyncio.sleep(0)
        
        # Clock advances past 19:00 while waiting
        clock.at = datetime(2026, 11, 24, 19, 0, 5, tzinfo=IST)
        
        # Release slot
        slots.release()
        await task
        
        # Ensure zero vendor calls occurred!
        assert len(vendor.calls) == 0
        b = await store.get(1)
        assert b.attempts == 0
        assert b.status == "pending"
    asyncio.run(run())


def test_scheduler_never_enqueues_outside_calling_window():
    """Verify scheduler tick returns 0 and puts nothing in queue outside 08:00-19:00 IST."""
    async def run():
        dt = datetime(2026, 11, 24, 19, 15, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt)
        sched = Scheduler("test-sched", store, queue, clock, cfg)
        
        enqueued = await sched.tick()
        assert enqueued == 0
        assert queue.empty()
    asyncio.run(run())


# ==============================================================================
# CONCERN 3: NO BORROWER CALLED TWICE (Atomic Claiming, PTP, Cap, Dedup)
# ==============================================================================

def test_triple_queue_delivery_produces_exactly_one_call():
    """Edge Case: The exact same queue item is delivered 3 times simultaneously
    to 3 separate concurrent workers."""
    async def run():
        dt = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt)
        other_1 = Dispatcher(store, queue, vendor, slots, clock, cfg)
        other_2 = Dispatcher(store, queue, vendor, slots, clock, cfg)
        
        item = QueueItem(1, dt, version=0)
        
        # 3 workers execute concurrently
        await asyncio.gather(
            dispatcher.handle(item),
            other_1.handle(item),
            other_2.handle(item),
        )
        
        # Deliver one more time sequentially
        await dispatcher.handle(item)
        
        # Assert strictly ONE call was made
        assert len(vendor.calls) == 1
        assert vendor.calls[0]["borrower_id"] == 1
        b = await store.get(1)
        assert b.status == "done"
        assert b.attempts == 1
    asyncio.run(run())


def test_ten_concurrent_workers_claiming_same_borrower_race():
    """Edge Case: 10 concurrent workers all race to claim the same borrower at the exact same moment."""
    async def run():
        dt = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt)
        workers = [Dispatcher(store, queue, vendor, slots, clock, cfg) for _ in range(10)]
        item = QueueItem(1, dt, version=0)
        
        # All 10 race together
        await asyncio.gather(*(w.handle(item) for w in workers))
        
        assert len(vendor.calls) == 1
        b = await store.get(1)
        assert b.status == "done"
        assert b.attempts == 1
    asyncio.run(run())


def test_post_ptp_suppression_is_absolute_even_with_delayed_busy():
    """Critical Incident Scenario:
    1. Borrower confirms PTP on Call 1.
    2. A delayed/stale 'busy' webhook arrives afterward for that attempt.
    3. An old queue item arrives asking to dial the borrower again.
    Outcome: Both events stored in history, borrower remains 'done' (PTP), ZERO further dials."""
    async def run():
        dt = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt, vendor_outcome="ptp")
        
        # Place Call 1 -> Result: PTP
        item = QueueItem(1, dt, version=0)
        await dispatcher.handle(item)
        
        assert len(vendor.calls) == 1
        b = await store.get(1)
        assert b.status == "done"
        assert b.last_outcome == "ptp"
        
        # Late busy outcome arrives for the attempt
        attempts = store.attempts_snapshot()
        assert len(attempts) == 1
        attempt_id = attempts[0]["id"]
        
        # Simulate delayed out-of-order 'busy' callback
        await store.finish_attempt(attempt_id, "busy", cfg)
        
        # Verify borrower status is still protected as PTP
        b_after = await store.get(1)
        assert b_after.status == "done"
        assert b_after.last_outcome == "ptp"
        
        # Try to deliver old queue item or new queue item
        await dispatcher.handle(QueueItem(1, dt, version=b_after.version))
        await dispatcher.handle(QueueItem(1, dt, version=0))
        
        # Verify STILL exactly 1 call was placed
        assert len(vendor.calls) == 1
    asyncio.run(run())


def test_daily_attempt_cap_strictly_enforced_at_three():
    """Verify borrower cannot be called more than 3 times in a single IST calling day."""
    async def run():
        dt = datetime(2026, 11, 24, 8, 30, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(dt, vendor_outcome="busy")
        
        # Make 3 valid attempts (spaced out)
        for i in range(3):
            b = await store.get(1)
            clock.at = datetime.fromisoformat(b.next_attempt_at)
            item = QueueItem(1, clock.now(), version=b.version)
            await dispatcher.handle(item)
            assert len(vendor.calls) == i + 1
        
        b3 = await store.get(1)
        assert b3.attempts == 3
        # Next attempt must be scheduled for the NEXT DAY at 08:00 IST
        next_dt = datetime.fromisoformat(b3.next_attempt_at).astimezone(IST)
        assert next_dt.date() == dt.date() + timedelta(days=1)
        assert next_dt.hour == 8
        assert next_dt.minute == 0
        
        # Attempt a 4th call today
        await dispatcher.handle(QueueItem(1, clock.now(), version=b3.version))
        
        # Still exactly 3 calls!
        assert len(vendor.calls) == 3
    asyncio.run(run())


def test_vendor_429_does_not_consume_attempt_and_enforces_backoff():
    """Verify HTTP 429 does not charge borrower attempt and prevents immediate redial."""
    async def run():
        dt = datetime(2026, 11, 24, 9, 0, tzinfo=IST)
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(
            dt, vendor_outcome=RateLimited("429 Too Many Requests")
        )
        
        item = QueueItem(1, dt, version=0)
        await dispatcher.handle(item)
        
        # Vendor was called once, returned 429
        assert len(vendor.calls) == 1
        
        b = await store.get(1)
        # Attempts NOT incremented!
        assert b.attempts == 0
        assert b.status == "pending"
        # Must be backed off by vendor_retry_s (60s)
        assert datetime.fromisoformat(b.next_attempt_at) >= dt + timedelta(seconds=60)
        
        # Immediate redial attempt is rejected
        await dispatcher.handle(QueueItem(1, dt, version=b.version))
        assert len(vendor.calls) == 1  # No second call!
    asyncio.run(run())


def test_carrier_hang_timeout_moves_to_review_and_blocks_redial():
    """Verify that a hung call times out, marks borrower in 'review', and prevents redials."""
    async def run():
        dt = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
        # Simulate hang by sleeping beyond timeout
        clock, cfg, store, queue, vendor, slots, dispatcher = create_env(
            dt, vendor_outcome="ptp", vendor_delay=1000
        )
        cfg.dial_timeout_s = 5  # 5 second timeout for test
        
        task = asyncio.create_task(dispatcher.handle(QueueItem(1, dt, version=0)))
        await asyncio.sleep(0.01)
        task.cancel()  # Simulates timeout / cancellation
        
        with pytest.raises(asyncio.CancelledError):
            await task
            
        b = await store.get(1)
        assert b.status == "review"
        
        # Subsequent redial attempt must be ignored while in review
        await dispatcher.handle(QueueItem(1, dt, version=b.version))
        # Vendor was dialed once during the hung call, no second dial
        assert len(vendor.calls) == 1
    asyncio.run(run())
