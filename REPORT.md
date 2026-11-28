# INC-2411 · Lender A collections pacer

**Restart decision.** The local replay supports the borrower-ownership, retry and calling-window changes. Keep the lender campaign paused until operators reconcile outstanding calls, verify shared production state and carrier admission across two tasks, exercise termination, and receive a test page through the configured SNS subscription. A promise to pay (PTP) is a borrower outcome. The simulator does not measure money collected.

## Incident diagnosis

Line references below identify the **original assessment**, available in the supplied archive. The desk reported starts at 19:20 and 19:41 and more than 30 interrupted conversations at scale-in. The replay supplies independent evidence for specific mechanisms; it cannot identify individual production calls.

| Symptom | Cause and evidence |
|---|---|
| Two calls within minutes; calls after PTP | Both schedulers could enqueue the same borrower (`pacer/scheduler.py:38`). The dispatcher read state, awaited capacity, then marked ownership in separate operations. Its early guard rejected only in-progress borrowers, letting stale items call already closed borrowers (`pacer/dispatcher.py:27–34`). The duplicate and post-PTP columns below come from vendor CDRs. |
| Throughput fell and the queue grew | The dispatcher already wrapped dial in a 600-second timeout (`dispatcher.py:40`). A hung call raised a timeout outside its two vendor-exception handlers. Cleanup at line 58 was skipped, consuming a slot and leaving an in-progress row. Both 429 and carrier-error handlers explicitly released their slots at lines 45 and 51. A restart could restore process-local slots. Original hourly counts and end-of-day row counts are in each baseline JSON. |
| 3/3 attempts and few rings; 429 storm | The dispatcher incremented before the vendor decision and immediately requeued rate-limited work (`dispatcher.py:33,44–49`). A 429 creates no CDR. The simulator reproduces this with one dispatcher. CPU-driven scale-out from two tasks to six could amplify starts on the shared trunk (`infra/main.tf:162`); the incident does not quantify its contribution. |
| Late calls | The hour-only inclusive predicate admitted 19:00–19:59 (`pacer/compliance.py:9`). The enqueue check left a second gap between queuing and actual submission. Disabling hangs lets the original keep dialing late; see the matched no-hang run below. |
| Private data in the lender export; rising log bill | Original dispatcher lines 37, 55 and 61 logged borrower details. The harness counts phone-shaped strings. The original log group had no retention period. New events use opaque identifiers and aggregate counts, and Terraform sets 30-day retention. Previously exported copies require separate containment. |
| Mid-call interruptions; green health | The original service had no stop/drain handler, its task timeout was 30 seconds, and the probe exited zero (`pacer/main.py`, `infra/main.tf:116,124`). A 60-second SQS visibility timeout could also expose a message again while a ten-minute call was active (line 25). Redelivery plus weak ownership can duplicate a call. |
| Public RDS and location concern | Original Terraform lines 15, 35 and 58–61 select us-east-1, open database ingress, permit public access and disable encryption and backups. The VAPT report established reachability. Check access logs, exported data, snapshots and credentials separately. |

The mock has no LLM in its dial path. Its replay shows that the timeout and retry defects suffice to explain collapse. The “nothing stuck” claim conflicts with the baseline in-progress rows. Raising a process-local limit also leaves a licensed trunk unchanged. Additional defects include missing daily rollover, duplicate scheduling beyond the queue watermark and comparing due times as strings with mixed UTC offsets.

## Fixes and decisions

- **Ownership.** An indexed, lender-scoped transaction reserves each eligible borrower/version and persists an attempt before submission. Competing SQLite connections serialize on the shared file. A queue deduplication window cannot protect an ambiguous external call across restarts. A separate distributed lock would introduce a second ownership record. Terminal outcomes survive stale deliveries.
- **Unknown delivery.** A rejected start is uncharged and delayed. A confirmed carrier failure consumes a dial. A timeout with uncertain delivery holds the borrower for CDR reconciliation. Immediately retrying risks a second call; charging every timeout would consume budget without evidence. An unresolved external channel remains occupied until confirmed ended.
- **Time.** Enqueue and final vendor admission use IST, an exclusive 19:00 end, and a five-second setup margin. Due timestamps normalize to a single IST representation at insertion and during migration; offset-aware input preserves its instant. Naive due times fail closed. The scheduler/dispatcher regression captures a noon retry supplied as 06:30 UTC and checks the exact due instant. For a real carrier, confirm setup latency or negotiate an enforceable latest-start deadline.
- **Capacity and privacy.** Store-backed trunk admission limits concurrency and spaces starts when workers share the ledger. A bounded queue limits stale work. Worker slots release during exceptions and cancellation. Log tests inject sensitive carrier text and verify it stays out of worker logs.

## Replay evidence

The revised tree passed 88 pytest cases. Terraform formatting and schema validation passed. The image built and ran without network access during a local smoke test: its probe became healthy, the service emitted its metric envelope, and SIGTERM produced a clean exit. AWS integration and pager delivery remain staging checks.

Each row uses 8,000 synthetic borrowers and the unchanged vendor and measurement harness. Stress uses three scheduler loops and 5% hangs. No-hang sets the hang rate to zero. “Overcharged borrowers” counts borrowers whose counter exceeded their CDR count. “Review” counts borrowers awaiting evidence. Scheduler replicas in this driver share a queue and dispatcher.

<!-- replay:start -->

| Scenario | Revision | Starts | PTP | 429 | Duplicates | After PTP | Outside hours | Over cap | Overcharged borrowers | Phone log lines | Review |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 7 | before | 1587 | 165 | 1091 | 98 | 169 | 0 | 148 | 175 | 4225 | 0 |
| 7 | after | 4779 | 530 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 98 |
| 42 | before | 1827 | 189 | 712 | 115 | 147 | 0 | 0 | 175 | 4326 | 0 |
| 42 | after | 5684 | 682 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 107 |
| 19-stress | before | 1026 | 103 | 710 | 34 | 91 | 0 | 0 | 180 | 2722 | 0 |
| 19-stress | after | 6097 | 665 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 299 |
| 7-nohang | before | 13160 | 1402 | 3183 | 4130 | 1341 | 1092 | 1321 | 1667 | 29463 | 0 |
| 7-nohang | after | 4960 | 585 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

<!-- replay:end -->

The line-ending-normalized source SHA-256 manifest, base Git revision when available, interpreter, platform, command and output hashes are in `out/{before,after,capacity}-manifest.json`. Source hashes identify uncommitted revisions too. Run `python tools/replay_evidence.py check` to verify the table; use `before --original PATH`, `after`, `capacity`, then `render` to reproduce it. Absolute totals vary with host scheduling. Older audit JSON files describe earlier revisions.

## Cloud changes and operational proof

**Infrastructure.** The reference Terraform uses Mumbai, private subnets, database ingress from the ECS security group, encrypted Multi-AZ RDS, seven-day backups, separate execution/task IAM roles, Secrets Manager injection and rolling application logs. The image runs as a non-root user. The SQS visibility interval is 720 seconds; the production consumer still needs idempotent claiming, visibility renewal when necessary and acknowledgement after durable state. Protect Terraform state and rotate previously exposed credentials.

**Planned and forced termination.** In ECS mode a worker confirms task protection with the ECS agent before claiming. Concurrent workers share one protection interval. Intake into that cohort closes after two minutes; the last active worker releases protection. A 15-minute TTL covers intake, a 60-second reservation and a ten-minute call. On SIGTERM the service stops taking work. ECS mode allows 105 seconds for workers before cancellation and cleanup against the configured 120-second stop timeout. Planned protection cannot cover every forced stop. In the regression, a child exits immediately after synthetic vendor acceptance. A replacement opening the same file holds the expired submission, consumes final carrier evidence and suppresses redelivery. Cooperative drain is tested with an active call and a nonempty backlog.

**Production boundary.** Terraform describes a two-task target. The packaged entrypoint uses task-local SQLite, an in-process queue and the mock vendor. Its local ledger survives replacement only when the replacement has access to that same file. Task-local files on two Fargate tasks cannot enforce one shared 40-channel budget. Production needs the common Postgres ledger, SQS consumer and carrier adapter before either task carries lender traffic. Validate those adapters, the ECS protection interval and the full pager route in staging.

**Alarms.** The service emits one-minute CloudWatch Embedded Metric Format records via the awslogs console stream. The ECS probe reads an atomic heartbeat refreshed after successful DB monitoring, scheduler progress and worker checks. The following alarms use the supplied on-call SNS topic. A subscribed endpoint and successful notification drill are deployment prerequisites.

| Metric | Page condition | Meaning |
|---|---|---|
| DemandWithoutStarts | Five consecutive one-minute samples with due eligible demand and zero vendor starts on a task | Workers or scheduler have stopped making progress. Closed, paused and empty campaigns emit zero. |
| Vendor429 | Five or more rejections in one minute | Start-rate enforcement is failing. |
| OutsideWindow | At least one vendor CDR start outside hours in one minute | Investigate and pause the campaign. |
| Heartbeat | Three one-minute periods below one, or missing service telemetry | Service supervision or telemetry failed. The container probe also detects stale per-task heartbeats. |

**Scaling and cost.** Keep CPU-driven horizontal scaling off for a fixed trunk. Little’s law with mean non-hung occupancy of 113.475 seconds and 2% hangs held for 600 seconds gives roughly 123.2 seconds average. Forty channels imply about 1,169 starts/hour before overhead; the 30-starts/minute vendor limit is 1,800/hour. Doubling channel capacity alone will encounter the start quota. The concurrency sweep below changes workers along with the hypothetical channel license and measures an entire campaign, including retries and scheduler overhead.

<!-- capacity:start -->

| Channels / workers | Starts | Vendor 429s |
|---:|---:|---:|
| 20 | 2986 | 0 |
| 40 | 4663 | 0 |
| 80 | 12602 | 0 |

<!-- capacity:end -->

Retain the original planning estimates of approximately $103/month for one lender and $1,104/month for 50, excluding telephony and taxes. The one-lender model assumes two 0.25-vCPU tasks running 730 hours, small Multi-AZ Postgres with 20 GB, 0.5 million queue requests, 5 GB of logs and one NAT gateway. The target assumes ten 1-vCPU tasks, 2–8 Aurora ACUs, 250 GB, shared Redis, 30 million queue requests, 100 GB of logs and two NAT gateways. Re-price Mumbai compute, storage, I/O, transfer, standby and carrier licenses against measured traffic before budgeting.

## Way forward

In the next two weeks, establish one authoritative production attempt ledger. Reconcile unresolved submissions and the lender’s PTP list before resumption. Run two tasks on the same durable store, exercise concurrent delivery and forced loss, and perform a pager drill. Resume a small cohort with an operator able to pause immediately.

At 500,000 starts in an eleven-hour window the fleet needs about 758 starts/minute on average. At 123.2 seconds occupancy that implies roughly 1,556 channels before peaks or failover. Next quarter, partition work by lender, use weighted fair scheduling, enforce per-vendor and per-lender budgets, and fence failovers against duplicate submissions. Use tenant-aware keys and Postgres row-level security, Multi-AZ service and database placement, and tested recovery to a second India region. Set RPO/RTO with the lender and rehearse reconciling in-flight calls before activating the standby.

Ask the lender whether the cap covers a person, phone or loan; current code keys it by borrower ID. Confirm whether calls may finish after 19:00, which carrier evidence resolves uncertainty, and how long a borrower may remain under review. Confirm the paging owner and the evidence required to reopen the campaign.
