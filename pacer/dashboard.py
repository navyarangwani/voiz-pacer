"""Real-time operations terminal dashboard for the VOIZ Campaign Pacer.

Displays live trunk utilization, pacing rates, borrower state distribution,
and regulatory compliance invariant monitors. Connects in read-only mode
without locking active pacer workers. Standard library only.
"""
import argparse
from datetime import datetime, time, timezone
import os
from pathlib import Path
import re
import sqlite3
import sys
import time as _time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# ANSI color and style sequences
CLEAR_SCREEN = "\033[2J\033[H"
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
WHITE = "\033[37m"
BG_DARK = "\033[40m"


def progress_bar(current: int, total: int, width: int = 24, filled_char="█", empty_char="░", color=CYAN) -> str:
    if total <= 0:
        ratio = 0.0
    else:
        ratio = min(max(current / total, 0.0), 1.0)
    filled_len = int(round(ratio * width))
    empty_len = width - filled_len
    bar = f"{color}{filled_char * filled_len}{DIM}{empty_char * empty_len}{RESET}"
    pct = int(ratio * 100)
    return f"[{bar}] {current:2d}/{total:2d} ({pct:3d}%)"


def scan_log_redaction(log_path: Path | None = None) -> tuple[str, str, str]:
    """Scan configured log file for unmasked PII (Indian phone numbers).
    
    Returns (status, display_string, color).
    """
    if log_path is None:
        env_path = os.getenv("LOG_PATH")
        log_path = Path(env_path) if env_path else Path("logs/pacer.log")
    
    if not log_path.exists():
        return ("UNMEASURED", "UNMEASURED (Log stream not found)", YELLOW)
    
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            seek_pos = max(0, size - 131072)
            f.seek(seek_pos)
            content = f.read().decode("utf-8", errors="ignore")
        
        # Phone pattern: E.164 +91 or 10-digit Indian mobile starting with 6-9
        pattern = re.compile(r"(?:\+91[\-\s]?)?[6-9]\d{9}\b")
        matches = pattern.findall(content)
        if matches:
            return ("BREACH", f"BREACH ({len(matches)} unmasked)", RED)
        return ("PASSED", "PASSED (0)", GREEN)
    except Exception as e:
        return ("UNAVAILABLE", f"UNAVAILABLE ({e})", YELLOW)


def fetch_telemetry(db_path: Path, lender_id: str = "LENDER_A", now: datetime | None = None) -> dict:
    now_dt = now or datetime.now(IST)
    observed_at = now_dt.strftime("%Y-%m-%d %H:%M:%S IST")
    data = {
        "connected": False,
        "schema_valid": False,
        "observed_at": observed_at,
        "paused": False,
        "status_counts": {},
        "channel_held": 0,
        "capacity": 40,
        "rate_limit": 30,
        "starts_today": 0,
        "in_flight": 0,
        "ptp_today": 0,
        "outcomes": {},
        "unresolved_review": 0,
        "unresolved_held_channels": 0,
        "violations": {},
        "dup_calls": 0,
        "out_of_window": 0,
        "after_ptp": 0,
        "over_cap": 0,
        "invariants": {
            "window": ("UNAVAILABLE", "UNAVAILABLE (No database connection)", YELLOW),
            "duplicate": ("UNAVAILABLE", "UNAVAILABLE (No database connection)", YELLOW),
            "ptp": ("UNAVAILABLE", "UNAVAILABLE (No database connection)", YELLOW),
            "cap": ("UNAVAILABLE", "UNAVAILABLE (No database connection)", YELLOW),
            "redaction": scan_log_redaction(),
        }
    }
    if not db_path.exists():
        return data

    conn = None
    try:
        # Read-only URI connection prevents taking locks against active workers
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        # Pre-flight schema validation: check required tables
        required_tables = {"borrowers", "call_attempts", "campaigns", "trunks"}
        existing_tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not required_tables.issubset(existing_tables):
            missing = required_tables - existing_tables
            data["invariants"] = {
                k: ("UNAVAILABLE", f"UNAVAILABLE (Missing table: {next(iter(missing))})", YELLOW)
                for k in data["invariants"]
            }
            data["invariants"]["redaction"] = scan_log_redaction()
            return data

        data["schema_valid"] = True

        # Campaign status
        r = cur.execute("SELECT paused FROM campaigns WHERE lender_id=?", (lender_id,)).fetchone()
        data["paused"] = bool(r and r[0])

        # Trunk configuration
        r = cur.execute("SELECT capacity, rate FROM trunks WHERE id='default'").fetchone()
        if r:
            data["capacity"] = r["capacity"]
            data["rate_limit"] = r["rate"]

        # Borrower status distribution
        rows = cur.execute(
            "SELECT status, count(*) AS cnt FROM borrowers WHERE lender_id=? GROUP BY status",
            (lender_id,),
        ).fetchall()
        data["status_counts"] = {row["status"]: row["cnt"] for row in rows}

        # Active channels held
        r = cur.execute(
            """SELECT count(*) FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.channel_held=1""",
            (lender_id,),
        ).fetchone()
        data["channel_held"] = r[0] if r else 0

        # Unresolved attempts in review
        r = cur.execute(
            """SELECT count(*) FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.state='unknown'""",
            (lender_id,),
        ).fetchone()
        data["unresolved_review"] = r[0] if r else 0

        # Unresolved held channels
        r_held = cur.execute(
            """SELECT count(*) FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.state='unknown' AND a.channel_held=1""",
            (lender_id,),
        ).fetchone()
        data["unresolved_held_channels"] = r_held[0] if r_held else 0

        # Attempts today
        today = now_dt.date().isoformat()
        rows = cur.execute(
            """SELECT outcome, count(*) AS cnt FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.day=? GROUP BY outcome""",
            (lender_id, today),
        ).fetchall()
        outcomes = {row["outcome"]: row["cnt"] for row in rows if row["outcome"]}
        data["outcomes"] = outcomes

        # Confirmed starts: strictly RETRYABLE | TERMINAL
        # Decouples vendor 429 rejections and unknown outcomes from starts_today
        CONFIRMED_OUTCOMES = {"busy", "no_answer", "failed", "ptp", "refused", "callback"}
        data["starts_today"] = sum(v for k, v in outcomes.items() if k in CONFIRMED_OUTCOMES)
        data["ptp_today"] = outcomes.get("ptp", 0)

        # In-flight active calls
        r_flight = cur.execute(
            """SELECT count(*) FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.day=? AND a.state='submitting' AND a.ended_at IS NULL""",
            (lender_id, today),
        ).fetchone()
        data["in_flight"] = r_flight[0] if r_flight else 0

        # Compliance / Invariant verification from call_attempts (dials placed)
        calls = cur.execute(
            """SELECT a.borrower_id, a.started_at, a.outcome FROM call_attempts a
               JOIN borrowers b ON b.id = a.borrower_id
               WHERE b.lender_id=? AND a.day=? AND a.outcome IN ('busy', 'no_answer', 'failed', 'ptp', 'refused')
               ORDER BY a.started_at ASC""",
            (lender_id, today),
        ).fetchall()

        by_b = {}
        for c in calls:
            by_b.setdefault(c["borrower_id"], []).append(c)

        for bid, bcalls in by_b.items():
            ptp_seen = False
            for i, c in enumerate(bcalls):
                start = datetime.fromisoformat(c["started_at"]).astimezone(IST)
                # Check window (08:00 to 19:00 IST)
                if not (time(8, 0) <= start.time() < time(19, 0)):
                    data["out_of_window"] += 1
                # Check 10-minute duplicate dials
                if i > 0:
                    prev_start = datetime.fromisoformat(bcalls[i - 1]["started_at"]).astimezone(IST)
                    if (start - prev_start).total_seconds() < 600:
                        data["dup_calls"] += 1
                if ptp_seen:
                    data["after_ptp"] += 1
                if c["outcome"] == "ptp":
                    ptp_seen = True
            if len(bcalls) > 3:
                data["over_cap"] += 1

        # All queries succeeded: mark connected and set verified invariant statuses
        data["connected"] = True
        data["invariants"]["window"] = (
            "PASSED" if data["out_of_window"] == 0 else "BREACH",
            "PASSED (0)" if data["out_of_window"] == 0 else f"BREACH ({data['out_of_window']})",
            GREEN if data["out_of_window"] == 0 else RED,
        )
        data["invariants"]["duplicate"] = (
            "PASSED" if data["dup_calls"] == 0 else "BREACH",
            "PASSED (0)" if data["dup_calls"] == 0 else f"BREACH ({data['dup_calls']})",
            GREEN if data["dup_calls"] == 0 else RED,
        )
        data["invariants"]["ptp"] = (
            "PASSED" if data["after_ptp"] == 0 else "BREACH",
            "PASSED (0)" if data["after_ptp"] == 0 else f"BREACH ({data['after_ptp']})",
            GREEN if data["after_ptp"] == 0 else RED,
        )
        data["invariants"]["cap"] = (
            "PASSED" if data["over_cap"] == 0 else "BREACH",
            "PASSED (0)" if data["over_cap"] == 0 else f"BREACH ({data['over_cap']})",
            GREEN if data["over_cap"] == 0 else RED,
        )
        data["invariants"]["redaction"] = scan_log_redaction()

    except Exception as e:
        data["connected"] = False
        data["error"] = str(e)
        data["invariants"] = {
            k: ("UNAVAILABLE", f"UNAVAILABLE ({e})", YELLOW)
            for k in data["invariants"]
        }
        data["invariants"]["redaction"] = scan_log_redaction()
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return data


def render_dashboard(data: dict, lender_id: str = "LENDER_A", now: datetime | None = None) -> str:
    now_ist = now or datetime.now(IST)
    now_str = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")
    time_only = now_ist.time()

    # Calling window evaluation
    in_window = time(8, 0) <= time_only < time(19, 0)
    window_badge = (
        f"{GREEN}{BOLD}● ACTIVE (08:00 - 19:00 IST){RESET}"
        if in_window
        else f"{RED}{BOLD}■ CLOSED (Calls Blocked){RESET}"
    )

    # Campaign status badge
    if not data["connected"] or not data.get("schema_valid"):
        status_badge = f"{YELLOW}{BOLD}[DATABASE UNAVAILABLE / UNMIGRATED]{RESET}"
    elif data["paused"]:
        status_badge = f"{YELLOW}{BOLD}[PAUSED BY OPERATOR]{RESET}"
    else:
        status_badge = f"{GREEN}{BOLD}[RUNNING / PACING]{RESET}"

    capacity = data["capacity"]
    channels_in_use = data["channel_held"]
    rate_limit = data["rate_limit"]

    status_counts = data["status_counts"]
    pending = status_counts.get("pending", 0)
    in_progress = status_counts.get("in_progress", 0)
    done = status_counts.get("done", 0)
    review = status_counts.get("review", 0)
    total_borrowers = sum(status_counts.values())

    outcomes = data["outcomes"]
    ptp = data["ptp_today"]
    busy = outcomes.get("busy", 0)
    no_ans = outcomes.get("no_answer", 0)
    failed = outcomes.get("failed", 0)
    cancelled = outcomes.get("cancelled", 0)
    rate_limited = outcomes.get("rate_limited", 0)

    # Invariant checks
    w_color = GREEN if data["out_of_window"] == 0 else RED
    dup_color = GREEN if data["dup_calls"] == 0 else RED
    ptp_color = GREEN if data["after_ptp"] == 0 else RED
    cap_color = GREEN if data["over_cap"] == 0 else RED

    lines = [
        f"{BOLD}{BLUE}================================================================================{RESET}",
        f"{BOLD}{CYAN}   PREDIXION AI  ::  VOIZ PACER REAL-TIME OPERATIONS DASHBOARD{RESET}",
        f"{BOLD}{BLUE}================================================================================{RESET}",
        f" Current Time:  {BOLD}{WHITE}{now_str}{RESET}   Calling Window: {window_badge}",
        f" Campaign:      {BOLD}{WHITE}{lender_id}{RESET}                  Campaign State: {status_badge}",
        f"{DIM}────────────────────────────────────────────────────────────────────────────────{RESET}",
        f"{BOLD}{WHITE}TELEPHONY TRUNK & CAPACITY (Little's Law Bound: 40 ch / ~1,269 calls/hr){RESET}",
        f"  Trunk Channels : {progress_bar(channels_in_use, capacity, width=28, color=CYAN)}",
        f"  Trunk Headroom : {capacity - channels_in_use:2d} channels free   |  Unresolved Held: {data.get('unresolved_held_channels', 0):2d} (Review: {data['unresolved_review']:2d})",
        f"  Start Rate Cap : {rate_limit:2d} starts/minute       |  Vendor 429 Rejections  : {rate_limited:2d}",
        f"{DIM}────────────────────────────────────────────────────────────────────────────────{RESET}",
        f"{BOLD}{WHITE}BORROWER BOOK DISTRIBUTION (Total Borrowers: {total_borrowers:,}){RESET}",
        f"  • Pending Backlog : {pending:>6,d} ({pending/max(total_borrowers,1)*100:4.1f}%)    • Done / Closed     : {done:>6,d} ({done/max(total_borrowers,1)*100:4.1f}%)",
        f"  • In-Progress Live: {in_progress:>6,d} ({in_progress/max(total_borrowers,1)*100:4.1f}%)    • Held for Review   : {review:>6,d} ({review/max(total_borrowers,1)*100:4.1f}%)",
        f"{DIM}────────────────────────────────────────────────────────────────────────────────{RESET}",
        f"{BOLD}{WHITE}TODAY'S OUTCOMES & RECOVERY METRICS{RESET}",
        f"  • Dials Placed    : {data['starts_today']:>6,d} (In-Flight: {data.get('in_flight', 0)}) • Promise to Pay (PTP): {BOLD}{GREEN}{ptp:>6,d}{RESET}",
        f"  • Busy Line       : {busy:>6,d}             • No Answer Timeout   : {no_ans:>6,d}",
        f"  • Carrier Failures: {failed:>6,d}             • Local Deferred/Drop : {cancelled:>6,d}",
        f"{DIM}────────────────────────────────────────────────────────────────────────────────{RESET}",
        f"{BOLD}{WHITE}REGULATORY INVARIANTS & BORROWER SAFETY AUDIT{RESET}",
        f"  [1] No Calls After 19:00 IST     : {data['invariants']['window'][2]}{data['invariants']['window'][1]}{RESET}  (RBI Fair Practices)",
        f"  [2] No Duplicate Dials (< 10m)   : {data['invariants']['duplicate'][2]}{data['invariants']['duplicate'][1]}{RESET}  (Anti-Harassment)",
        f"  [3] No Calls After Confirmed PTP : {data['invariants']['ptp'][2]}{data['invariants']['ptp'][1]}{RESET}  (Terminal Invariant)",
        f"  [4] Daily Attempt Cap (<= 3)     : {data['invariants']['cap'][2]}{data['invariants']['cap'][1]}{RESET}  (Daily Budget Policy)",
        f"  [5] Log Redaction (Zero PII)     : {data['invariants']['redaction'][2]}{data['invariants']['redaction'][1]}{RESET}  (DPDP Act 2023)",
        f"{BOLD}{BLUE}================================================================================{RESET}",
        f"{DIM}Press Ctrl+C to exit dashboard. Refresh interval: 1.0s. Connect mode: read-only.{RESET}",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Live terminal dashboard for VOIZ Campaign Pacer")
    parser.add_argument("--store", default=".state/pacer.sqlite", help="Path to pacer sqlite database")
    parser.add_argument("--lender", default="LENDER_A", help="Lender ID (default: LENDER_A)")
    parser.add_argument("--once", action="store_true", help="Print dashboard once and exit (non-interactive)")
    parser.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds (default: 1.0)")
    args = parser.parse_args()

    db_path = Path(args.store)

    if args.once:
        data = fetch_telemetry(db_path, args.lender)
        print(render_dashboard(data, args.lender))
        return

    try:
        # Enable ANSI virtual terminal processing on Windows if available
        os.system("")
        while True:
            data = fetch_telemetry(db_path, args.lender)
            sys.stdout.write(CLEAR_SCREEN)
            sys.stdout.write(render_dashboard(data, args.lender) + "\n")
            sys.stdout.flush()
            _time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nExiting dashboard.")


if __name__ == "__main__":
    main()
