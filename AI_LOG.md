# AI Assistance & Engineering Collaboration Log
**Assessment Project:** VOIZ Pacer Incident Remediation (INC-2411)  
**Date:** 28-Nov-2026  
**Document Target:** Part of Required Submission Deliverables  

---

## 1. AI Tools & Environment Used

- **Primary AI Assistant:** Antigravity AI Engineering Platform (Anthropic Claude 3.7 Sonnet / Google DeepMind Gemini model runtime).
- **Execution & Validation Tools:**
  - Standard Library `pytest 9.2.0` on Python 3.14.2.
  - HashiCorp Terraform CLI v1.8.x (`terraform fmt`, `terraform validate`).
  - Campaign Simulation Harness (`sim/run_campaign.py`, `sim/report.py`).
  - SQLite3 with in-memory and file-backed transaction testing.
  - Git version control.

---

## 2. Most Important Prompts & Engineering Queries

### Prompt 1: Root Cause & Symptom Dissection
> *"Reproduce the incident using the campaign simulator on Seed 7 and baseline logs. Analyze why dials collapsed from 850/hr to zero, why borrowers were called after PTP, and why calls were initiated at 19:20 and 19:41 IST. Pinpoint the exact file and line in the original code for each symptom in INCIDENT.md."*

**Verified outcome:** The 600-second timeout handler was missing. Both vendor-error handlers released their slots. Immediate 429 requeueing amplified traffic and pre-charging inflated counters. See the before/after manifests in REPORT.md.

---

### Prompt 2: Atomic Claiming & Absorbing Terminal State Machine
> *"Design an atomic borrower claiming and terminal state protection mechanism in `pacer/` that prevents race conditions between multiple workers and redundant queue deliveries, without rewriting the existing working codebase from scratch. Ensure PTP is an absorbing terminal state."*

**Verified outcome:** A SQLite write transaction checks borrower version and eligibility, reserves the borrower and inserts the attempt together. Completion increments the version. Separate connections coordinate only when they use the same durable store.

---

### Prompt 3: Infrastructure Defect Correlation & Hardening
> *"Analyze `infra/main.tf` and connect each infrastructure defect to the symptoms reported in INCIDENT.md (e.g., SQS visibility timeout vs 10-minute call, CPU autoscaling vs trunk channel limits, dummy healthcheck, 30s stopTimeout). Propose prioritized fixes for AWS deployment in India."*

**Verified outcome:** Visibility timeout, independent task budgets and short termination windows can amplify the incident. The simulator has no AWS queue or autoscaling. Their contributions to the lender incident require deployment evidence.

---

### Prompt 4: Empirical Verification Across Multiple Seeds & Stress Scenarios
> *"Run matched before/after campaign simulations across multiple seeds (Seed 7, Seed 42) and a high-stress non-default scenario (Seed 19 with 3 scheduler replicas and 5% carrier hang rate). Validate zero customer harm, zero out-of-window calls, zero 429s, and zero PII in logs."*

**Verified outcome:** The official harness measures accepted starts, borrower outcomes and selected safety counters. PTP measures a promise. The current table is generated from the saved replay JSON.

---

### Prompt 5: Binding Constraint & Scaling Mathematical Proof
> *"Using Little's Law and the simulator's empirical call duration distributions, prove mathematically what the binding constraint is on system throughput. Answer whether the pacer should autoscale and design the target architecture for 50 lenders."*

**Verified outcome:** At 2% hangs, nominal mean occupancy including the timeout is about 123.2 seconds. A throughput projection also depends on admission overhead, the start quota and demand. The original 37.5% ring-time gain was an arithmetic error.

---

## 3. Instances Where the AI Was Wrong or Incomplete & How It Was Caught

### Instance 1: Scope Expansion into Unneeded Production Adapters
- **What the AI did wrong:** During the initial phase, the AI attempted to build full-scale production adapters (writing external boto3 SQS clients, asyncpg PostgreSQL connection managers, and live telephony vendor SDKs), treating the assessment as an AWS deployment build exercise.
- **How the engineer caught it:** The engineer re-read the candidate brief carefully:
  > *"This is a debugging and judgement exercise, not a build exercise... In production the pacer runs on AWS... You do not need an AWS account and should not deploy anything. The repo includes the Terraform, the Dockerfile and the container entrypoint exactly as they were deployed."*
  Furthermore, the user explicitly clarified: *"but it is a hackathon I don't need the production adapters as of now I only need to fix the problem."* The engineer immediately steered the AI back to fixing the root causes in `pacer/`, using the provided SQLite and in-memory queue abstractions to prove the fix with empirical simulator data, while treating Terraform and Dockerfile purely as code review deliverables.

---

### Instance 2: Rejecting Historical Vendor Evidence During Campaign Recovery
- **What the AI did wrong:** In writing the legacy recovery command (`pacer/admin.py` and `test_recovery.py`), the AI initially programmed the recovery logic to reject any vendor CDR export that contained calls placed after 19:00 IST or borrowers with more than 3 calls. The AI asserted that these records were "invalid under compliance rules" and should raise a `ValueError`.
- **How the engineer caught it:** The engineer recognized that during INC-2411, out-of-window calls and duplicate calls *actually occurred in reality*. A recovery system designed to ingest carrier CDRs from a damaged campaign cannot reject reality; doing so leaves the lender's existing database stranded and unrecoverable. The engineer instructed the AI to update the recovery logic so that historical evidence is imported into the ledger, explicit violation counters (`daily_attempt_cap_exceeded`, `outside_calling_window`) are recorded, and the borrower is blocked from receiving further calls that day while preserving PTP. New regression tests (`test_legacy_recovery_imports_over_cap_and_prevents_further_calls` and `test_legacy_recovery_imports_historical_start_times`) were added and verified.

---

### Instance 3: Recommending Queue-Depth or CPU Autoscaling for Fixed-Trunk Telephony
- **What the AI did wrong:** When reviewing the autoscaling policy in `infra/main.tf`, the AI initially proposed replacing the CPU target tracking policy with an SQS queue-depth autoscaling policy (`TargetTrackingScaling` on `ApproximateNumberOfMessagesVisible`), arguing that more tasks would drain the queue faster.
- **How the engineer caught it:** The engineer checked the telephony vendor constraints: the trunk has a hard ceiling of 40 licensed concurrent channels and 30 starts per minute. In an outbound calling system, queue backlog represents *demand*, but the SIP trunk represents *hard capacity*. Adding worker pods does not create additional SIP channels; it simply causes distributed pods to contend for the same 40 channels, causing immediate HTTP 429 storms. The engineer rejected the AI's proposal, proved the constraint using Little's Law, and pinned the ECS task count to 2 strictly for High Availability (HA) active-active redundancy.

## Follow-up verification

Codex reviewed the working tree against the archived original, added mixed-offset and process-loss regressions, exercised the service container, and regenerated the RCA evidence. The earlier inference that changing task count alone ensured a shared budget was incorrect. The production boundary and unverified staging checks are recorded in REPORT.md.
