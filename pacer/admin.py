"""Local campaign controls and evidence-based recovery.

Changes require --apply. The default previews changes on an in-memory copy.
Output contains status counts and attempt identifiers, never borrower details.
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from .clock import IST, SimClock
from .config import PacerConfig
from .dashboard import fetch_telemetry, render_dashboard
from .store import EvidenceConflict, Store


async def execute(args):
    path = Path(args.store).resolve(strict=True)
    clock = SimClock(datetime.now(IST), speed=1)
    if args.apply:
        store = Store(clock, str(path))
    else:
        source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        store = Store(clock)
        try:
            source.backup(store.db)
        finally:
            source.close()
        store._migrate()
    cfg = PacerConfig(lender_id=args.lender)
    try:
        if args.command in ("pause", "resume"):
            store.set_paused(cfg.lender_id, args.command == "pause")
        elif args.command == "recover":
            store.recover_expired(cfg.lender_id)
        elif args.command == "reconcile":
            if not args.evidence:
                raise ValueError("An evidence file is required")
            evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
            if not isinstance(evidence, dict):
                raise ValueError("Evidence must be an object")
            if evidence.get("kind") == "attempt":
                if evidence["lender_id"] != cfg.lender_id:
                    raise ValueError("Evidence belongs to another lender")
                await store.reconcile_attempt(evidence["attempt_id"], evidence["outcome"],
                                              evidence["reference"], cfg)
            elif evidence.get("kind") == "legacy":
                store.reconcile_legacy(evidence, cfg)
            else:
                raise ValueError("Unsupported evidence type")
        borrowers = [row for row in store.snapshot() if row["lender_id"] == cfg.lender_id]
        ids = {row["id"] for row in borrowers}
        unresolved = [a for a in store.attempts_snapshot()
                      if a["borrower_id"] in ids and a["state"] == "unknown"]
        return {
            "applied": args.apply,
            "paused": store.paused(cfg.lender_id),
            "status_counts": dict(Counter(row["status"] for row in borrowers)),
            "unresolved_attempt_ids": [row["id"] for row in unresolved],
            "unresolved_channels": sum(row["channel_held"] for row in unresolved),
            "legacy_policy_violations": store.recovery_violation_counts(cfg.lender_id),
        }
    finally:
        store.db.close()


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "pause", "resume", "recover", "reconcile", "dashboard"))
    parser.add_argument("--store", required=True)
    parser.add_argument("--lender", default="LENDER_A")
    parser.add_argument("--evidence")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.command == "dashboard":
        data = fetch_telemetry(Path(args.store), args.lender)
        print(render_dashboard(data, args.lender))
        return
    try:
        result = asyncio.run(execute(args))
    except EvidenceConflict:
        parser.exit(3, "Evidence conflict. Pause the campaign and compare the archived carrier export before resuming.\n")
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        # Never echo file payloads, SQL parameters, or external exception text.
        parser.exit(2, "Operation failed. Check the store, evidence schema and lender selection.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    cli()
