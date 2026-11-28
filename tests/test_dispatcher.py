import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from pacer.clock import IST
from pacer.compliance import within_calling_window
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.logging_utils import setup_logging
from pacer.scheduler import QueueItem, Scheduler
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import CallResult, RateLimited, TelephonyError


class Clock:
    speed = 1

    def __init__(self):
        self.at = datetime(2026, 11, 24, 10, tzinfo=IST)

    def now(self):
        return self.at

    async def sleep(self, seconds):
        await asyncio.sleep(0)


class Vendor:
    def __init__(self, outcome="ptp"):
        self.outcome = outcome
        self.calls = 0

    async def dial(self, borrower_id, phone):
        self.calls += 1
        await asyncio.sleep(0)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return CallResult(self.outcome, 1)


def setup(path=":memory:", vendor=None):
    clock = Clock()
    cfg = PacerConfig()
    store = Store(clock, path)
    store.seed([dict(id=i, lender_id=lender, name="PRIVATE NAME", phone="9876543210",
                     amount_due=54321, next_attempt_at=clock.now().isoformat())
                for i, lender in [(1, "LENDER_A"), (2, "LENDER_B")]])
    queue = asyncio.Queue()
    vendor = vendor or Vendor()
    slots = SlotPool(1)
    dispatcher = Dispatcher(store, queue, vendor, slots, clock, cfg)
    return clock, cfg, store, queue, vendor, slots, dispatcher


def test_duplicate_workers_and_post_ptp_delivery():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        other = Dispatcher(store, queue, vendor, SlotPool(1), clock, cfg)
        item = QueueItem(1, clock.now())
        await asyncio.gather(dispatcher.handle(item), other.handle(item))
        await dispatcher.handle(item)
        b = await store.get(1)
        assert (vendor.calls, b.status, b.attempts, slots.free) == (1, "done", 1, 1)
    asyncio.run(run())


def test_insert_failure_rolls_back_every_write():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        store.db.execute("""CREATE TRIGGER reject_attempt BEFORE INSERT ON call_attempts
                            BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            await dispatcher.handle(QueueItem(1, clock.now()))
        b = await store.get(1)
        assert (b.status, b.attempts, vendor.calls, slots.free) == ("pending", 0, 0, 1)
        assert store.attempts_snapshot() == []
    asyncio.run(run())


@pytest.mark.parametrize("outcome,charged", [(RateLimited("private 9876543210"), 0),
                                           (TelephonyError("private 9876543210"), 1)])
def test_vendor_accounting_and_delayed_retry(outcome, charged):
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(vendor=Vendor(outcome))
        item = QueueItem(1, clock.now())
        await dispatcher.handle(item)
        b = await store.get(1)
        assert b.attempts == charged
        assert b.next_attempt_at > clock.now().isoformat()
        assert queue.empty()
        await dispatcher.handle(item)
        assert vendor.calls == 1
        assert slots.free == 1
    asyncio.run(run())


def test_late_failure_and_duplicate_completion_cannot_reopen_ptp():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        attempt = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        await store.begin_submission(attempt, cfg)
        await store.finish_attempt(attempt, "ptp", cfg)
        await store.finish_attempt(attempt, "busy", cfg)
        b = await store.get(1)
        assert (b.status, b.last_outcome, b.attempts) == ("done", "ptp", 1)
    asyncio.run(run())


def test_three_attempts_then_next_day_preserves_retry():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(vendor=Vendor("busy"))
        for count in range(1, 4):
            b = await store.get(1)
            clock.at = datetime.fromisoformat(b.next_attempt_at)
            await dispatcher.handle(QueueItem(1, clock.now(), version=b.version))
            b = await store.get(1)
            assert b.attempts == count
        assert b.status == "pending"
        assert datetime.fromisoformat(b.next_attempt_at).date() == clock.now().date() + timedelta(days=1)
        await dispatcher.handle(QueueItem(1, clock.now(), version=b.version))
        assert vendor.calls == 3
        clock.at = datetime.fromisoformat(b.next_attempt_at)
        await dispatcher.handle(QueueItem(1, clock.now(), version=b.version))
        assert (await store.get(1)).attempts == 1
        assert vendor.calls == 4
    asyncio.run(run())


@pytest.mark.parametrize("hour,minute,allowed", [(7,59,False),(8,0,True),(18,59,True),(19,0,False),(19,41,False)])
def test_exact_ist_window_including_utc_input(hour, minute, allowed):
    at = datetime(2026,11,24,hour,minute,tzinfo=IST)
    assert within_calling_window(at, PacerConfig()) is allowed
    assert within_calling_window(at.astimezone(timezone.utc), PacerConfig()) is allowed


def test_waiting_for_capacity_crosses_close():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        await slots.acquire()
        task = asyncio.create_task(dispatcher.handle(QueueItem(1, clock.now())))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        clock.at = clock.at.replace(hour=19)
        slots.release()
        await task
        assert vendor.calls == 0
        assert (await store.get(1)).attempts == 0
        assert slots.free == 1
    asyncio.run(run())


def test_lender_selection_and_incorrect_lender_message():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        await Scheduler("test", store, queue, clock, cfg).tick()
        assert queue.qsize() == 1
        assert queue.get_nowait().borrower_id == 1
        await dispatcher.handle(QueueItem(2, clock.now()))
        assert vendor.calls == 0
    asyncio.run(run())


def test_cancellation_holds_unknown_borrower_and_external_channel():
    async def run():
        entered = asyncio.Event()
        class HangingVendor:
            async def dial(self, *args):
                entered.set()
                await asyncio.Event().wait()
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(vendor=HangingVendor())
        task = asyncio.create_task(dispatcher.handle(QueueItem(1, clock.now())))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert slots.free == 1
        assert (await store.get(1)).status == "review"
        attempt = store.attempts_snapshot()[0]
        assert (attempt["state"], attempt["channel_held"], attempt["charged"]) == ("unknown", 1, 0)
    asyncio.run(run())


def test_private_logs_exist_and_cover_failure(tmp_path):
    async def run():
        path = tmp_path / "audit.log"
        logger = setup_logging(str(path))
        clock, cfg, store, queue, vendor, slots, dispatcher = setup(
            vendor=Vendor(TelephonyError("PRIVATE NAME 9876543210 due=54321")))
        try:
            await dispatcher.handle(QueueItem(1, clock.now()))
            text = path.read_text()
            assert "event=submitting" in text and "event=finished" in text
            for private in ("PRIVATE NAME", "9876543210", "54321"):
                assert private not in text
        finally:
            for handler in logger.handlers[:]:
                handler.close()
                logger.removeHandler(handler)
    asyncio.run(run())
