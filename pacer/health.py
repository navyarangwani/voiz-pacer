"""Service heartbeat and one-minute CloudWatch Embedded Metric Format samples."""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

from .compliance import can_submit, within_calling_window


def heartbeat_path():
    return Path(os.getenv("PACER_HEARTBEAT_PATH", ".state/heartbeat"))


def healthy(path, now):
    try:
        return 0 <= now - float(path.read_text()) <= 90
    except (OSError, ValueError):
        return False


def publish(values, lender):
    envelope = {"_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
        "Namespace": "VOIZ/Pacer", "Dimensions": [["Lender"]],
        "Metrics": [{"Name": name} for name in values]}]}, "Lender": lender, **values}
    logging.getLogger("pacer.health").info(json.dumps(envelope, separators=(",", ":")))


async def monitor(store, vendor, cfg, scheduler, workers, path, clock):
    previous_starts = previous_rejections = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        now = clock.now()
        due = can_submit(now, cfg) and bool(await store.fetch_due(
            now, cfg.max_attempts_per_day, 1, cfg.lender_id))
        tick_ok = scheduler is None or (
            scheduler.last_success is not None and time.monotonic() - scheduler.last_success < 90)
        alive = tick_ok and all(not worker.done() for worker in workers)
        # Mock CDRs include an accepted start immediately, even on a hung call.
        starts = len(vendor.cdrs)
        recent = vendor.cdrs[previous_starts:starts]
        rejected = vendor.rate_limited
        values = {"DemandWithoutStarts": int(due and starts == previous_starts),
                  "Vendor429": rejected - previous_rejections,
                  "OutsideWindow": sum(not within_calling_window(c.started_at, cfg) for c in recent),
                  "Heartbeat": int(alive)}
        publish(values, cfg.lender_id)
        if alive:
            temporary = path.with_suffix(".tmp")
            temporary.write_text(str(time.time()))
            temporary.replace(path)
        else:
            path.unlink(missing_ok=True)
        previous_starts, previous_rejections = starts, rejected
        await asyncio.sleep(60)


if __name__ == "__main__":
    raise SystemExit(0 if healthy(heartbeat_path(), time.time()) else 1)
