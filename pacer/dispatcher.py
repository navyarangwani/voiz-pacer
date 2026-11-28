"""Dispatch only after a transactional claim and shared trunk admission."""
import asyncio
import logging

from .compliance import can_submit
from .store import due_time
from .telephony import MockTelephony, RateLimited, TelephonyError

log = logging.getLogger("pacer.dispatcher")


class SubmissionDeferred(Exception):
    """A local check prevented the request from reaching the vendor."""


class Dispatcher:
    def __init__(self, store, queue, telephony, slots, clock, cfg, protection=None):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg
        self.draining = False
        self.protection = protection

    async def _dial(self, attempt_id, borrower):
        if self.draining or not self.store.submission_allowed(attempt_id, self.cfg):
            raise SubmissionDeferred()
        return await self.tel.dial(borrower.id, borrower.phone)

    async def handle(self, item):
        if self.draining or not can_submit(self.clock.now(), self.cfg):
            return
        b = await self.store.get(item.borrower_id)
        if (not b or b.lender_id != self.cfg.lender_id or b.status != 'pending'
                or b.version != item.version or b.next_attempt_at > due_time(self.clock.now())):
            return
        await self.slots.acquire()
        protected = False
        try:
            if self.protection:
                protected = await self.protection.acquire()
                if not protected:
                    return
            await self._handle_claim(item, b)
        finally:
            self.slots.release()
            if protected:
                await self.protection.release()

    async def _handle_claim(self, item, b):
        attempt_id = None
        completed = False
        outcome = 'cancelled'
        try:
            if self.draining:
                return
            attempt_id = await self.store.claim_due_attempt(item, self.cfg)
            if attempt_id is None:
                return
            while not self.draining:
                grant = await self.store.begin_submission(attempt_id, self.cfg)
                if grant is None:
                    return
                admitted, wait = grant
                if admitted:
                    break
                await self.clock.sleep(min(wait, 1))
            else:
                return
            if self.draining or not can_submit(self.clock.now(), self.cfg) or self.store.paused(self.cfg.lender_id):
                return
            outcome = 'unknown'
            log.info("attempt=%d event=submitting", attempt_id)
            try:
                result = await asyncio.wait_for(self._dial(attempt_id, b),
                    timeout=self.cfg.dial_timeout_s / self.clock.speed)
                outcome = result.outcome
            except SubmissionDeferred:
                outcome = 'cancelled'
            except RateLimited:
                outcome = 'rate_limited'
            except TelephonyError:
                outcome = 'failed'
            except asyncio.TimeoutError:
                outcome = 'unknown'
            # Cancelling the in-process mock stops its coroutine. External
            # channels require carrier evidence before an unknown slot is reused.
            ended = outcome != 'unknown' or type(self.tel) is MockTelephony
            await self.store.finish_attempt(attempt_id, outcome, self.cfg, channel_ended=ended)
            completed = True
            log.info("attempt=%d event=finished outcome=%s", attempt_id, outcome)
        finally:
            if attempt_id is not None and not completed:
                ended = outcome != 'unknown' or type(self.tel) is MockTelephony
                cleanup = asyncio.create_task(self.store.finish_attempt(
                    attempt_id, outcome, self.cfg, channel_ended=ended))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise
                except Exception:
                    log.error("attempt=%d event=completion_storage_failed", attempt_id)

    async def worker(self, wid, stop):
        while not stop.is_set() and not self.draining:
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                continue
            try:
                await self.handle(item)
            except Exception:
                # Vendor messages and tracebacks may contain borrower data.
                log.error("worker=%d event=dispatch_failed", wid)
            finally:
                self.queue.task_done()
