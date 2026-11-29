"""Active Lease Reaper & Crash Recovery Daemon.

Sweeps expired attempt leases across all tenants or specific lenders.
Reclaims unsubmitted reservations, holds ambiguous external submissions
in 'review' with CDR verification requirements, and atomically recovers
orphaned trunk channels to prevent telephony capacity starvation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import logging
import time
from typing import Any, Dict, List, Optional

from .clock import SimClock
from .config import PacerConfig
from .store import Store

log = logging.getLogger("pacer.reaper")


@dataclass
class ReaperStats:
    """Execution telemetry from a single reaper sweep cycle."""
    reclaimed_reservations: int = 0
    held_for_review: int = 0
    channels_released: int = 0
    unresolved_held_channels: int = 0
    oldest_unresolved_seconds: float = 0.0
    total_scanned: int = 0
    duration_ms: float = 0.0
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def as_dict(self) -> Dict[str, Any]:
        return {
            "reclaimed_reservations": self.reclaimed_reservations,
            "held_for_review": self.held_for_review,
            "channels_released": self.channels_released,
            "unresolved_held_channels": self.unresolved_held_channels,
            "oldest_unresolved_seconds": round(self.oldest_unresolved_seconds, 1),
            "total_scanned": self.total_scanned,
            "duration_ms": round(self.duration_ms, 2),
            "timestamp": self.timestamp,
        }


class LeaseReaper:
    """Active Lease Reaper Daemon for sweeping and recovering abandoned leases.
    
    Addresses the critical production vulnerability where worker crash, OOM kill,
    or spot preemption leaves borrower records stuck in 'in_progress' and SIP
    channels permanently held.
    
    Key Responsibilities:
    1. Reclaims 'reserved' attempts (unsubmitted): resets borrower to 'pending',
       increments version, cancels attempt with 0 attempts charged.
    2. Holds 'submitting' attempts (in-flight): transitions borrower to 'review'
       requiring CDR evidence before retry, preventing regulatory PTP/cap violations.
    3. Channel Leak Recovery: atomically clears channel_held=0 to return trunk
       headroom back to the telephony pool.
    4. Multi-Tenant Sweep: operates globally across all lenders or filtered per tenant.
    """

    def __init__(
        self,
        store: Store,
        clock: SimClock,
        cfg: Optional[PacerConfig] = None,
        *,
        sweep_interval_s: float = 5.0,
        release_orphaned_channels: bool = False,
    ) -> None:
        self.store = store
        self.clock = clock
        self.cfg = cfg
        self.sweep_interval_s = sweep_interval_s
        self.release_orphaned_channels = release_orphaned_channels
        self.total_sweeps = 0
        self.total_reclaimed = 0
        self.total_held = 0
        self.total_channels_released = 0
        self.last_sweep_at: Optional[datetime] = None
        self.last_stats: Optional[ReaperStats] = None

    def sweep(
        self,
        lender_id: Optional[str] = None,
        *,
        release_channels: Optional[bool] = None,
    ) -> ReaperStats:
        """Execute a single atomic sweep of expired attempt leases.
        
        Args:
            lender_id: Optional filter for a specific tenant. If None, sweeps
                       globally across all active lenders.
            release_channels: Whether to atomically clear channel_held on
                              expired submitting attempts. Defaults to the
                              instance setting.
        
        Returns:
            ReaperStats summarizing the items recovered and channels released.
        """
        start_time = time.perf_counter()
        now_dt = self.clock.now()
        now_iso = now_dt.isoformat()
        should_release = self.release_orphaned_channels if release_channels is None else release_channels

        stats = ReaperStats(timestamp=now_iso)

        with self.store.transaction():
            # Query uses the expired_attempts index: (state, lease_until)
            query = """
                SELECT a.id, a.borrower_id, a.state, a.version, a.channel_held,
                       a.trunk_id, b.lender_id
                FROM call_attempts a
                JOIN borrowers b ON b.id = a.borrower_id
                WHERE a.state IN ('reserved', 'submitting')
                  AND a.lease_until <= ?
                  AND (? IS NULL OR b.lender_id = ?)
                ORDER BY a.lease_until ASC
            """
            expired_rows = self.store.db.execute(query, (now_iso, lender_id, lender_id)).fetchall()
            stats.total_scanned = len(expired_rows)

            for row in expired_rows:
                attempt_id = row["id"]
                borrower_id = row["borrower_id"]
                state = row["state"]
                version = row["version"]
                channel_held = row["channel_held"]

                if state == "reserved":
                    # Worker died before submitting to carrier.
                    # Safe to cancel attempt and return borrower to pending queue.
                    self.store.db.execute(
                        """UPDATE call_attempts
                           SET state = 'finished', outcome = 'cancelled', ended_at = ?
                           WHERE id = ?""",
                        (now_iso, attempt_id),
                    )
                    # Version increment ensures stale in-flight responses from zombie worker fail
                    self.store.db.execute(
                        """UPDATE borrowers
                           SET status = 'pending', version = version + 1
                           WHERE id = ? AND version = ? AND status = 'in_progress'""",
                        (borrower_id, version),
                    )
                    stats.reclaimed_reservations += 1

                elif state == "submitting":
                    # Worker initiated dialing but crashed before recording carrier outcome.
                    # Safety rule: MUST transition to 'review' to prevent double-dialing.
                    new_held = 0 if should_release else channel_held
                    self.store.db.execute(
                        """UPDATE call_attempts
                           SET state = 'unknown', outcome = 'unknown', ended_at = ?,
                               channel_held = ?
                           WHERE id = ?""",
                        (now_iso, new_held, attempt_id),
                    )
                    self.store.db.execute(
                        """UPDATE borrowers
                           SET status = 'review'
                           WHERE id = ? AND version = ? AND status = 'in_progress'""",
                        (borrower_id, version),
                    )
                    stats.held_for_review += 1
                    if channel_held == 1 and should_release:
                        stats.channels_released += 1

            # Telemetry for unresolved held channels
            unresolved = self.store.db.execute(
                """SELECT count(*), MIN(started_at) FROM call_attempts
                   WHERE state = 'unknown' AND channel_held = 1"""
            ).fetchone()
            stats.unresolved_held_channels = unresolved[0] if unresolved else 0
            if unresolved and unresolved[1]:
                try:
                    oldest_dt = datetime.fromisoformat(unresolved[1])
                    stats.oldest_unresolved_seconds = max(0.0, (now_dt - oldest_dt).total_seconds())
                except Exception:
                    pass

        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        stats.duration_ms = elapsed_ms

        # Update telemetry
        self.total_sweeps += 1
        self.total_reclaimed += stats.reclaimed_reservations
        self.total_held += stats.held_for_review
        self.total_channels_released += stats.channels_released
        self.last_sweep_at = now_dt
        self.last_stats = stats

        if stats.total_scanned > 0:
            log.info(
                "reaper_sweep_completed scanned=%d reclaimed=%d held_review=%d "
                "channels_released=%d duration_ms=%.2f",
                stats.total_scanned,
                stats.reclaimed_reservations,
                stats.held_for_review,
                stats.channels_released,
                stats.duration_ms,
            )

        return stats

    async def run(self, stop: asyncio.Event) -> None:
        """Asynchronous daemon execution loop.
        
        Runs continuous sweeps at configured intervals until the stop event is asserted.
        """
        lender_filter = self.cfg.lender_id if self.cfg else None
        log.info("reaper_daemon_started interval_s=%.2f lender_filter=%s",
                 self.sweep_interval_s, lender_filter or "ALL_TENANTS")

        while not stop.is_set():
            try:
                self.sweep(lender_id=lender_filter)
            except Exception as e:
                log.exception("reaper_sweep_failed: %s", e)

            try:
                await self.clock.sleep(self.sweep_interval_s)
            except asyncio.CancelledError:
                break

        log.info("reaper_daemon_stopped total_sweeps=%d total_reclaimed=%d total_channels_freed=%d",
                 self.total_sweeps, self.total_reclaimed, self.total_channels_released)
