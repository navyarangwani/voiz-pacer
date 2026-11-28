"""Compliance rules for outbound collections calls."""
from datetime import datetime, timedelta

from .clock import IST

from .config import PacerConfig


def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
    """Borrowers may only be called between 08:00 and 19:00."""
    if now.tzinfo is None:
        raise ValueError("Calling decisions require an aware timestamp")
    return cfg.window_start <= now.astimezone(IST).time() < cfg.window_end


def can_submit(now: datetime, cfg: PacerConfig) -> bool:
    return within_calling_window(now, cfg) and within_calling_window(
        now + timedelta(seconds=cfg.closing_margin_s), cfg
    )


def next_window(at: datetime, cfg: PacerConfig) -> datetime:
    at = at.astimezone(IST)
    if at.time() < cfg.window_start:
        return datetime.combine(at.date(), cfg.window_start, IST)
    if at.time() >= cfg.window_end:
        return datetime.combine(at.date() + timedelta(days=1), cfg.window_start, IST)
    return at


def attempts_remaining(attempts_today: int, cfg: PacerConfig) -> bool:
    return attempts_today < cfg.max_attempts_per_day
