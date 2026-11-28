# AI Assistance & Engineering Collaboration Log

**Assessment Project:** VOIZ Campaign Pacer Incident Remediation (INC-2411)  
**Date:** 28-November-2026  
**Document Target:** Deliverable for Technical Review & Hiring Evaluation  

---

## 1. AI Tools & Environment Used

- **Primary AI Assistant:** Antigravity AI Engineering Platform (Anthropic Claude 3.7 Sonnet / Google DeepMind Gemini model runtime).
- **Execution & Validation Harness:**
  - Standard Library `pytest 9.2.0` on Python 3.14.2.
  - HashiCorp Terraform CLI v1.8.x (`terraform fmt`, `terraform validate`).
  - Campaign Simulation Harness (`sim/run_campaign.py`, `sim/report.py`).
  - SQLite3 with ACID transaction and file-backed multi-connection concurrency testing.
  - Git version control (`origin/main`).

---

## 2. Most Critical Prompts & Strategic Engineering Queries

### Prompt 1: Root Cause & Symptom Dissection
> *"Reproduce the incident using the campaign simulator on Seed 7 and baseline logs. Analyze why dials collapsed from 850/hr to zero, why borrowers were called after PTP, and why calls were initiated at 19:20 and 19:41 IST. Pinpoint the exact file and line in the original code for each symptom in INCIDENT.md."*

- **Intent & Rationale:** Rather than guessing or treating symptoms in isolation, force the AI to correlate every reported production anomaly to specific lines in the codebase and verify the failure sequence against empirical simulator traces.
- **Outcome:** Successfully isolated the unhandled `TimeoutError` from 2% carrier hangs that bypassed slot release, identified the dual-scheduler race condition at `pacer/scheduler.py:38`, and proved the inclusive hour check bug at `pacer/compliance.py:9`.

---

### Prompt 2: Atomic State Machine & Absorbing Terminal Protection
> *"Design an atomic borrower claiming and terminal state protection mechanism in `pacer/` that prevents race conditions between multiple workers and redundant queue deliveries, without rewriting the existing working codebase from scratch. Ensure PTP is an absorbing terminal state."*

- **Intent & Rationale:** Fix borrower double-calling and post-PTP redials with minimal, surgical changes that preserve backward compatibility with the existing persistence schema.
- **Outcome:** Implemented optimistic version checking with atomic compare-and-swap (CAS) transitions (`UPDATE borrowers SET status='in_progress', version=version+1 WHERE id=? AND version=? AND status='pending'`). Terminal outcomes (`ptp`, `refused`) permanently absorb and prevent any subsequent dial.

---

### Prompt 3: Infrastructure Defect Correlation & Cloud Hardening
> *"Analyze `infra/main.tf` and connect each infrastructure defect to the symptoms reported in INCIDENT.md (e.g., SQS visibility timeout vs 10-minute call, CPU autoscaling vs trunk channel limits, dummy healthcheck, 30s stopTimeout). Propose prioritized fixes for AWS deployment in India."*

- **Intent & Rationale:** Bridge the gap between application-level code and cloud runtime misconfigurations that caused the 18:00 scale-in cutoff and VAPT security failures.
- **Outcome:** Formulated the infrastructure remediation: migrated region from `us-east-1` to `ap-south-1` (Mumbai), increased SQS visibility timeout to 720s (12 min), added ECS 120s stop timeout with Task Protection API, and restricted RDS to private subnets with KMS encryption.

---

### Prompt 4: Empirical Verification Across Multiple Seeds & Stress Scenarios
> *"Run matched before/after campaign simulations across multiple seeds (Seed 7, Seed 42) and a high-stress non-default scenario (Seed 19 with 3 scheduler replicas and 5% carrier hang rate). Validate zero customer harm, zero out-of-window calls, zero 429s, and zero PII in logs."*

- **Intent & Rationale:** Prevent confirmation bias by testing across varied pseudorandom borrower behaviors and extreme concurrency contention.
- **Outcome:** Produced the cryptographic evidence matrix in `REPORT.md`. Crucially surfaced the `7-nohang` test, proving that when carrier hangs are eliminated, the baseline code placed 1,092 calls past 19:00 IST, whereas the remediated pacer achieved zero.

---

### Prompt 5: Mathematical Modeling & Little's Law Scaling Proof
> *"Using Little's Law ($L = \lambda W$) and empirical call duration distributions, prove mathematically what the binding constraint is on system throughput. Answer whether the pacer should autoscale and design the target architecture for 50 lenders."*

- **Intent & Rationale:** Provide formal mathematical justification against naive horizontal auto-scaling and evaluate realistic optimizations (e.g. ring timeout reduction).
- **Outcome:** Proved that with $L=40$ channels and mean holding time $W=113.48$s, maximum throughput is strictly bounded at $\sim 21.15$ calls/min. Proved that doubling workers only causes contention (+17.7%), while reducing ring timeout from 37.5s to 20s unlocks +7.5% free throughput.

---

## 3. Critical Judgment: Where the AI Was Wrong & How It Was Corrected

The core value of senior platform engineering is exercising rigorous judgment over AI proposals. Below are five instances where the AI generated incomplete, sub-optimal, or mathematically flawed solutions, and how they were caught and corrected:

### Instance 1: Scope Expansion into Unneeded Production Adapters
- **What the AI proposed:** The AI initially attempted to rewrite the entire project into an enterprise AWS deployment, writing custom `boto3` SQS polling daemons, `asyncpg` connection pools for PostgreSQL, and external SIP vendor client classes.
- **How it was caught & corrected:** The candidate brief explicitly states: *"This is a debugging and judgement exercise, not a build exercise... You do not need an AWS account and should not deploy anything. The repo includes the Terraform, the Dockerfile and the container entrypoint exactly as they were deployed."* I rejected the AI's proposal, kept external dependencies strictly limited to the Python standard library plus pytest, and focused all effort on fixing the core concurrency defects in `pacer/` and auditing `infra/` as code review.

---

### Instance 2: Rejecting Historical Vendor Evidence During Campaign Recovery
- **What the AI proposed:** When designing the historical evidence reconciliation command (`pacer/admin.py reconcile`), the AI initially programmed the input validator to reject any vendor CDR export containing calls after 19:00 IST or borrowers exceeding 3 attempts, raising a `ValueError`.
- **How it was caught & corrected:** In the real world, INC-2411 *actually happened* — the carrier CDRs already contain out-of-window and duplicate calls. A recovery tool that crashes on dirty historical data is useless for production incident remediation. I instructed the AI to rewrite the ingestion logic to accept historical CDRs, record cryptographic SHA-256 digests of the payload, write explicit audit records into `recovery_violations`, and block compromised borrowers from receiving further calls without crashing the reconciliation process.

---

### Instance 3: Recommending Queue-Depth Autoscaling for Fixed-Trunk Telephony
- **What the AI proposed:** When reviewing the autoscaling policy in `infra/main.tf`, the AI suggested replacing the CPU target tracking policy with an SQS queue-depth policy (`ApproximateNumberOfMessagesVisible`), arguing that adding worker pods would drain the queue faster during morning peak backlog.
- **How it was caught & corrected:** The AI confused *demand* (SQS queue backlog) with *capacity* (SIP trunk channels). The carrier trunk has a licensed hard ceiling of 40 concurrent channels and 30 starts/minute. Spinning up 6 or 10 Fargate tasks does not license additional telephony lines; it simply creates distributed worker contention and amplifies 429 throttling storms. I overrode the AI, rejected horizontal autoscaling on fixed trunks, and pinned the ECS task count to 2 strictly for High Availability (HA) active-active redundancy.

---

### Instance 4: The Timezone Offset & Queue Ingestion Latency Trap
- **What the AI proposed:** The AI initially proposed fixing the late-call defect by simply changing `start.hour <= 19` to `start.hour < 19` inside `pacer/compliance.py` during scheduler borrower selection.
- **How it was caught & corrected:** I identified two fatal flaws with this approach:
  1. It relied on system local time rather than canonical `Asia/Kolkata` (UTC+05:30), causing complete failure when deployed on UTC cloud servers.
  2. Filtering solely at enqueue time leaves an open window: a message enqueued at 18:58 IST that experiences queue backlog or worker delay will still be dialed by a worker at 19:05 IST. I forced the implementation of a **two-phase check**: normalizing all timestamps to IST and enforcing a mandatory pre-dial guard with a **5-second setup closing buffer** (`now + 5s < 19:00:00 IST`) immediately before the SIP trunk call is initiated.

---

### Instance 5: The Little's Law Weighted Duration Arithmetic Error
- **What the AI proposed:** During early capacity calculations, the AI claimed that decreasing telephony ring timeout from 37.5s to 20s (a 17.5s reduction) would increase overall campaign throughput by **+37.5%**.
- **How it was caught & corrected:** The AI made a classic arithmetic mistake: it calculated $(37.5 - 20) / 37.5 = 46.6\%$ on the unanswered call outcome and asserted a blanket ~37.5% throughput gain across the entire system. I recalculated the weighted average: unanswered calls account for only 45% of non-hung traffic. A 17.5s saving on 45% of calls reduces mean call duration $W$ by $17.5 \times 0.45 = 7.875$ seconds (from 113.48s to 105.6s). Under Little's Law, the true throughput uplift is $(113.48 / 105.6) - 1 = \mathbf{+7.46\%}$ (nominal ~7.5%). I corrected the report and capacity documentation accordingly.

---

## 4. Key Engineering Takeaways & Human Oversight Principles

1. **AI accelerates diagnosis, but domain invariants require human verification:** AI models excel at scanning codebases for syntax and common patterns, but they frequently miss regulatory nuances (such as RBI 19:00 IST cutoffs or DPDP data residency norms) unless explicitly constrained by human requirements.
2. **Never accept scaling advice without mathematical proof:** Modern LLMs often default to "horizontal scaling" patterns (adding queues, caching layers, and autoscaling pods) without checking whether the bottleneck is compute-bound or downstream I/O-bound (in this case, fixed telephony SIP licenses).
3. **Reproducibility is the ultimate defense:** By building automated SHA-256 evidence verification manifests into `tools/replay_evidence.py`, every claim generated during this remediation was proven against raw simulation data rather than taken on faith from AI outputs.
