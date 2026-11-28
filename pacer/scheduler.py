"""Scheduler: finds borrowers who are due and pushes them onto the dial queue.

Runs as N replicas (one per pacer pod) for high availability.
"""
import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime

from .clock import SimClock
from .compliance import within_calling_window
from .config import PacerConfig
from .store import Store

log = logging.getLogger("pacer.scheduler")


@dataclass
class QueueItem:
    borrower_id: int
    enqueued_at: datetime
    lender_id: str = "LENDER_A"
    version: int = 0


class Scheduler:
    def __init__(self, name: str, store: Store, queue: asyncio.Queue, clock: SimClock, cfg: PacerConfig):
        self.name = name
        self.store = store
        self.queue = queue
        self.clock = clock
        self.cfg = cfg
        self.last_success = None

    async def tick(self) -> int:
        self.store.recover_expired(self.cfg.lender_id)
        now = self.clock.now()
        if not within_calling_window(now, self.cfg):
            return 0
        if self.queue.qsize() >= self.cfg.queue_high_watermark:
            return 0
        limit = min(self.cfg.batch_size, self.cfg.queue_high_watermark - self.queue.qsize())
        due = await self.store.fetch_due(now, self.cfg.max_attempts_per_day, limit, self.cfg.lender_id)
        enqueued = 0
        for b in due:
            if self.queue.qsize() >= self.cfg.queue_high_watermark:
                break
            self.queue.put_nowait(QueueItem(b.id, now, b.lender_id, b.version))
            enqueued += 1
        if due:
            log.info("scheduler enqueued=%d queue=%d", enqueued, self.queue.qsize())
        return enqueued

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
                self.last_success = time.monotonic()
            except Exception:
                log.error("scheduler tick failed")
            await self.clock.sleep(self.cfg.scheduler_tick_s)
