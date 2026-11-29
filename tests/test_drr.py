"""Tests for Multi-Tenant Deficit Round Robin (DRR) Scheduler."""
import asyncio
from datetime import datetime, time
import pytest

from pacer.clock import IST
from pacer.config import PacerConfig
from pacer.drr_scheduler import DRRScheduler
from pacer.store import Store


class MockClock:
    def __init__(self, dt: datetime, speed: float = 1.0):
        self._now = dt.astimezone(IST)
        self.speed = speed

    def now(self) -> datetime:
        return self._now

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def seed_borrowers(store: Store, lender_id: str, count: int, clock: MockClock, start_id: int = 1):
    now_str = clock.now().isoformat()
    rows = [
        {
            "id": start_id + i,
            "lender_id": lender_id,
            "name": f"Borrower {start_id + i}",
            "phone": f"980000{start_id + i:04d}",
            "amount_due": 10000,
            "next_attempt_at": now_str,
        }
        for i in range(count)
    ]
    store.seed(rows)


def make_harness(clock_dt: datetime | None = None, watermark: int = 100):
    dt = clock_dt or datetime(2026, 11, 24, 10, 0, tzinfo=IST)
    clock = MockClock(dt)
    cfg = PacerConfig(queue_high_watermark=watermark, batch_size=200)
    store = Store(clock, path=":memory:")
    queue = asyncio.Queue()
    return clock, cfg, store, queue


def test_drr_equal_weights_interleaving():
    async def run():
        clock, cfg, store, queue = make_harness()
        # Seed 5 borrowers for each of 3 lenders
        seed_borrowers(store, "LENDER_A", 5, clock, start_id=100)
        seed_borrowers(store, "LENDER_B", 5, clock, start_id=200)
        seed_borrowers(store, "LENDER_C", 5, clock, start_id=300)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
            lender_weights={"LENDER_A": 100, "LENDER_B": 100, "LENDER_C": 100},
            cost_per_item=100,
        )

        enqueued = await drr.tick()
        assert enqueued == 15
        assert queue.qsize() == 15

        # Verify strict round-robin interleaving: [A, B, C, A, B, C, ...]
        dispatched_lenders = []
        while not queue.empty():
            item = queue.get_nowait()
            dispatched_lenders.append(item.lender_id)

        expected = ["LENDER_A", "LENDER_B", "LENDER_C"] * 5
        assert dispatched_lenders == expected

    asyncio.run(run())


def test_drr_weighted_proportionality():
    async def run():
        clock, cfg, store, queue = make_harness()
        # Seed 30 borrowers for Enterprise (A) and Standard (B)
        seed_borrowers(store, "ENTERPRISE", 30, clock, start_id=100)
        seed_borrowers(store, "STANDARD", 30, clock, start_id=200)

        # Enterprise gets 300 credits/round (3 calls); Standard gets 100 credits/round (1 call)
        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
            lender_weights={"ENTERPRISE": 300, "STANDARD": 100},
            cost_per_item=100,
        )

        enqueued = await drr.tick()
        assert enqueued > 0

        # Examine sequence of dispatched items
        order = []
        while not queue.empty():
            order.append(queue.get_nowait().lender_id)

        # In round 1: ENTERPRISE sends 3, STANDARD sends 1 -> [E, E, E, S]
        assert order[:4] == ["ENTERPRISE", "ENTERPRISE", "ENTERPRISE", "STANDARD"]
        assert order[4:8] == ["ENTERPRISE", "ENTERPRISE", "ENTERPRISE", "STANDARD"]

    asyncio.run(run())


def test_drr_starvation_prevention():
    async def run():
        clock, cfg, store, queue = make_harness()
        # Whale lender has 500 accounts; Small lender has only 2 accounts
        seed_borrowers(store, "WHALE", 500, clock, start_id=1000)
        seed_borrowers(store, "SMALL", 2, clock, start_id=2000)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
            lender_weights={"WHALE": 100, "SMALL": 100},
            cost_per_item=100,
        )

        await drr.tick()

        # Both of SMALL's accounts must be dispatched in the first round!
        dispatched_small = 0
        total = 0
        while not queue.empty():
            item = queue.get_nowait()
            if item.lender_id == "SMALL":
                dispatched_small += 1
            total += 1

        assert dispatched_small == 2, "Small tenant was starved by whale lender!"
        assert total > 2

    asyncio.run(run())


def test_drr_anti_hoarding_deficit_reset():
    async def run():
        clock, cfg, store, queue = make_harness()
        # LENDER_A has only 1 account, but weight is 500 credits
        seed_borrowers(store, "LENDER_A", 1, clock, start_id=100)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
            lender_weights={"LENDER_A": 500},
            cost_per_item=100,
        )

        await drr.tick()
        assert queue.qsize() == 1

        # Because LENDER_A ran out of items, deficit must reset to 0 (anti-hoarding)
        metrics = drr.get_metrics()
        assert metrics["tenants"]["LENDER_A"]["deficit"] == 0, "Deficit did not reset to 0 after backlog drained!"

    asyncio.run(run())


def test_drr_paused_lender_handling():
    async def run():
        clock, cfg, store, queue = make_harness()
        seed_borrowers(store, "ACTIVE", 5, clock, start_id=100)
        seed_borrowers(store, "PAUSED", 5, clock, start_id=200)

        # Pause the second lender
        store.set_paused("PAUSED", True)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
            lender_weights={"ACTIVE": 100, "PAUSED": 100},
        )

        enqueued = await drr.tick()
        assert enqueued == 5

        # All enqueued items must be for ACTIVE
        while not queue.empty():
            item = queue.get_nowait()
            assert item.lender_id == "ACTIVE"

    asyncio.run(run())


def test_drr_outside_calling_window():
    async def run():
        # 19:30 IST is outside the legal calling window (08:00 - 19:00 IST)
        night_time = datetime(2026, 11, 24, 19, 30, tzinfo=IST)
        clock, cfg, store, queue = make_harness(clock_dt=night_time)
        seed_borrowers(store, "LENDER_A", 10, clock, start_id=100)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
        )

        enqueued = await drr.tick()
        assert enqueued == 0
        assert queue.empty()

    asyncio.run(run())


def test_drr_high_watermark_backpressure():
    async def run():
        # High watermark set to 5
        clock, cfg, store, queue = make_harness(watermark=5)
        seed_borrowers(store, "LENDER_A", 20, clock, start_id=100)

        drr = DRRScheduler(
            name="test-drr",
            store=store,
            downstream_queue=queue,
            clock=clock,
            cfg=cfg,
        )

        enqueued = await drr.tick()
        assert enqueued == 5
        assert queue.qsize() == 5

        # Second tick should respect watermark and enqueue 0
        second = await drr.tick()
        assert second == 0
        assert queue.qsize() == 5

    asyncio.run(run())
