"""Multi-Tenant Deficit Round Robin (DRR) Fair Scheduler.

Solves the multi-lender queue starvation problem when scaling from a single lender
to 50+ lenders sharing physical SIP trunk channels. Allocates outbound dialing
bandwidth in O(1) time proportional to lender service tiers (quantum weights)
while strictly preventing trunk monopolization.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .clock import SimClock
from .compliance import within_calling_window
from .config import PacerConfig
from .scheduler import QueueItem
from .store import Store

log = logging.getLogger("pacer.drr_scheduler")


@dataclass
class LenderState:
    lender_id: str
    weight: int = 100           # Quantum added per DRR service round
    deficit: int = 0            # Accumulated credit balance
    backlog: deque[QueueItem] = None  # In-memory per-lender backlog queue

    def __post_init__(self):
        if self.backlog is None:
            self.backlog = deque()


class DRRScheduler:
    """Multi-tenant Deficit Round Robin (DRR) Scheduler.

    Guarantees:
    1. Zero Starvation: Every active lender receives a turn in each round.
    2. Proportional Share: Throughput scales strictly with contracted tier weight.
    3. Anti-Hoarding: Inactive lenders reset deficit to 0 when their queue empties,
       preventing massive burst storms when new accounts are injected.
    4. Backpressure Respect: Never over-saturates downstream worker queues.
    """

    def __init__(
        self,
        name: str,
        store: Store,
        downstream_queue: asyncio.Queue,
        clock: SimClock,
        cfg: PacerConfig,
        lender_weights: dict[str, int] | None = None,
        default_quantum: int = 100,
        cost_per_item: int = 100,
        max_deficit_cap: int = 1000,
    ):
        self.name = name
        self.store = store
        self.downstream_queue = downstream_queue
        self.clock = clock
        self.cfg = cfg
        self.default_quantum = default_quantum
        self.cost_per_item = cost_per_item
        self.max_deficit_cap = max_deficit_cap
        self.last_success: float | None = None

        # Registry of all known lenders: lender_id -> LenderState
        self.lenders: dict[str, LenderState] = {}
        # Active circular list containing only lenders with non-empty backlogs
        self.active_lenders: deque[str] = deque()

        # Initialize with provided weights or default lender
        initial_weights = lender_weights or {cfg.lender_id: default_quantum}
        for lid, w in initial_weights.items():
            self.register_lender(lid, w)

    def register_lender(self, lender_id: str, weight: int | None = None) -> None:
        """Register a new lender or update an existing lender's tier weight."""
        w = weight if weight is not None else self.default_quantum
        if w <= 0:
            raise ValueError("Lender quantum weight must be positive")
        if lender_id in self.lenders:
            self.lenders[lender_id].weight = w
        else:
            self.lenders[lender_id] = LenderState(lender_id=lender_id, weight=w)
            log.info("Registered tenant lender=%s weight=%d", lender_id, w)

    def unregister_lender(self, lender_id: str) -> None:
        """Unregister a lender and remove them from the active schedule."""
        if lender_id in self.lenders:
            del self.lenders[lender_id]
        if lender_id in self.active_lenders:
            self.active_lenders.remove(lender_id)
        log.info("Unregistered tenant lender=%s", lender_id)

    def get_metrics(self) -> dict[str, Any]:
        """Telemetry snapshot of tenant queues and deficit balances."""
        return {
            "registered_lenders": len(self.lenders),
            "active_lenders": len(self.active_lenders),
            "downstream_queue_size": self.downstream_queue.qsize(),
            "tenants": {
                lid: {
                    "weight": s.weight,
                    "deficit": s.deficit,
                    "backlog_size": len(s.backlog),
                    "paused": self.store.paused(lid),
                }
                for lid, s in self.lenders.items()
            },
        }

    async def _refill_tenant_backlogs(self, now: datetime) -> int:
        """Fetch due borrowers from database partitioned by lender."""
        total_fetched = 0
        target_per_lender = max(1, self.cfg.batch_size // max(1, len(self.lenders)))

        for lid, state in self.lenders.items():
            if self.store.paused(lid):
                continue

            # Only fetch if internal tenant backlog is running low
            if len(state.backlog) < target_per_lender:
                fetch_limit = target_per_lender - len(state.backlog)
                due = await self.store.fetch_due(
                    now, self.cfg.max_attempts_per_day, fetch_limit, lender_id=lid
                )
                for b in due:
                    state.backlog.append(QueueItem(b.id, now, b.lender_id, b.version))
                    total_fetched += 1

                # If tenant now has items and is not in active ring, activate them
                if state.backlog and lid not in self.active_lenders:
                    self.active_lenders.append(lid)

        return total_fetched

    async def tick(self) -> int:
        """Execute one complete Deficit Round Robin scheduling iteration."""
        # 1. Sweep expired reservations across all tenants
        self.store.recover_expired(lender_id=None)

        now = self.clock.now()
        # 2. Enforce strict legal calling window (08:00 - 19:00 IST)
        if not within_calling_window(now, self.cfg):
            return 0

        # 3. Check downstream worker backpressure
        if self.downstream_queue.qsize() >= self.cfg.queue_high_watermark:
            return 0

        # 4. Refill per-tenant in-memory backlogs
        await self._refill_tenant_backlogs(now)

        enqueued_total = 0
        rounds_without_progress = 0
        total_active_start = len(self.active_lenders)

        # 5. Core DRR Dispatch Loop
        while self.active_lenders and self.downstream_queue.qsize() < self.cfg.queue_high_watermark:
            lid = self.active_lenders.popleft()
            state = self.lenders.get(lid)

            # Skip or drop unmapped or paused tenants
            if not state or self.store.paused(lid):
                if state:
                    state.deficit = 0
                continue

            # If lender's backlog is empty, reset deficit (anti-hoarding) and do not re-add
            if not state.backlog:
                state.deficit = 0
                continue

            # Add quantum to deficit counter (bounded by max_deficit_cap)
            state.deficit = min(state.deficit + state.weight, self.max_deficit_cap)
            dispatched_this_tenant = 0

            # Drain items while deficit covers cost and downstream has headroom
            while (
                state.deficit >= self.cost_per_item
                and state.backlog
                and self.downstream_queue.qsize() < self.cfg.queue_high_watermark
            ):
                item = state.backlog.popleft()
                self.downstream_queue.put_nowait(item)
                state.deficit -= self.cost_per_item
                dispatched_this_tenant += 1
                enqueued_total += 1

            if dispatched_this_tenant > 0:
                rounds_without_progress = 0
            else:
                rounds_without_progress += 1

            # Work-conserving deficit reset: If lender has drained its backlog, reset deficit to 0
            if not state.backlog:
                state.deficit = 0
            else:
                # Still has backlog: rotate to the back of the active ring
                self.active_lenders.append(lid)

            # Detect full loop with zero dispatches (e.g., downstream full)
            if rounds_without_progress > total_active_start:
                break

        if enqueued_total > 0:
            log.info(
                "drr_scheduler enqueued=%d active_tenants=%d queue=%d",
                enqueued_total,
                len(self.active_lenders),
                self.downstream_queue.qsize(),
            )
        return enqueued_total

    async def run(self, stop: asyncio.Event) -> None:
        """Main service loop running until cancelled or stopped."""
        log.info("Starting DRRScheduler daemon name=%s", self.name)
        while not stop.is_set():
            try:
                await self.tick()
                self.last_success = self.clock.now().timestamp()
            except Exception:
                log.exception("DRRScheduler tick encountered error")
            await self.clock.sleep(self.cfg.scheduler_tick_s)
