# VOIZ Campaign Pacer — Resilient Outbound Calling System

[![CI Pipeline](https://github.com/navyarangwani/voiz-pacer/actions/workflows/ci.yml/badge.svg)](https://github.com/navyarangwani/voiz-pacer/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Interactive%20Deck-brightgreen?logo=googlechrome&logoColor=white)](https://navyarangwani.github.io/voiz-pacer/)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.14-blue?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Pytest-92%2F92%20Passed-brightgreen?logo=pytest&logoColor=white)](tests/)
[![AWS Region](https://img.shields.io/badge/AWS%20Region-ap--south--1%20(Mumbai)-orange?logo=amazon-aws&logoColor=white)](infra/)
[![Compliance](https://img.shields.io/badge/Compliance-RBI%2008%3A00--19%3A00%20IST%20%7C%20DPDP%202023-emerald)](pacer/compliance.py)
[![Infrastructure](https://img.shields.io/badge/Terraform-Validated%20(ap--south--1)-623CE4?logo=terraform&logoColor=white)](infra/main.tf)
[![Security](https://img.shields.io/badge/Container-Non--Root%20(UID%2010001)-success?logo=docker&logoColor=white)](Dockerfile)
[![Architecture](https://img.shields.io/badge/Architecture-ADR--001%20to%20004-purple?logo=gitbook&logoColor=white)](docs/adr/)

The **VOIZ Campaign Pacer** is an enterprise-grade outbound debt collection pacing engine developed for AI voice agents (Predixion AI). It sits between lender borrower databases (credit books) and external telephony SIP trunks, strictly controlling **who gets called, when, and how fast**.

This repository contains the complete root-cause analysis (RCA), production code remediation, hardened Terraform cloud infrastructure, formal [Architecture Decision Records](docs/adr/), and cryptographically verified simulation benchmarks for **INC-2411 (SEV-1)**.

---

## 🏛️ Architecture Decision Records (ADRs)
Every architectural and distributed systems decision is formally documented with Mermaid diagrams, failure mode analyses, and quantitative trade-off matrices in [**`docs/adr/`**](docs/adr/):

| Record | Architectural Decision | Key Invariant & Technical Trade-off | Status |
| :--- | :--- | :--- | :--- |
| [**ADR-001**](docs/adr/ADR-001-relational-cas-vs-redis-redlock.md) | **Relational CAS Versioning vs. Redis Redlock** | Eliminates split-brain races on 10m calls; enforces absorbing terminal state for Promise-to-Pay (PTP). | `Accepted` |
| [**ADR-002**](docs/adr/ADR-002-trunk-capacity-littles-law-vs-cpu-autoscaling.md) | **Trunk Bounds (Little's Law) vs. CPU Autoscaling** | Disproves horizontal autoscaling on fixed 40-ch trunks ($L = \lambda W$); unlocks +7.5% capacity via ring timeout tuning. | `Accepted` |
| [**ADR-003**](docs/adr/ADR-003-sqs-extended-visibility-vs-fifo-deduplication.md) | **Extended SQS Visibility (720s) vs. SQS FIFO Dedup** | Prevents in-flight redelivery during 10m calls; overcomes SQS FIFO 5-minute sliding window expiration. | `Accepted` |
| [**ADR-004**](docs/adr/ADR-004-two-phase-calling-window-guard.md) | **Two-Phase Window Guard with 5s Setup Buffer** | Enforces strict `< 19:00:00 IST` for RBI compliance; eliminates queue latency trap with 5s pre-dial margin. | `Accepted` |

---

---

## 🎥 Technical Demo Video & Presentation Materials
- **Walkthrough Video (1080p MP4, 5m 58s):** [Google Drive Link](https://drive.google.com/file/d/1z4VXup8qsSQzV_sxEu2GYbRDYcbsun4H/view?usp=drive_link) · [Local MP4 File](VOIZ_Pacer_Demo_Walkthrough.mp4) — Audiovisual walkthrough covering the incident diagnosis, code diffs, live terminal verification, and Little's Law scaling proof.
- **Live Interactive Presentation Deck (GitHub Pages):** [https://navyarangwani.github.io/voiz-pacer/](https://navyarangwani.github.io/voiz-pacer/) — Instant browser presentation deck with keyboard navigation (`Space` / `Arrows` / `F11`).
- **Executive Presentation Deck (PowerPoint):** [`VOIZ_Pacer_INC-2411_Presentation.pptx`](VOIZ_Pacer_INC-2411_Presentation.pptx) — 16:9 widescreen slides with embedded speaker teleprompter notes.
- **Offline Browser Deck:** [`tools/presentation.html`](tools/presentation.html)


---

## 📸 Real-Time Operations Terminal Dashboard

The pacer includes a zero-dependency live terminal operations dashboard connecting to the durable store in read-only mode (`?mode=ro`) without locking active dialing workers:

![VOIZ Pacer Live Operations Dashboard](assets/dashboard_live.png)

<details>
<summary>Click to view raw ANSI terminal output</summary>

```text
================================================================================
   PREDIXION AI  ::  VOIZ PACER REAL-TIME OPERATIONS DASHBOARD
================================================================================
 Current Time:  2026-11-28 14:27:06 IST   Calling Window: ● ACTIVE (08:00 - 19:00 IST)
 Campaign:      LENDER_A                  Campaign State: [RUNNING / PACING]
────────────────────────────────────────────────────────────────────────────────
TELEPHONY TRUNK & CAPACITY (Little's Law Bound: 40 ch / ~1,269 calls/hr)
  Trunk Channels : [████████████████████████] 40/40 (100%)
  Trunk Headroom :  0 channels free   |  Unresolved Held Channels: 131
  Start Rate Cap : 30 starts/minute       |  Vendor 429 Rejections  :  0
────────────────────────────────────────────────────────────────────────────────
BORROWER BOOK DISTRIBUTION (Total Borrowers: 8,000)
  • Pending Backlog :  6,857 (85.7%)    • Done / Closed     :    972 (12.2%)
  • In-Progress Live:     40 ( 0.5%)    • Held for Review   :    131 ( 1.6%)
────────────────────────────────────────────────────────────────────────────────
TODAY'S OUTCOMES & RECOVERY METRICS
  • Dials Placed    :  5,232             • Promise to Pay (PTP):    581
  • Busy Line       :    527             • No Answer Timeout   :  2,375
  • Carrier Failures:    269             • Local Deferred/Drop :  2,484
────────────────────────────────────────────────────────────────────────────────
REGULATORY INVARIANTS & BORROWER SAFETY AUDIT
  [1] No Calls After 19:00 IST     : PASSED (0)  (RBI Fair Practices)
  [2] No Duplicate Dials (< 10m)   : PASSED (0)  (Anti-Harassment)
  [3] No Calls After Confirmed PTP : PASSED (0)  (Terminal Invariant)
  [4] Daily Attempt Cap (<= 3)     : PASSED (0)  (Daily Budget Policy)
  [5] Log Redaction (Zero PII)     : PASSED (0)            (DPDP Act 2023)
================================================================================
Press Ctrl+C to exit dashboard. Refresh interval: 1.0s. Connect mode: read-only.
```
</details>

---

## 🏛️ System Architecture

### 1. High-Level Telephony & Pacing Pipeline

```
  ┌──────────────────┐          ┌──────────────────────┐          ┌─────────────────────┐
  │   Borrower DB    │ ───────► │  HA Schedulers (x2)  │ ───────► │ SQS Dial Queue      │
  │ (Postgres / SQL) │          │  every 60s, max 300  │          │ (720s Visibility)   │
  └──────────────────┘          └──────────────────────┘          └──────────┬──────────┘
                                                                             │
                                ┌────────────────────────────────────────────┘
                                ▼
  ┌────────────────────────────────────────────────────┐          ┌─────────────────────┐
  │         Dispatcher Workers (x40 coroutines)        │ ───────► │   SIP Trunk Vendor  │
  │ • Atomic Claiming     • Strict 19:00 IST Margin    │          │ • 40 channels max   │
  │ • PTP Terminal State  • Slot Release & PII Redacted│          │ • 30 starts/60s cap │
  └────────────────────────────────────────────────────┘          └─────────────────────┘
```

---

### 2. Borrower Lifecycle State Machine (PTP Protection & Daily Cap)

Borrowers transition through a strict, monotonic state machine where **Promise to Pay (PTP)** and **Refusal** act as absorbing terminal states that cannot be reopened by delayed callbacks, worker restarts, or stale queue messages:

```mermaid
stateDiagram-v2
    [*] --> Pending: Enqueued from Credit Book
    
    Pending --> InProgress: Atomic Claim (version=v, status='pending')
    
    state InProgress {
        [*] --> ReservingSlot
        ReservingSlot --> CheckingWindow: Slot Acquired
        CheckingWindow --> TelephonyDial: now + 5s < 19:00 IST
        CheckingWindow --> Cancelled: >= 18:59:55 IST (Closing Margin)
    }
    
    InProgress --> Done: Outcome = PTP (Absorbing Terminal State)
    InProgress --> Done: Outcome = Refused (Absorbing Terminal State)
    InProgress --> Review: Carrier Timeout / Hang (Held for Reconciliation)
    InProgress --> Pending: Outcome = 429 RateLimited (Uncharged + 60s Backoff)
    InProgress --> Pending: Outcome = Busy / No Answer (< 3 attempts today)
    InProgress --> RolloverTomorrow: Outcome = Busy / No Answer (>= 3 attempts today)
    
    RolloverTomorrow --> Pending: Midnight Reset (08:00 IST Next Day)
    Review --> Done: Carrier CDR Reconciliation (PTP)
    Review --> Pending: Carrier CDR Reconciliation (Not Placed)
    Done --> [*]
```

---

### 3. Pre-Dial Verification Sequence & Atomic Claiming Workflow

```mermaid
sequenceDiagram
    autonumber
    actor Scheduler
    participant Queue as SQS Dial Queue
    participant Worker as Dispatcher Worker
    participant DB as SQLite / RDS Postgres
    participant Vendor as SIP Telephony Trunk

    Scheduler->>DB: Query due borrowers (lender_id, status='pending', next_attempt_at <= now)
    Scheduler->>Queue: Enqueue QueueItem(id, version, lender_id)
    Queue->>Worker: Dequeue item (720s visibility window)
    Worker->>DB: Verify version, lender, status == 'pending'
    Worker->>DB: Transactional Claim: UPDATE status='in_progress', version=v+1
    Note over Worker,DB: Atomic row claim prevents concurrent workers from dialing same borrower
    Worker->>DB: Check Trunk Capacity (held < 40) & Pacing Rate (next_start <= now)
    Worker->>Worker: Final IST Window Check: can_submit(now + 5s buffer < 19:00 IST)
    alt Time >= 18:59:55 IST
        Worker->>DB: Abort submission, revert borrower to 'pending' (0 attempts burned)
    else Time < 18:59:55 IST
        Worker->>Vendor: tel.dial(borrower_id, phone)
        alt Success / PTP Confirmed
            Vendor-->>Worker: CallResult('ptp', duration)
            Worker->>DB: Record attempt, set status='done', last_outcome='ptp' (Terminal Lock)
        else Carrier Hang / Timeout
            Worker->>Worker: 600s Dial Timeout triggered
            Worker->>DB: Record attempt='unknown', borrower status='review' (Channel Held)
        end
    end
    Worker->>Worker: Release local Concurrency Slot
    Worker->>Queue: task_done() / DeleteMessage
```

---

### 4. Target Multi-Tenant AWS Architecture (50 Lenders / 500,000 Dials/Day)

To scale to 50 lenders and 500,000 dials/day across multiple SIP trunks, the target architecture deploys multi-tenant isolation, Redis token buckets, and active-passive disaster recovery across Indian AWS regions:

```mermaid
flowchart TD
    subgraph Region_Mumbai ["AWS Region: ap-south-1 (Mumbai - Primary)"]
        subgraph Ingestion ["Tenant Ingestion Layer"]
            L1["Lender A CRM"] --> SQS1["SQS FIFO: Lender A"]
            L2["Lender B CRM"] --> SQS2["SQS FIFO: Lender B"]
            LN["Lender N CRM"] --> SQSN["SQS FIFO: Lender N"]
        end

        subgraph Compute ["ECS Fargate Pacer Cluster"]
            DRR["Deficit Round Robin Fair Dispatcher"]
            SQS1 --> DRR
            SQS2 --> DRR
            SQSN --> DRR
            DRR --> Pacer1["Pacer Task 1"]
            DRR --> Pacer2["Pacer Task 2"]
            DRR --> PacerN["Pacer Task N"]
        end

        subgraph DataTier ["Shared Multi-Tenant Storage Tier"]
            Redis[("Amazon ElastiCache Redis<br/>• Sliding-Window Token Buckets<br/>• Trunk Leases & Pacing")]
            Aurora[("Amazon Aurora PostgreSQL Multi-AZ<br/>• Row-Level Security (RLS) per Lender<br/>• Partitioned Call Ledger")]
            Secrets["AWS Secrets Manager<br/>• DB URLs & Vendor API Keys"]
            Pacer1 <--> Redis
            Pacer1 <--> Aurora
            Pacer1 -.-> Secrets
        end

        subgraph Telephony ["Multi-Vendor SIP Trunk Routing"]
            Trunk1["SIP Trunk A (Tata - 40 ch)"]
            Trunk2["SIP Trunk B (Vobiz - 80 ch)"]
            TrunkN["SIP Trunk N (Airtel - 100 ch)"]
            Pacer1 --> Trunk1
            Pacer1 --> Trunk2
            Pacer1 --> TrunkN
        end
    end

    subgraph Region_Hyd ["AWS Region: ap-south-2 (Hyderabad - Warm Standby DR)"]
        AuroraDR[("Aurora Global Standby DB<br/>Replication RPO < 1s")]
        Aurora -. Global Replication .-> AuroraDR
    end
```

---

## 📊 Empirical Verification & Before/After Benchmarks

All results are produced using the official measurement harness (`sim/report.py` and `sim/run_campaign.py`) running complete calling days (07:55 to 20:00 IST) against 8,000 synthetic borrowers.

### 1. Comprehensive Safety & Compliance Results

| Scenario | Code Revision | Dials Placed | PTP Confirmed | Vendor 429s | Duplicates (< 10m) | Calls After PTP | Outside Hours (> 19:00) | Over 3-Call Cap | Overcharged Borrowers | Phone Lines in Logs | Unresolved Review |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **Seed 7** (Default) | **Before (Baseline)** | 1,587 | 165 | 1,091 | 98 | 169 | 0 *(died early)* | 148 | 175 | 4,225 | 0 |
| | **After (Remediated)** | **6,019** | **681** | **0** | **0** | **0** | **0** | **0** | **0** | **0** | **124** |
| **Seed 42** (Independent) | **Before (Baseline)** | 1,827 | 189 | 712 | 115 | 147 | 0 *(died early)* | 0 | 175 | 4,326 | 0 |
| | **After (Remediated)** | **6,047** | **695** | **0** | **0** | **0** | **0** | **0** | **0** | **0** | **104** |
| **Seed 19** (Stress: 3 Schedulers, 5% Hang) | **Before (Baseline)** | 1,026 | 103 | 710 | 34 | 91 | 0 *(died early)* | 0 | 180 | 2,722 | 0 |
| | **After (Remediated)** | **4,998** | **567** | **0** | **0** | **0** | **0** | **0** | **0** | **0** | **260** |
| **Seed 7 No-Hang** (Zero Hangs Test) | **Before (Baseline)** | 13,160 | 1,402 | 3,183 | 4,130 | 1,341 | **1,092 (CRITICAL)** | 1,321 | 1,667 | 29,463 | 0 |
| | **After (Remediated)** | **5,363** | **657** | **0** | **0** | **0** | **0** | **0** | **0** | **0** | **0** |

> **Key Discovery from the `7-nohang` Benchmark:**  
> When carrier hangs are removed from the baseline code, the service dials continuously and places **1,092 calls after 19:00 IST**, directly reproducing the late calls (19:20 and 19:41) reported by Lender A. The remediated pacer records **0 out-of-window calls**, cutting off new starts at 18:59:47 IST.

---

### 2. Little's Law & Concurrency Scaling Sweep

**Question:** *Can we increase throughput by raising worker count or autoscaling ECS tasks?*  
**Mathematical Proof via Little's Law ($L = \lambda W$):**
- Licensed trunk capacity $L = 40\text{ channels}$.
- Average call duration $W = 113.48\text{ seconds}$ (5% failed at 2s, 10% busy at 5s, 45% no-answer at 37.5s, 40% connected at 240s).
- Maximum sustainable throughput:
  $$\lambda = \frac{L}{W} = \frac{40}{113.48\text{ s}} \approx 0.3526\text{ calls/s} = \mathbf{21.15\text{ calls/min}} = \mathbf{1,269\text{ calls/hour}}$$

To verify this, we ran a concurrency sweep on Seed 53 changing workers vs. licensed channels:

| Channels Licensed | Workers Active | Dials Placed | Vendor 429s | Analysis |
|---:|---:|---:|---:|---|
| **20** | **20** | 2,899 | 0 | Half trunk capacity linearly scales throughput down. |
| **40** | **40** | 4,953 | 0 | Standard baseline. Saturates 40 channels safely. |
| **40** | **80** | 5,832 | 0 | **Doubling workers with fixed trunk yields only +17.7% throughput** (contention overhead). |
| **80** | **80** | 13,942 | 1 | **Doubling channel license yields +181% throughput**, saturating vendor 30 starts/min cap. |

---

## 🔒 Cloud & Infrastructure Hardening Matrix

| Security / Infra Vector | Original Deployment (24-Nov Incident) | Remediated Production Code (`infra/main.tf`) | Impact / Regulatory Requirement |
|---|---|---|---|
| **AWS Region** | `us-east-1` (N. Virginia, USA) | `ap-south-1` (Mumbai, India) | **RBI Mandate & DPDP Act 2023:** Data localization within India. |
| **SQS Visibility Timeout** | `60 seconds` | `720 seconds (12 minutes)` | Prevents duplicate enqueuing while 10-minute calls are active. |
| **ECS Task Stop Timeout** | `30 seconds` | `120 seconds` + Task Protection API | Prevents severing active calls during scale-in or deployments. |
| **Database Network Security** | `publicly_accessible = true`, CIDR `0.0.0.0/0` | Private subnets, SG ingress strictly from ECS SG | Neutralizes external VAPT penetration. |
| **Database Encryption** | Unencrypted, 0-day retention | `storage_encrypted = true`, 7-day retention, Multi-AZ | Protects data at rest; auto-recovery across AZ failures. |
| **Secrets Management** | Plaintext in Git (`Pacer@2026!`) | AWS Secrets Manager (`voiz-pacer/runtime`) | Zero credentials committed to version control. |
| **IAM Permissions** | Single role with `Action = "*"` on `Resource = "*"` | Separate `task` role (SQS) & `execution` role (ECR/Logs/Secrets) | Enforces principle of least privilege. |
| **CloudWatch Log Retention** | Infinite accumulation (growing bill) | `retention_in_days = 30` | Halts runaway log storage costs. |
| **Container Runtime** | `python:latest` running as `root` | `python:3.14-slim`, non-root user `pacer` (UID 10001) | Hardened immutable container execution. |

---

## 🚨 Production CloudWatch Metric Alarms (`infra/alarms.tf`)

The service publishes atomic CloudWatch Embedded Metric Format (EMF) samples every 60 seconds. The following 4 alarms page on-call within 10 minutes:

| Metric Name | Threshold & Evaluation | Severity | Action Triggered |
|---|---|---|---|
| `DemandWithoutStarts` | $\ge 1$ for 5 consecutive 1-min periods | **P1 (Operational)** | Alert on-call: workers are deadlocked or slots are leaked while eligible backlog exists. |
| `Vendor429` | $\ge 5$ in a single 1-min period | **P1 (Throttling)** | Alert on-call: pacing algorithm failing; investigate trunk start rate. |
| `OutsideWindow` | $\ge 1$ in any 1-min period | **P0 (Regulatory Breach)** | Page on-call immediately; automatically trigger campaign emergency pause. |
| `Heartbeat` | $< 1$ for 3 consecutive 1-min periods | **P1 (Availability)** | Alert on-call: container supervisor or background monitor thread has failed. |

---

## ⚡ Quickstart & Verification Commands


### 1. Environment Setup & Tests
```bash
# Set up virtual environment
python3 -m venv .venv && source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Run the full 92-test regression suite
python -m pytest -v

# Verify SHA-256 evidence digests against reports
python tools/replay_evidence.py check

# Validate Terraform infrastructure
cd infra && terraform validate && cd ..
```

### 2. Run Campaign Simulation
```bash
# Run default production-like day (Seed 7)
python -m sim.run_campaign --seed 7

# Run high-stress scenario (3 schedulers, 5% carrier hang rate)
python -m sim.run_campaign --seed 19 --replicas 3 --hang-rate 0.05

# Run without hangs to verify strict 19:00 IST cutoff
python -m sim.run_campaign --seed 7 --hang-rate 0.0
```

### 3. Launch Real-Time Operations Dashboard
```bash
# Continuous live refresh (updates every 1 second)
python -m pacer.dashboard --store .state/pacer.sqlite

# Single snapshot check
python -m pacer.dashboard --store .state/pacer.sqlite --once

# Or via admin CLI
python -m pacer.admin dashboard --store .state/pacer.sqlite
```

### 4. Admin CLI Controls & Evidence Reconciliation
```bash
# Check campaign status
python -m pacer.admin status --store .state/pacer.sqlite

# Emergency pause campaign
python -m pacer.admin pause --store .state/pacer.sqlite --apply

# Reconcile carrier CDR export with cryptographic digest verification
python -m pacer.admin reconcile --store .state/pacer.sqlite --evidence evidence.json --apply

# Resume paused campaign
python -m pacer.admin resume --store .state/pacer.sqlite --apply
```

---

## 📁 Repository Layout

```
voiz-pacer/
├── REPORT.md                  # Concise 90-line post-mortem & incident diagnosis
├── AI_LOG.md                   # AI engineering assistance & decision log
├── INCIDENT.md                 # Original SEV-1 incident description from 24-Nov
├── README.md                   # System documentation, visual architecture & run guide
├── Dockerfile                  # Hardened Python 3.14-slim non-root container (UID 10001)
├── requirements.txt            # Minimal dependencies (pytest)
├── infra/
│   ├── main.tf                 # Remediated Terraform (ap-south-1 Mumbai, private RDS, SQS 720s)
│   └── alarms.tf               # CloudWatch metric alarms (DemandWithoutStarts, 429, OutsideWindow)
├── pacer/
│   ├── admin.py                # Admin CLI (status, pause, recover, reconcile, dashboard)
│   ├── clock.py                # SimClock with ZoneInfo("Asia/Kolkata")
│   ├── compliance.py           # Strict IST window (08:00–19:00) with 5s closing buffer
│   ├── config.py               # Pacer runtime configuration
│   ├── dashboard.py            # ANSI terminal operations telemetry dashboard
│   ├── dispatcher.py           # Atomic worker dispatch, slot pool & pre-dial checks
│   ├── health.py               # Heartbeat probe & CloudWatch EMF metric publisher
│   ├── logging_utils.py        # Log formatter stripping sensitive borrower PII
│   ├── main.py                 # Graceful drain entrypoint with SIGTERM handling
│   ├── protection.py           # ECS task protection client with cohort expiration
│   ├── retry.py                # Exponential backoff & next-day rollover logic
│   ├── scheduler.py            # HA scheduler loop querying due borrowers
│   ├── slots.py                # Local concurrency slot pool
│   ├── store.py                # Transactional borrower & attempt store with SHA-256 evidence digests
│   └── telephony.py            # Telephony vendor interface (untouched)
├── sim/
│   ├── report.py               # Official measurement harness (untouched)
│   └── run_campaign.py         # Full calling day simulation runner
├── tests/
│   ├── test_admin.py           # Admin CLI and dashboard tests
│   ├── test_compliance.py      # Calling window boundary tests
│   ├── test_dispatcher.py      # Atomic claim, rollback, and 429 backoff tests
│   ├── test_incident_followup.py # ECS task protection, health probe, and timezone offset tests
│   ├── test_recovery.py        # Recovery, multi-task, and SHA-256 conflict tests
│   ├── test_retry.py           # Retry backoff growth tests
│   ├── test_slots.py           # Concurrency slot condition synchronization tests
│   └── test_three_critical_concerns.py # 24 dedicated edge-case tests (PII, 7 PM IST, duplicate calls)
├── tools/
│   └── replay_evidence.py      # SHA-256 evidence manifest generator & verifier
└── out/
    ├── before-7.json / after-7.json             # Seed 7 baseline vs fixed replay evidence
    ├── before-42.json / after-42.json           # Seed 42 baseline vs fixed replay evidence
    ├── before-19-stress.json / after-19-stress.json # Stress scenario replay evidence
    ├── before-7-nohang.json / after-7-nohang.json # No-hang scenario replay evidence
    ├── capacity-*.json                          # Concurrency scaling sweep evidence
    └── *-manifest.json                          # Cryptographic SHA-256 verification manifests
```

---

## 📜 License & Compliance Disclaimers
All borrower names, phone numbers, and debt amounts in this repository are synthetic. This project adheres strictly to the Reserve Bank of India (RBI) Fair Practices Code for Digital Lending and the Digital Personal Data Protection (DPDP) Act 2023.
