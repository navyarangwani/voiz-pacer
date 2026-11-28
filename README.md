# VOIZ Campaign Pacer — debugging assessment

The pacer decides **who gets called, when, and how fast** in an outbound
collections campaign run by an AI voice agent. It sits between the borrower book
(database) and the telephony vendor (SIP trunk).

```
 borrowers DB ──► Scheduler (x2 replicas) ──► in-memory queue ──► Dispatcher workers (x40) ──► Telephony vendor
                     every 60s, batch 200                         1 slot = 1 SIP channel          max 30 starts / 60s
```

In production the in-memory queue is **SQS**, the SQLite store is **RDS Postgres**, and
each pacer runs as an **ECS Fargate task** (see `infra/`). Some incident symptoms come
from the code, some from the infrastructure, and some from both together.

Read `INCIDENT.md` first.

This folder is the active project. The sibling `archive/` directory holds the
original assessment, a snapshot of the latest source before consolidation, and
generated caches moved out of the working tree. SHA-256 manifests accompany
the source archives. Application code, tests, infrastructure configuration, and
saved replay outputs were preserved during consolidation.

Use `pacer/` for service code, `sim/` for the simulator, `tests/` for regression
coverage, `infra/` for Terraform, `reports/` for written validation records,
`out/` for replay evidence, and `logs/` for runtime logs. `.venv/` and
`infra/.terraform/` contain local tooling dependencies. The virtual environment
activation scripts and command launchers point to this `voiz-pacer` directory.

## Layout

| Path | What it is | Can you change it? |
|---|---|---|
| `pacer/` | The service | Yes |
| `pacer/telephony.py` | Mock vendor. Behaves like the real vendor's API docs | **No** |
| `sim/run_campaign.py` | Replays one calling day (07:55 to 20:00 IST) in about 40 seconds | Yes, but only to add flags or instrumentation |
| `sim/report.py` | The measurement harness. Reads vendor CDRs and the DB | **No** |
| `tests/` | Existing unit tests (they all pass) | Yes. Add your own |
| `pacer/main.py` | Container entrypoint | Yes |
| `infra/main.tf` | Production AWS infrastructure (ECS Fargate, SQS, RDS, IAM, CloudWatch) as deployed on 24-Nov | Yes |
| `Dockerfile`, `.env` | Container build and local settings as committed | Yes |

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt     # pytest only; the service uses the standard library
python -m pytest -q
python -m sim.run_campaign                     # default production-like day
python -m sim.run_campaign --help              # scenario knobs (replicas, hang-rate, seed, concurrency)
python -m sim.run_campaign --json out/before.json
```

Logs go to `logs/pacer.log`. Python 3.11 or newer.

The service entrypoint now persists its local SQLite state at
`.state/pacer.sqlite`. Set `PACER_DB_PATH` to an existing borrower database or
another persistent local path. The simulator continues to create an isolated
in-memory store for each replay. `LENDER_ID`, `TRUNK_ID`, `WORKERS`, and
`MAX_CONCURRENCY` configure the service. Workers sharing a trunk must share the
same store and agree on its capacity. Setting AWS environment variables alone
does not provide a Postgres, SQS, or real-carrier adapter in this distribution.

Borrowers receive at most three charged attempts per IST date. PTP and refusal
are terminal. Busy, no answer, failed calls, and callbacks retain the existing
retry policy. Exhausting a daily allowance defers retryable work to the next
calling day. Vendor rate-limit rejections are uncharged and delayed. An unknown
submission holds the borrower for review until carrier evidence resolves it.
`attempts` reports confirmed charged calls. Unresolved reservations remain in
the attempt ledger and prevent another call even across midnight.

Calling checks use the full IST time and a five-second closing margin before
19:00. A fresh check runs inside the dial coroutine, and a grant expires after
one simulated second. The margin covers the supplied mock's normal setup delay.
Real carriers need a confirmed setup bound or vendor-enforced latest-start
deadline to guarantee their recorded start time stays inside the window.

Local operations support a preview by default. Add `--apply` to persist a
decision. Outputs contain counts and opaque attempt IDs.

```bash
python -m pacer.admin status --store .state/pacer.sqlite
python -m pacer.admin pause --store .state/pacer.sqlite --apply
python -m pacer.admin recover --store .state/pacer.sqlite
python -m pacer.admin reconcile --store .state/pacer.sqlite --evidence evidence.json
python -m pacer.admin reconcile --store .state/pacer.sqlite --evidence evidence.json --apply
python -m pacer.admin resume --store .state/pacer.sqlite --apply
```

An attempt reconciliation file contains `kind` set to `attempt`, `lender_id`,
`attempt_id`, an opaque `reference`, and a final `outcome`. Accepted outcomes
are `ptp`, `refused`, `callback`, `busy`, `no_answer`, `failed`, or `not_placed`.
Use a carrier-confirmed final result. A timeout by itself cannot establish that
an external channel is free. Reusing the same evidence reference is idempotent.

Legacy recovery requires a paused campaign and a complete vendor ledger for
the affected calling day. Its JSON contains `kind` set to `legacy`, `lender_id`,
`borrower_id`, `reference`, `day` as `YYYY-MM-DD`, `complete` set to true, and
`calls`. Each call contains a unique `vendor_call_id`, timezone-aware
`started_at`, and a final `outcome`. A complete empty call list establishes zero
placed calls for that day. Evidence spanning other days is rejected. The
operator must obtain and verify the carrier export before asserting completeness.
Original rows are retained, confirmed PTP history stays suppressed, and verified
vendor entries are appended for corrected accounting. Borrowers whose evidence
is still missing remain in `review`.

Historical exports can contain more than three calls or starts outside the
calling window. Recovery imports these facts and records violation counts
atomically with the corrected ledger. Admin preview, reconciliation, and status
output expose `legacy_policy_violations` for the selected lender.
`daily_attempt_cap_exceeded` counts calls above the daily allowance, and
`outside_calling_window` counts starts before 08:00 or at/after 19:00 IST.
A historical 18:59:58 start is within the window. The five-second submission
margin applies when starting new calls. Reapplying the same evidence reference
keeps the recorded violation totals stable. An over-cap borrower receives no
further calls that day, and confirmed PTP remains terminal.

Recovery validates completeness, lender and day, timezone-aware past timestamps,
unique vendor call IDs within the submitted evidence and definitive outcomes.
Application logs contain aggregate counts and opaque attempt identifiers.

## Time, health and termination

Borrower due times are normalized to IST on ingestion and when opening a legacy
store. An offset is required. Existing ambiguous timestamps must be resolved
from the source system before migration can proceed.

Run `python -m pacer.health` inside the running service container to check its
heartbeat. The default path is `.state/heartbeat`; `PACER_HEARTBEAT_PATH`
overrides it. The supervisor samples eligible demand and confirmed mock-vendor
starts every minute and emits CloudWatch Embedded Metric Format JSON on stdout
or stderr via awslogs. In Terraform, supply `oncall_topic_arn` for an SNS topic
with a confirmed on-call subscription. Alarm definitions are in `infra/alarms.tf`.

SIGTERM stops intake. Local runs drain up to the call deadline plus five
seconds. ECS mode obtains task protection from the agent before a claim and
bounds cohort intake to two minutes. Forced SIGTERM allows 105 seconds for
workers before cleanup against the 120-second task deadline. External
uncertainty persists in the attempt ledger; recovery needs access to that
same durable ledger. Task-local SQLite files are independent across ECS tasks.

The current results and exact replay commands are in `REPORT.md` and the
three manifests under `out/`. Verify the saved data with
`python tools/replay_evidence.py check`. Current regressions include an abrupt
child-process exit after carrier acceptance and a replacement dispatcher
using a second connection to the shared file. The older audit document is
historical.

## Infrastructure

You do **not** need an AWS account, and you should not deploy anything. Review and fix
the Terraform and Dockerfile as code. You may use any static tools (for example
`terraform fmt` and `terraform validate`, `checkov`, `tfsec`, `hadolint`, `docker build`)
or LocalStack if you have them. Treat their findings as input to your judgement, not as
the answer.
