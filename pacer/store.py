"""Transactional SQLite stand-in for the production borrower store.

Transactions contain no awaits. File-backed stores support independent connections
and restart tests. Unknown submissions remain held until evidence reconciles them.
"""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from .clock import IST
from .compliance import can_submit, next_window, within_calling_window
from .retry import RETRYABLE, TERMINAL, next_attempt_at

DB_ROUNDTRIP_S = 0.02

SCHEMA = """
CREATE TABLE IF NOT EXISTS borrowers (
    id INTEGER PRIMARY KEY, lender_id TEXT NOT NULL, name TEXT NOT NULL,
    phone TEXT NOT NULL, amount_due INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL, last_outcome TEXT
);
CREATE TABLE IF NOT EXISTS call_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, borrower_id INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL, started_at TEXT NOT NULL,
    ended_at TEXT, outcome TEXT
);
CREATE TABLE IF NOT EXISTS campaigns (
    lender_id TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trunks (
    id TEXT PRIMARY KEY, next_start TEXT NOT NULL, capacity INTEGER NOT NULL,
    rate INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_evidence (
    reference TEXT PRIMARY KEY, borrower_id INTEGER NOT NULL,
    recorded_at TEXT NOT NULL, action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_violations (
    reference TEXT NOT NULL REFERENCES recovery_evidence(reference),
    code TEXT NOT NULL, affected_calls INTEGER NOT NULL,
    PRIMARY KEY (reference, code)
);
"""


@dataclass
class Borrower:
    id: int
    lender_id: str
    name: str
    phone: str
    amount_due: int
    status: str
    attempts: int
    next_attempt_at: str
    last_outcome: str | None
    version: int = 0
    attempt_day: str = ""


def due_time(value):
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.tzinfo is None:
        raise ValueError("A due time requires an explicit offset")
    return instant.astimezone(IST).isoformat()


class EvidenceConflict(ValueError):
    """An existing evidence reference needs operator review."""


class Store:
    def __init__(self, clock, path=":memory:"):
        self.clock = clock
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self._migrate()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _migrate(self):
        self.db.executescript(SCHEMA)
        columns = {
            "recovery_evidence": {"digest": "TEXT"},
            "borrowers": {"version": "INTEGER NOT NULL DEFAULT 0",
                          "attempt_day": "TEXT NOT NULL DEFAULT ''"},
            "call_attempts": {"state": "TEXT NOT NULL DEFAULT 'legacy'",
                              "day": "TEXT NOT NULL DEFAULT ''",
                              "version": "INTEGER NOT NULL DEFAULT 0",
                              "lease_until": "TEXT", "trunk_id": "TEXT",
                              "channel_held": "INTEGER NOT NULL DEFAULT 0",
                              "charged": "INTEGER NOT NULL DEFAULT 0"},
        }
        with self.transaction():
            for table, additions in columns.items():
                existing = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
                for name, declaration in additions.items():
                    if name not in existing:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
            if self.db.execute("PRAGMA user_version").fetchone()[0] < 1:
                for row in self.db.execute("SELECT id,next_attempt_at FROM borrowers ORDER BY id"):
                    canonical = due_time(row["next_attempt_at"])
                    if canonical != row["next_attempt_at"]:
                        self.db.execute("UPDATE borrowers SET next_attempt_at=? WHERE id=?",
                                        (canonical, row["id"]))
                self.db.execute("PRAGMA user_version=1")
            # Original counters cannot establish which calls the vendor accepted.
            self.db.execute("""UPDATE borrowers SET status='review'
                WHERE attempt_day='' AND (attempts>0 OR status='in_progress'
                    OR id IN (SELECT borrower_id FROM call_attempts WHERE state='legacy'))
                AND COALESCE(last_outcome,'') NOT IN ('ptp','refused')""")
            self.db.execute("""UPDATE borrowers SET status='done', last_outcome='ptp'
                WHERE last_outcome='ptp' OR id IN
                    (SELECT borrower_id FROM call_attempts WHERE outcome='ptp')""")
            self.db.execute("UPDATE borrowers SET status='done' WHERE last_outcome='refused'")
            self.db.execute("CREATE INDEX IF NOT EXISTS due_borrowers ON borrowers(lender_id,status,next_attempt_at)")
            self.db.execute("CREATE INDEX IF NOT EXISTS attempts_by_borrower ON call_attempts(borrower_id,day,state)")
            self.db.execute("CREATE INDEX IF NOT EXISTS held_channels ON call_attempts(trunk_id,channel_held)")
            self.db.execute("CREATE INDEX IF NOT EXISTS expired_attempts ON call_attempts(state,lease_until)")

    async def _rt(self):
        await self.clock.sleep(DB_ROUNDTRIP_S)

    def seed(self, rows):
        with self.transaction():
            self.db.executemany("""INSERT INTO borrowers
                (id,lender_id,name,phone,amount_due,next_attempt_at)
                VALUES (:id,:lender_id,:name,:phone,:amount_due,:next_attempt_at)""",
                (dict(row, next_attempt_at=due_time(row["next_attempt_at"])) for row in rows))

    async def get(self, borrower_id):
        await self._rt()
        row = self.db.execute("SELECT * FROM borrowers WHERE id=?", (borrower_id,)).fetchone()
        return Borrower(**dict(row)) if row else None

    def paused(self, lender_id):
        row = self.db.execute("SELECT paused FROM campaigns WHERE lender_id=?", (lender_id,)).fetchone()
        return bool(row and row[0])

    def set_paused(self, lender_id, paused):
        with self.transaction():
            self.db.execute("INSERT INTO campaigns VALUES (?,?) ON CONFLICT(lender_id) DO UPDATE SET paused=excluded.paused",
                            (lender_id, int(paused)))

    async def fetch_due(self, now, max_attempts, limit, lender_id="LENDER_A"):
        await self._rt()
        if self.paused(lender_id):
            return []
        rows = self.db.execute("""SELECT * FROM borrowers WHERE lender_id=? AND status='pending'
            AND next_attempt_at<=? AND (attempt_day<>? OR attempts<?)
            ORDER BY next_attempt_at,id LIMIT ?""",
            (lender_id, due_time(now), now.astimezone(IST).date().isoformat(), max_attempts, limit))
        return [Borrower(**dict(row)) for row in rows]

    async def claim_due_attempt(self, item, cfg):
        await self._rt()
        now = self.clock.now()
        day = now.astimezone(IST).date().isoformat()
        with self.transaction():
            row = self.db.execute("SELECT * FROM borrowers WHERE id=?", (item.borrower_id,)).fetchone()
            if (not row or row['lender_id'] != cfg.lender_id or item.lender_id != cfg.lender_id
                    or row['status'] != 'pending' or row['version'] != item.version
                    or row['next_attempt_at'] > due_time(now) or self.paused(cfg.lender_id)
                    or not can_submit(now, cfg)):
                return None
            count = row['attempts'] if row['attempt_day'] == day else 0
            if count >= cfg.max_attempts_per_day:
                return None
            self.db.execute("UPDATE borrowers SET status='in_progress',attempts=?,attempt_day=? WHERE id=?",
                            (count, day, item.borrower_id))
            cur = self.db.execute("""INSERT INTO call_attempts
                (borrower_id,attempt_no,started_at,state,day,version,lease_until)
                VALUES (?,?,?,'reserved',?,?,?)""",
                (item.borrower_id, count + 1, now.isoformat(), day, item.version,
                 (now + timedelta(seconds=cfg.claim_lease_s)).isoformat()))
            return cur.lastrowid

    async def begin_submission(self, attempt_id, cfg):
        """Return (admitted, wait_seconds). None means the claim is no longer valid."""
        await self._rt()
        now = self.clock.now()
        with self.transaction():
            row = self.db.execute("""SELECT a.*, b.status, b.lender_id,
                b.version AS borrower_version FROM call_attempts a
                JOIN borrowers b ON b.id=a.borrower_id WHERE a.id=?""", (attempt_id,)).fetchone()
            if (not row or row['state'] != 'reserved' or row['status'] != 'in_progress'
                    or row['version'] != row['borrower_version'] or row['lease_until'] <= now.isoformat()
                    or row['lender_id'] != cfg.lender_id or self.paused(cfg.lender_id)
                    or not can_submit(now, cfg)):
                return None
            self.db.execute("INSERT OR IGNORE INTO trunks VALUES (?,?,?,?)",
                            (cfg.trunk_id, now.isoformat(), cfg.max_concurrency, cfg.starts_per_minute))
            trunk = self.db.execute("SELECT * FROM trunks WHERE id=?", (cfg.trunk_id,)).fetchone()
            if trunk['capacity'] != cfg.max_concurrency or trunk['rate'] != cfg.starts_per_minute:
                raise ValueError("Workers disagree on trunk capacity")
            held = self.db.execute("SELECT COUNT(*) FROM call_attempts WHERE trunk_id=? AND channel_held=1",
                                   (cfg.trunk_id,)).fetchone()[0]
            wait = (datetime.fromisoformat(trunk['next_start']) - now).total_seconds()
            if held >= trunk['capacity'] or wait > 0:
                return False, max(1.0, wait)
            # Persist before submission. Paused workers cannot reclaim this permission.
            self.db.execute("UPDATE trunks SET next_start=? WHERE id=?",
                            ((now + timedelta(seconds=60 / cfg.starts_per_minute + 0.1)).isoformat(), cfg.trunk_id))
            self.db.execute("""UPDATE call_attempts SET state='submitting',trunk_id=?,
                channel_held=1, started_at=?, lease_until=? WHERE id=?""",
                (cfg.trunk_id, now.isoformat(),
                 (now + timedelta(seconds=cfg.dial_timeout_s + cfg.claim_lease_s)).isoformat(), attempt_id))
            return True, 0

    async def finish_attempt(self, attempt_id, outcome, cfg, *, channel_ended=True):
        if outcome not in RETRYABLE | TERMINAL | {'rate_limited','unknown','cancelled'}:
            raise ValueError("Unsupported call outcome")
        await self._rt()
        with self.transaction():
            return self._finish(attempt_id, outcome, cfg, channel_ended)

    def submission_allowed(self, attempt_id, cfg):
        """Final check inside the dial coroutine, after task scheduling delays."""
        now = self.clock.now()
        row = self.db.execute("""SELECT a.*, b.status, b.version AS borrower_version,
            b.lender_id FROM call_attempts a JOIN borrowers b ON b.id=a.borrower_id
            WHERE a.id=?""", (attempt_id,)).fetchone()
        return bool(row and row['state'] == 'submitting' and row['status'] == 'in_progress'
                    and row['version'] == row['borrower_version'] and row['lender_id'] == cfg.lender_id
                    and (now - datetime.fromisoformat(row['started_at'])).total_seconds() <= cfg.grant_lifetime_s
                    and can_submit(now, cfg) and not self.paused(cfg.lender_id))

    def _finish(self, attempt_id, outcome, cfg, channel_ended, *, reconciled=False):
        now = self.clock.now()
        a = self.db.execute("SELECT * FROM call_attempts WHERE id=?", (attempt_id,)).fetchone()
        if not a or a['state'] == 'finished':
            return False
        if a['state'] == 'unknown' and outcome != 'unknown' and not reconciled:
            return False
        b = self.db.execute("SELECT * FROM borrowers WHERE id=?", (a['borrower_id'],)).fetchone()
        if b['lender_id'] != cfg.lender_id:
            raise ValueError("Attempt belongs to another lender")
        charged = outcome in RETRYABLE | TERMINAL
        if charged and a['state'] not in ('submitting', 'unknown'):
            raise ValueError("A call must be submitted before it can be charged")
        self.db.execute("""UPDATE call_attempts SET state=?,outcome=?,ended_at=?,charged=?,channel_held=? WHERE id=?""",
            ('unknown' if outcome == 'unknown' else 'finished', outcome, now.isoformat(),
             int(charged), int(not channel_ended and a['channel_held']), attempt_id))
        if outcome == 'rate_limited' and a['trunk_id']:
            self.db.execute("UPDATE trunks SET next_start=MAX(next_start,?) WHERE id=?",
                ((now + timedelta(seconds=cfg.vendor_retry_s)).isoformat(), a['trunk_id']))
        # Terminal outcomes survive stale completions. A late PTP also closes work.
        terminal = b['last_outcome'] in TERMINAL or outcome in TERMINAL
        if b['version'] != a['version'] and not terminal:
            return True
        budget_day = max(b['attempt_day'], a['day'])
        count = self.db.execute("SELECT COUNT(*) FROM call_attempts WHERE borrower_id=? AND day=? AND charged=1",
                                (b['id'], budget_day)).fetchone()[0]
        next_at = now
        status = 'pending'
        final_outcome = outcome
        if terminal:
            status = 'done'
            if 'ptp' in (b['last_outcome'], outcome):
                final_outcome = 'ptp'
            else:
                final_outcome = b['last_outcome'] if b['last_outcome'] in TERMINAL else outcome
        elif outcome == 'unknown':
            status = 'review'
        elif outcome == 'rate_limited':
            next_at = now + timedelta(seconds=cfg.vendor_retry_s)
        elif charged:
            next_at = next_attempt_at(now, count, cfg)
            if count >= cfg.max_attempts_per_day and a['day'] == now.astimezone(IST).date().isoformat():
                next_at = datetime.combine(now.astimezone(IST).date() + timedelta(days=1), cfg.window_start, IST)
        self.db.execute("""UPDATE borrowers SET status=?,attempts=?,attempt_day=?,
            next_attempt_at=?,last_outcome=?,version=version+? WHERE id=?""",
            (status, count, budget_day, next_window(next_at, cfg).isoformat(), final_outcome,
             int(outcome != 'unknown'), b['id']))
        return True

    def snapshot(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM borrowers")]

    def recover_expired(self, lender_id=None):
        """Recover abandoned reservations; hold ambiguous external submissions."""
        now = self.clock.now().isoformat()
        counts = {'released': 0, 'held': 0}
        with self.transaction():
            expired = self.db.execute("""SELECT a.* FROM call_attempts a
                JOIN borrowers b ON b.id=a.borrower_id
                WHERE a.state IN ('reserved','submitting') AND a.lease_until<=?
                AND (? IS NULL OR b.lender_id=?)""", (now, lender_id, lender_id)).fetchall()
            for attempt in expired:
                submitted = attempt['state'] == 'submitting'
                state = 'unknown' if submitted else 'finished'
                status = 'review' if submitted else 'pending'
                outcome = 'unknown' if submitted else 'cancelled'
                self.db.execute("UPDATE call_attempts SET state=?,outcome=?,ended_at=? WHERE id=?",
                                (state, outcome, now, attempt['id']))
                self.db.execute("""UPDATE borrowers SET status=?,version=version+?
                    WHERE id=? AND version=? AND status='in_progress'""",
                    (status, int(not submitted), attempt['borrower_id'], attempt['version']))
                counts['held' if submitted else 'released'] += 1
        return counts

    async def reconcile_attempt(self, attempt_id, outcome, reference, cfg):
        """Operator-confirmed final carrier evidence. Safe to retry the same reference."""
        if not reference or len(reference) > 128:
            raise ValueError("A short opaque evidence reference is required")
        if outcome not in RETRYABLE | TERMINAL | {'not_placed'}:
            raise ValueError("Reconciliation requires a definitive vendor outcome")
        await self._rt()
        # finish_attempt and its evidence marker must commit together. The inner
        # method accepts an existing transaction only for this controlled path.
        with self.transaction():
            evidence = self.db.execute("SELECT * FROM recovery_evidence WHERE reference=?", (reference,)).fetchone()
            if evidence:
                if evidence['action'] != f'attempt:{attempt_id}:{outcome}':
                    raise ValueError("Evidence reference already used for a different decision")
                return False
            attempt = self.db.execute("""SELECT a.*,b.lender_id FROM call_attempts a
                JOIN borrowers b ON b.id=a.borrower_id WHERE a.id=?""", (attempt_id,)).fetchone()
            if not attempt or attempt['lender_id'] != cfg.lender_id or attempt['state'] != 'unknown':
                raise ValueError("Attempt must be unresolved and belong to this lender")
            self._finish(attempt_id, 'cancelled' if outcome == 'not_placed' else outcome,
                         cfg, True, reconciled=True)
            self.db.execute("INSERT INTO recovery_evidence(reference,borrower_id,recorded_at,action) VALUES (?,?,?,?)",
                (reference, attempt['borrower_id'], self.clock.now().isoformat(), f'attempt:{attempt_id}:{outcome}'))
            return True

    def reconcile_legacy(self, evidence, cfg):
        """Recover an original borrower using a complete vendor ledger for one day.

        Accepted evidence contains opaque IDs, timestamps and outcomes only.
        Existing local PTP history always survives a correction of attempt counts.
        Historical policy violations are imported and flagged with the evidence.
        """
        reference = evidence['reference']
        borrower_id = evidence['borrower_id']
        day = evidence.get('day')
        if (not reference or len(reference) > 128 or evidence.get('complete') is not True
                or evidence['lender_id'] != cfg.lender_id):
            raise ValueError("Complete, lender-scoped vendor evidence is required")
        if day:
            datetime.strptime(day, '%Y-%m-%d')
        calls = evidence.get('calls')
        if not isinstance(calls, list):
            raise ValueError("Legacy calls must be a list")
        now = self.clock.now()
        canonical_calls = []
        ids = set()
        out_of_window = 0
        call_dates = set()
        calls_by_day = {}
        for call in calls:
            started = datetime.fromisoformat(call['started_at'])
            if started.tzinfo is None:
                raise ValueError("Call timestamp requires timezone offset")
            c_day = started.astimezone(IST).date().isoformat()
            call_dates.add(c_day)
            calls_by_day[c_day] = calls_by_day.get(c_day, 0) + 1
            if day and not evidence.get('multi_day') and not evidence.get('days') and c_day != day:
                raise ValueError("Invalid or duplicate vendor call evidence")
            if (started > now or call['outcome'] not in RETRYABLE | TERMINAL
                    or not isinstance(call['vendor_call_id'], str) or not call['vendor_call_id'] or call['vendor_call_id'] in ids):
                raise ValueError("Invalid or duplicate vendor call evidence")
            ids.add(call['vendor_call_id'])
            canonical_calls.append((call['vendor_call_id'], started.astimezone(IST).isoformat(), call['outcome']))
            if not within_calling_window(started, cfg):
                out_of_window += 1
        covered_days = set(call_dates)
        if evidence.get('days'):
            for d in evidence['days']:
                datetime.strptime(d, '%Y-%m-%d')
                covered_days.add(d)
        if evidence.get('covered_days'):
            for d in evidence['covered_days']:
                datetime.strptime(d, '%Y-%m-%d')
                covered_days.add(d)
        if day:
            covered_days.add(day)
            if not call_dates:
                call_dates.add(day)
        if len(covered_days) <= 1:
            primary_day = next(iter(covered_days)) if covered_days else day
            action_tag = f'legacy:{primary_day}'
            payload = [1, cfg.lender_id, borrower_id, primary_day, sorted(canonical_calls)]
        else:
            action_tag = f'legacy:{",".join(sorted(covered_days))}'
            payload = [2, cfg.lender_id, borrower_id, sorted(covered_days), sorted(canonical_calls)]
        digest = hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode()).hexdigest()
        cap_exceeded = sum(max(0, count - cfg.max_attempts_per_day) for count in calls_by_day.values())
        violations = {
            'daily_attempt_cap_exceeded': cap_exceeded,
            'outside_calling_window': out_of_window,
        }
        if any(d > now.astimezone(IST).date().isoformat() for d in covered_days):
            raise ValueError("Vendor evidence cannot cover a future day")
        with self.transaction():
            recorded = self.db.execute("SELECT * FROM recovery_evidence WHERE reference=?", (reference,)).fetchone()
            if recorded:
                if recorded['borrower_id'] != borrower_id or recorded['action'] != action_tag:
                    raise EvidenceConflict("Evidence reference already used")
                if recorded["digest"] != digest:
                    raise EvidenceConflict("Legacy evidence changed or predates digest verification")
                return False
            b = self.db.execute("SELECT * FROM borrowers WHERE id=? AND lender_id=?",
                                (borrower_id, cfg.lender_id)).fetchone()
            if not b or b['attempt_day'] or b['status'] not in ('review','done'):
                raise ValueError("Borrower is not awaiting legacy recovery")
            if not self.paused(cfg.lender_id):
                raise ValueError("Pause the campaign before correcting its legacy ledger")
            if self.db.execute("SELECT 1 FROM call_attempts WHERE borrower_id=? AND state<>'legacy'",
                               (borrower_id,)).fetchone():
                raise ValueError("Reconcile individual current attempts before legacy recovery")
            legacy_days = {datetime.fromisoformat(row[0]).astimezone(IST).date().isoformat()
                           for row in self.db.execute("SELECT started_at FROM call_attempts WHERE borrower_id=?",
                                                      (borrower_id,))}
            if legacy_days:
                if len(covered_days) <= 1 and day and not evidence.get('multi_day') and not evidence.get('days') and not evidence.get('covered_days'):
                    if legacy_days != {day}:
                        raise ValueError("Evidence must cover the entire affected legacy calling day")
                else:
                    if not legacy_days.issubset(covered_days):
                        raise ValueError("Evidence must cover all affected legacy calling days")
            outcomes = {c['outcome'] for c in calls}
            terminal = b['last_outcome'] if b['last_outcome'] in TERMINAL else None
            if 'ptp' in outcomes:
                terminal = 'ptp'
            elif not terminal and 'refused' in outcomes:
                terminal = 'refused'
            today_str = now.astimezone(IST).date().isoformat()
            today_calls = [c for c in calls if datetime.fromisoformat(c['started_at']).astimezone(IST).date().isoformat() == today_str]
            today_count = len(today_calls)
            if today_calls:
                borrower_day = today_str
                borrower_attempts = today_count
            elif covered_days:
                borrower_day = max(covered_days)
                borrower_attempts = calls_by_day.get(borrower_day, 0)
            else:
                borrower_day = day or today_str
                borrower_attempts = 0

            count = borrower_attempts
            next_at = now
            if calls:
                latest = max(datetime.fromisoformat(c['started_at']) for c in calls)
                # CDR starts do not establish call end. Retain a full call timeout
                # plus normal retry spacing before allowing another submission.
                next_at = max(now, next_attempt_at(latest + timedelta(seconds=cfg.dial_timeout_s), count, cfg))
            if borrower_day == today_str and count >= cfg.max_attempts_per_day:
                next_at = datetime.combine(now.astimezone(IST).date() + timedelta(days=1), cfg.window_start, IST)
            self.db.execute("""UPDATE borrowers SET status=?,attempts=?,attempt_day=?,version=version+1,
                last_outcome=?,next_attempt_at=? WHERE id=?""",
                ('done' if terminal else 'pending', count, borrower_day, terminal,
                 next_window(next_at,cfg).isoformat(), borrower_id))
            # Retain original rows and append the verified ledger used for accounting.
            for number, call in enumerate(sorted(calls, key=lambda c: datetime.fromisoformat(c['started_at'])), 1):
                c_dt = datetime.fromisoformat(call['started_at']).astimezone(IST)
                self.db.execute("""INSERT INTO call_attempts
                    (borrower_id,attempt_no,started_at,outcome,state,day,charged)
                    VALUES (?,?,?,?,'finished',?,1)""",
                    (borrower_id, number, c_dt.isoformat(),
                     call['outcome'], c_dt.date().isoformat()))
            self.db.execute("INSERT INTO recovery_evidence(reference,borrower_id,recorded_at,action,digest) VALUES (?,?,?,?,?)",
                            (reference, borrower_id, now.isoformat(), action_tag, digest))
            self.db.executemany("INSERT INTO recovery_violations VALUES (?,?,?)",
                                [(reference, code, count) for code, count in violations.items() if count])
            return True

    def recovery_violation_counts(self, lender_id):
        rows = self.db.execute("""SELECT v.code, SUM(v.affected_calls) AS total
            FROM recovery_violations v
            JOIN recovery_evidence e ON e.reference=v.reference
            JOIN borrowers b ON b.id=e.borrower_id
            WHERE b.lender_id=? GROUP BY v.code""", (lender_id,))
        return {row['code']: row['total'] for row in rows}

    def attempts_snapshot(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM call_attempts")]
