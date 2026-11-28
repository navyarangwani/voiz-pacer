# VOIZ Pacer — Implementation Audit and Validation Report

Historical audit of an earlier revision. The current validation record, replay manifests and shutdown guarantees are in ../REPORT.md.

Update on 28 November 2026. Historical recovery now accepts over-cap and
out-of-window vendor evidence and records its policy violations. The earlier
rejection behavior documented in T-018, BUG-002 and BUG-005 was incorrect and
has been superseded. Replacement regression tests await execution. The 34-test
result and replay results below describe the earlier revision.

## 1. Executive Summary

Status: **Passing local unit, container, Terraform, and simulator validation; outstanding staging requirements remain.**

The implementation now passes 34 local pytest tests and three controlled campaign replay seeds. The strongest seeded local replay placed 4,873 calls and the weakest local replay placed 4,757 calls. Across the replays:

- zero duplicate calls within ten minutes;
- zero calls after PTP;
- zero calls after 19:00 IST;
- zero borrowers over the configured three-attempt daily cap;
- zero attempt counters burned without a dial;
- zero phone-number log lines in replay logs.

Confirmed code fixes:

- Unknown/vendor-timeout attempts can no longer be overwritten by an ordinary busy outcome.
- Legacy recovery imports complete historical evidence and records over-cap and
  out-of-window violations. Verification of this correction is pending.
- Terraform no longer stores the database/vendor credentials in plain ECS environment values or use a public RDS endpoint.
- RDS is encrypted, retained for backups, and ECS now uses private subnets.
- The container image is pinned and runs as a non-root user.

This is not a production-readiness declaration. Real Postgres, SQS, ECS termination, carrier reconciliation, and vendor CDR evidence remain blocked by unavailable staging services.

## 2. Test Environment

- Repository: `voiz-pacer-git`
- Python: virtual environment `.venv`
- Test tool: pytest
- Database: SQLite stand-in with independent file-backed connections
- Queue/vendor: in-process asyncio queue and supplied mock telephony
- Clock: controlled IST/UTC-aware test clock
- External services: none used
- Terraform CLI: installed and validation passed
- Docker CLI/daemon: available; build and smoke test passed

## 3. Test Results

| Test ID | Requirement | Scenario | Expected | Actual | Status | Evidence |
|---|---|---|---|---|---|---|
| T-001 | Baseline regressions | Existing 31-test suite | Pass | 31 passed | PASS | Initial pytest run |
| T-002 | Python validity | Compile pacer, sim, tests | No syntax/import compile errors | Compiled successfully | PASS | `compileall` |
| T-003 | Duplicate prevention | Two workers claim same borrower | One vendor call | One call | PASS | `test_duplicate_workers_and_post_ptp_delivery` |
| T-004 | DB failure before submit | Abort attempt insert | No vendor call, no charge | No call/counter/slot damage | PASS | `test_insert_failure_rolls_back_every_write` |
| T-005 | Vendor 429 | HTTP 429-like rejection | Uncharged, delayed | Uncharged and delayed | PASS | `test_vendor_accounting_and_delayed_retry` |
| T-006 | Terminal stale outcome | PTP then late busy | PTP remains terminal | PTP preserved | PASS | `test_late_failure_and_duplicate_completion_cannot_reopen_ptp` |
| T-007 | Daily policy | Three busy attempts, next day reset | Three charges, next day eligible | Implemented and verified | PASS | `test_three_attempts_then_next_day_preserves_retry` |
| T-008 | IST cutoff | Queue 7 PM UTC/IST cases | No out-of-window submission | No submission | PASS | `test_exact_ist_window` and waiting-capacity test |
| T-009 | Channel wait cutoff | Wait until 19:00 while slot blocked | No vendor call | No call | PASS | `test_waiting_for_capacity_crosses_close` |
| T-010 | Cancel/crash | Hang and task cancellation | Unknown attempt held for review | Review/held channel | PASS | `test_cancellation_holds_unknown_borrower_and_external_channel` |
| T-011 | Privacy | Seeded PII and vendor error | No PII in application logs | No seeded values found | PASS | `test_private_logs_exist_and_cover_failure` |
| T-012 | Independent dispatchers | Same file-backed store | One claim/submission | One vendor call | PASS | `test_two_connections_claim_once` |
| T-013 | Restart/shared capacity | Reopen store with active channel | Capacity remains held | Held/released correctly | PASS | `test_shared_capacity_and_rate_survive_reopening_store` |
| T-014 | Expired submission | Reservation and submitted call leases | Reserved released; submitted held | Verified | PASS | `test_expired_claim_releases_but_submitted_call_stays_held` |
| T-015 | Legacy PTP recovery | Complete CDR PTP evidence | PTP suppression and correction | Suppressed | PASS | `test_legacy_ptp_and_counter_recovery` |
| T-016 | PTP migration | PTP call plus later local busy | PTP survives restart | PTP preserved | PASS | `test_legacy_ptp_hidden_by_later_busy_is_preserved` |
| T-017 | Unknown outcome guard | Unknown timeout then ordinary busy | Unknown remains held | Review/unknown preserved | PASS | New `test_unknown_attempt_cannot_be_overwritten_by_ordinary_completion` |
| T-018 | Historical daily cap | Four-call CDR evidence | Import all four, flag excess, block further calls that day | Awaiting execution | PENDING | `test_legacy_recovery_imports_over_cap_and_prevents_further_calls` |
| T-019 | Final suite | Full pytest after fixes | No regressions | 34 passed | PASS | `pytest -q` |
| T-020 | Seed 1 replay | Synthetic 8,000 borrowers | No customer harm/unsafe calls | 4,799 dials, no violations | PASS | `out/audit-seed1.json` |
| T-021 | Seed 42 replay | Synthetic 8,000 borrowers | No customer harm/unsafe calls | 4,757 dials, no violations | PASS | `out/audit-seed42.json` |
| T-022 | Seed 7 replay | Synthetic 8,000 borrowers | No customer harm/unsafe calls | 4,873 dials, no violations | PASS | `out/audit-seed7.json` |
| T-023 | Terraform validation | Parse/validate AWS configuration | Valid private, encrypted, least-privilege config | PASS | PASS | `terraform init` and `terraform validate` succeeded |
| T-024 | Docker build | Build pinned non-root image | Successful container build | PASS | PASS | Image built; UID 10001; Python 3.14.10; import smoke passed |
| T-025 | Real Postgres concurrency | Independent database transactions | Atomic claim/no lost updates | NOT EXECUTED | BLOCKED | Local SQLite cannot prove Postgres/SQS/ECS behavior |

## 4. Critical Concern Verification

### 4.1 No calls after 7 PM IST

The implementation converts aware timestamps to IST and rejects submissions outside 08:00–19:00. It has a five-second closing margin and rechecks `can_submit` inside the dial coroutine immediately before vendor submission. Replays recorded no out-of-window dials and latest starts before 19:00.

Limitation: A local check cannot prove a call actually starts inside the vendor window. This implementation requires the vendor's latest-start deadline or a confirmed setup-delay bound to guarantee vendor-recorded CDR starts. No real vendor CDR evidence was available, so this remains a staging requirement.

### 4.2 Duplicate and repeated calls

The store transactionally claims attempts and verifies borrower version/status, and duplicate delivery tests pass. PTP and terminal outcomes survive stale completions. Unknown submissions remain review-held and ordinary busy outcomes can no longer overwrite them.

### 4.3 Sensitive data leakage

Application and admin paths were designed to log event codes, IDs and aggregate counts rather than names, phones or amounts. A synthetic PII log test passed. Replay logs contained zero phone-number lines.

Previously stored application logs and exported audit outputs are not automatically remediated. Existing [logs/pacer.log](../logs/pacer.log) must be separately quarantined, access-restricted, retained only under incident policy, and inspected for PII before sharing. The current replay artifact area also must not be treated as proof of historical log hygiene.

## 5. Founders' Acceptance Criteria

### Priority 1: Campaign recovery

Legacy recovery requires a paused campaign and complete evidence for one day. Confirmed PTP remains suppressed and evidence references are idempotent. Three legacy variants are covered locally: PTP, inflated local attempts, and ambiguous submissions. Recovery of ambiguous submissions stays on hold.

Every held borrower is represented by unresolved attempt IDs and channel-held counts in admin status output. Counts/reasons are not exported with borrower PII.

### Priority 2: Uncertain carrier responses and channel exhaustion

Unknown submissions stay channel-held until evidence reconciliation. Reopened stores preserve trunk capacity/rate state. Timeout tests hold rather than releasing channels. Confirmed reconciliation releases the channel. Sustained timeout behavior and carrier CDR reconciliation require staging.

### Priority 3: Pacing permission versus actual start

The store persists pacing permission and expiry. Delayed workers cannot submit after expiry. 429 rejection is uncharged and applies vendor retry delay. Controlled tests verify duplicate and stale work behavior. Real vendor timestamps and rolling-window behavior remain staging.

### Priority 4: Daily attempt policy

The configured policy is three attempts per borrower per lender per IST day in [pacer/config.py](../pacer/config.py). Carrier-placed retryable and terminal outcomes are charged consistently. Refusal/PTP are terminal. Legacy evidence above the cap is imported with an excess-call count, and further same-day calling is blocked. The README and code implement a three-attempt limit for new calls. Verification of the historical-evidence correction is pending.

### Priority 5: Measurable campaign progress

The simulator reports borrowers, dials, reached, PTP, never-dialed, stuck states, and worst compliance counters. The weakest replay seed placed 4,757 calls and left 3,685 borrowers never dialed; this is more conservative than reporting the strongest 4,873-call replay. Carrier-confirmed channel capacity and real vendor start rate remain unavailable locally.

## 6. Bugs Discovered and Fixed

### BUG-001: Unknown timeout overwritten by ordinary completion

- Root cause: `_finish` allowed an attempt already in `unknown` state to transition to a non-evidenced outcome.
- Fix: ordinary completion now cannot replace `unknown`; only reconciliation uses definitive evidence.
- Regression: `test_unknown_attempt_cannot_be_overwritten_by_ordinary_completion`
- Verification: 33-test suite passed.

### BUG-002: Historical evidence above the daily cap was rejected

- Root cause: recovery applied the new-call limit to historical evidence and blocked accounting for calls that had already happened.
- Correction: import the full ledger, record excess calls, and prevent another same-day call.
- Regression: `test_legacy_recovery_imports_over_cap_and_prevents_further_calls`
- Verification: pending. The earlier rejection test was replaced.

### BUG-003: Public RDS and embedded credentials

- Root cause: RDS was public, storage unencrypted, password/API key were literal values, and ECS used public networking.
- Fix: private RDS/ECS networking, Secrets Manager-backed runtime values, encrypted storage, backups, private subnets and log retention.
- Verification: static inspection; Terraform CLI unavailable.

### BUG-004: Unpredictable container runtime

- Root cause: `python:latest` could change behavior and image ran as root.
- Fix: pinned Python 3.14 slim image and non-root runtime user.
- Verification: image built successfully and passed a non-root UID/import smoke test.

### BUG-005: Historical call starts were judged by new-submission rules

- Root cause: recovery rejected historical after-hours records and also applied the five-second submission margin to recorded starts.
- Correction: import valid evidence, count actual starts outside 08:00–19:00 IST, and accept 18:59:58 as an in-window historical start.
- Regression: `test_legacy_recovery_imports_historical_start_times` uses a clock after all supplied CDR timestamps, preventing future-time rejection from masking the window behavior.
- Verification: pending. The earlier rejection test was replaced.

## 7. Outstanding Risks

1. Real Postgres concurrency, row locking and transaction semantics: staging required.
2. Real SQS duplicate redelivery and visibility timeout behavior: staging required.
3. ECS SIGTERM/SIGKILL scale-in and drain behavior: staging required.
4. Vendor acceptance/start timestamps and rolling-window semantics: staging required.
5. Carrier channel reconciliation API/evidence: staging required.
6. Production CloudWatch retention, access controls and historical log/PII incident handling.
7. Container and Terraform local validation are complete; AWS deployment credentials and staging services remain required.
8. Database and secrets state migration for a previously deployed infrastructure instance.

## 8. Final Assessment

**Passing local tests with outstanding staging requirements.**

The campaign may proceed to controlled staging only after real Postgres/SQS/ECS/carrier CDR verification is complete. It is not production-ready based on local tests alone.
