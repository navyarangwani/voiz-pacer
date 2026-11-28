"""Local service entrypoint with persistent state and bounded graceful drain.

This distribution uses the supplied mock vendor and SQLite. Production SQS,
Postgres and carrier integrations require their own adapter integration tests.
"""
import asyncio
import logging
import os
import signal
from datetime import datetime
from pathlib import Path

from .clock import IST, SimClock
from .config import PacerConfig
from .dispatcher import Dispatcher
from .health import heartbeat_path, monitor
from .protection import TaskProtection
from .logging_utils import setup_logging
from .scheduler import Scheduler
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony

log = logging.getLogger("pacer.main")


async def run_service(store, queue, telephony, clock, cfg, stop, *, run_scheduler=True, heartbeat=None, protection=None, drain_limit=None):
    dispatcher = Dispatcher(store, queue, telephony, SlotPool(cfg.max_concurrency), clock, cfg, protection)
    workers = [asyncio.create_task(dispatcher.worker(i, stop)) for i in range(cfg.workers)]
    scheduler = None
    scheduler_loop = None
    if run_scheduler:
        scheduler_loop = Scheduler("service", store, queue, clock, cfg)
        scheduler = asyncio.create_task(scheduler_loop.run(stop))
    observer = None
    if heartbeat is not None:
        heartbeat.unlink(missing_ok=True)
        observer = asyncio.create_task(monitor(store, telephony, cfg, scheduler_loop, workers, heartbeat, clock))
    try:
        await stop.wait()
    finally:
        dispatcher.draining = True
        stop.set()
        if observer:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)
            heartbeat.unlink(missing_ok=True)
        if scheduler:
            scheduler.cancel()
            await asyncio.gather(scheduler, return_exceptions=True)
        log.info("event=draining")
        try:
            await asyncio.wait_for(asyncio.gather(*workers), drain_limit or cfg.dial_timeout_s / clock.speed + 5)
        except asyncio.TimeoutError:
            log.error("event=drain_deadline_reached")
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        except asyncio.CancelledError:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        log.info("event=stopped")


async def serve():
    cfg = PacerConfig(
        max_concurrency=int(os.getenv("MAX_CONCURRENCY", "40")),
        workers=int(os.getenv("WORKERS", "40")),
        lender_id=os.getenv("LENDER_ID", "LENDER_A"),
        trunk_id=os.getenv("TRUNK_ID", "default"),
    )
    clock = SimClock(datetime.now(IST), speed=1)
    setup_logging(os.getenv("LOG_PATH", "logs/pacer.log"), console=True, append=True)
    path = Path(os.getenv("PACER_DB_PATH", ".state/pacer.sqlite"))
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(clock, str(path))
    store.recover_expired(cfg.lender_id)
    queue = asyncio.Queue(maxsize=cfg.queue_high_watermark)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    previous_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[sig] = signal.getsignal(sig)
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    agent_uri = os.getenv("ECS_AGENT_URI")
    if os.getenv("REQUIRE_TASK_PROTECTION") == "true" and not agent_uri:
        raise RuntimeError("ECS task protection endpoint is required")
    try:
        await run_service(store, queue, MockTelephony(clock), clock, cfg, stop,
                          heartbeat=heartbeat_path(), protection=TaskProtection(agent_uri) if agent_uri else None,
                          drain_limit=105 if agent_uri else None,
                          run_scheduler=os.getenv("RUN_SCHEDULER", "true").lower() == "true")
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        store.db.close()


if __name__ == "__main__":
    asyncio.run(serve())
