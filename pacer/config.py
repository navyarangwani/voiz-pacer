"""Runtime configuration for the VOIZ campaign pacer.

Values mirror the production config for Lender A's collections campaign
(lender name anonymised). Override via sim/run_campaign.py CLI flags.
"""
from dataclasses import dataclass, field
from datetime import time


@dataclass
class PacerConfig:
    # --- capacity ---
    max_concurrency: int = 40          # SIP channels licensed on the trunk
    workers: int = 40                  # dispatcher coroutines
    scheduler_replicas: int = 2        # HA: two pacer pods run the scheduler loop

    # --- scheduler ---
    scheduler_tick_s: int = 60         # sim seconds between scheduler ticks
    batch_size: int = 200              # borrowers fetched per tick
    queue_high_watermark: int = 300    # stop enqueueing above this backlog

    # --- dialing ---
    dial_timeout_s: int = 600          # hard cap on a single call (setup + conversation)

    # --- compliance (RBI Fair Practices Code / recovery-agent norms) ---
    window_start: time = time(8, 0)
    window_end: time = time(19, 0)
    max_attempts_per_day: int = 3

    # --- retry ---
    retry_base_minutes: int = 30

    lender_id: str = "LENDER_A"
    extra: dict = field(default_factory=dict)

    trunk_id: str = "default"
    starts_per_minute: int = 30
    closing_margin_s: float = 5.0
    claim_lease_s: int = 60
    vendor_retry_s: int = 60
    grant_lifetime_s: float = 1.0

    def __post_init__(self):
        for value in (self.max_concurrency, self.workers, self.scheduler_replicas,
                      self.starts_per_minute, self.max_attempts_per_day,
                      self.dial_timeout_s, self.claim_lease_s, self.vendor_retry_s):
            if value <= 0:
                raise ValueError("Capacity, budgets and deadlines must be positive")
        if self.closing_margin_s < 0 or self.grant_lifetime_s <= 0 or self.window_start >= self.window_end:
            raise ValueError("Invalid calling window")
