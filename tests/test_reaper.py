"""Unit test suite for Active Lease Reaper & Crash Recovery Daemon (pacer/reaper.py).

Verifies:
1. Reclaiming unsubmitted reservations ('reserved' -> 'cancelled', borrower -> 'pending', 0 attempts burned).
2. Holding unconfirmed in-flight calls ('submitting' -> 'unknown', borrower -> 'review', operator proof required).
3. Atomically releasing orphaned SIP channels (channel_held -> 0, restoring trunk headroom).
4. Respecting active unexpired leases (zero false-positive sweeps).
5. Multi-tenant sweep isolation and global sweep capabilities.
6. Asynchronous daemon execution lifecycle (start, sweep, graceful stop).
7. Downstream operator CDR reconciliation on reaped review attempts.
"""
import asyncio
from datetime import timedelta
import pytest

from pacer.config import PacerConfig
from pacer.reaper import LeaseReaper, ReaperStats
from pacer.scheduler import QueueItem
from pacer.store import Store
from test_dispatcher import Clock, Vendor, setup


def test_reaper_sweeps_empty_store():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg)
        stats = reaper.sweep()
        assert stats.total_scanned == 0
        assert stats.reclaimed_reservations == 0
        assert stats.held_for_review == 0
        assert stats.channels_released == 0
        assert reaper.total_sweeps == 1
    asyncio.run(run())


def test_reaper_reclaims_unsubmitted_reserved_attempt():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg)

        # Worker claims borrower 1 (status: in_progress, attempt state: reserved)
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        assert claim is not None
        b_before = await store.get(1)
        assert b_before.status == "in_progress"
        assert b_before.attempts == 0

        # Advance time beyond claim lease
        clock.at += timedelta(seconds=cfg.claim_lease_s + 1)

        # Reaper sweeps
        stats = reaper.sweep(lender_id=cfg.lender_id)
        assert stats.total_scanned == 1
        assert stats.reclaimed_reservations == 1
        assert stats.held_for_review == 0
        assert stats.channels_released == 0

        # Borrower returned to pending with version bumped and 0 attempts burned
        b_after = await store.get(1)
        assert b_after.status == "pending"
        assert b_after.attempts == 0
        assert b_after.version == b_before.version + 1

        # Attempt record marked finished and cancelled
        attempts = store.attempts_snapshot()
        assert len(attempts) == 1
        assert attempts[0]["state"] == "finished"
        assert attempts[0]["outcome"] == "cancelled"

        # Worker can now claim the reclaimed borrower
        new_claim = await store.claim_due_attempt(QueueItem(1, clock.now(), version=b_after.version), cfg)
        assert new_claim is not None
    asyncio.run(run())


def test_reaper_holds_submitting_and_releases_channel():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg, release_orphaned_channels=True)

        # Worker claims borrower 1 and begins submission (acquires trunk channel)
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        admitted, _ = await store.begin_submission(claim, cfg)
        assert admitted is True

        # Check channel is currently held
        held_before = store.db.execute(
            "SELECT COUNT(*) FROM call_attempts WHERE trunk_id=? AND channel_held=1",
            (cfg.trunk_id,)
        ).fetchone()[0]
        assert held_before == 1

        # Worker crashes! Advance time beyond dial timeout + claim lease
        clock.at += timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s + 1)

        # Reaper sweeps and detects crashed worker
        stats = reaper.sweep(lender_id=cfg.lender_id)
        assert stats.total_scanned == 1
        assert stats.reclaimed_reservations == 0
        assert stats.held_for_review == 1
        assert stats.channels_released == 1

        # Borrower transitioned to review (cannot be re-dialed without CDR verification)
        b_after = await store.get(1)
        assert b_after.status == "review"

        # Attempt transitioned to unknown state and channel_held cleared to 0
        attempt = store.attempts_snapshot()[-1]
        assert attempt["state"] == "unknown"
        assert attempt["outcome"] == "unknown"
        assert attempt["channel_held"] == 0

        # Trunk headroom is restored: 0 channels held!
        held_after = store.db.execute(
            "SELECT COUNT(*) FROM call_attempts WHERE trunk_id=? AND channel_held=1",
            (cfg.trunk_id,)
        ).fetchone()[0]
        assert held_after == 0
    asyncio.run(run())


def test_reaper_conservative_default_blocks_second_call_until_reconciled():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        # Single-channel trunk
        cfg.max_concurrency = 1
        reaper = LeaseReaper(store, clock, cfg)  # Conservative by default

        claim1 = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        admitted, _ = await store.begin_submission(claim1, cfg)
        assert admitted is True

        # Advance past timeout
        clock.at += timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s + 1)

        # Conservative sweep preserves channel_held=1
        stats = reaper.sweep(lender_id=cfg.lender_id)
        assert stats.held_for_review == 1
        assert stats.channels_released == 0
        assert stats.unresolved_held_channels == 1
        assert stats.oldest_unresolved_seconds > 0

        # Attempting second call on 1-channel trunk MUST be blocked!
        claim2 = await store.claim_due_attempt(QueueItem(2, clock.now(), lender_id="LENDER_B"), PacerConfig(lender_id="LENDER_B", max_concurrency=1))
        # Claim may succeed, but trunk submission admission must be blocked
        admitted2, wait = await store.begin_submission(claim2, PacerConfig(lender_id="LENDER_B", max_concurrency=1))
        assert admitted2 is False
        assert wait > 0

        # Now operator reconciles claim1 via carrier CDR
        assert await store.reconcile_attempt(claim1, "not_placed", "CDR-CONSERVATIVE-001", cfg)
        assert store.attempts_snapshot()[0]["channel_held"] == 0

        # Now second call can be admitted
        clock.at += timedelta(seconds=wait + 1)
        admitted2_retry, _ = await store.begin_submission(claim2, PacerConfig(lender_id="LENDER_B", max_concurrency=1))
        assert admitted2_retry is True
    asyncio.run(run())


def test_reaper_ignores_active_unexpired_leases():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg)

        # Claim attempt with 60s lease
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        assert claim is not None

        # Only advance clock 5 seconds (active lease)
        clock.at += timedelta(seconds=5)

        stats = reaper.sweep()
        assert stats.total_scanned == 0
        assert stats.reclaimed_reservations == 0
        assert stats.held_for_review == 0

        b = await store.get(1)
        assert b.status == "in_progress"
    asyncio.run(run())


def test_reaper_multi_tenant_sweep():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg)

        # Setup borrower 1 (LENDER_A) and borrower 2 (LENDER_B)
        claim_a = await store.claim_due_attempt(QueueItem(1, clock.now(), lender_id="LENDER_A"), cfg)
        
        cfg_b = PacerConfig(lender_id="LENDER_B")
        claim_b = await store.claim_due_attempt(QueueItem(2, clock.now(), lender_id="LENDER_B"), cfg_b)

        assert claim_a is not None and claim_b is not None

        # Expire both leases
        clock.at += timedelta(seconds=cfg.claim_lease_s + 1)

        # 1. Sweep specifically for LENDER_A
        stats_a = reaper.sweep(lender_id="LENDER_A")
        assert stats_a.reclaimed_reservations == 1
        assert (await store.get(1)).status == "pending"
        assert (await store.get(2)).status == "in_progress"  # LENDER_B unaffected

        # 2. Sweep globally (lender_id=None) to sweep all remaining tenants
        stats_global = reaper.sweep(lender_id=None)
        assert stats_global.reclaimed_reservations == 1
        assert (await store.get(2)).status == "pending"       # LENDER_B now swept
    asyncio.run(run())


def test_reaper_daemon_background_loop():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg, sweep_interval_s=1.0)
        stop = asyncio.Event()

        # Start daemon as background task
        daemon_task = asyncio.create_task(reaper.run(stop))

        # Claim attempt and expire lease
        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        clock.at += timedelta(seconds=cfg.claim_lease_s + 1)

        # Allow daemon loop to tick
        await clock.sleep(1.0)
        await asyncio.sleep(0.01)

        # Signal stop and await clean termination
        stop.set()
        await daemon_task

        assert reaper.total_sweeps >= 1
        assert (await store.get(1)).status == "pending"
    asyncio.run(run())


def test_reconciliation_after_reaper_sweep():
    async def run():
        clock, cfg, store, queue, vendor, slots, dispatcher = setup()
        reaper = LeaseReaper(store, clock, cfg, release_orphaned_channels=True)

        claim = await store.claim_due_attempt(QueueItem(1, clock.now()), cfg)
        await store.begin_submission(claim, cfg)

        # Worker crashed, reaper moves to review
        clock.at += timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s + 1)
        reaper.sweep(lender_id=cfg.lender_id)

        assert (await store.get(1)).status == "review"

        # Downstream operator validates CDR with carrier: call was never placed by carrier
        reconciled = await store.reconcile_attempt(claim, "not_placed", "CDR-RECON-CRASH-001", cfg)
        assert reconciled is True

        # Borrower is safely reset to pending and 0 attempts charged
        b = await store.get(1)
        assert b.status == "pending"
        assert b.attempts == 0
    asyncio.run(run())
