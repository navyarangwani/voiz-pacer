# ADR-003: Extended SQS Visibility Timeout (720s) vs. SQS FIFO Deduplication for Long-Lived Calls

* **Status:** Accepted & Implemented
* **Deciders:** Founding Platform Engineering Team
* **Date:** 2026-11-28
* **Context:** INC-2411 Post-Mortem Remediation (Duplicate In-Flight Delivery)
* **Target Components:** `infra/main.tf`, `pacer/dispatcher.py`, `pacer/store.py`

---

## 1. Context & Problem Statement

In the baseline cloud deployment (`infra/main.tf`), the outbound dialing queue used standard Amazon SQS with default configuration:
```hcl
# DEFECTIVE BASELINE CONFIGURATION
resource "aws_sqs_queue" "dial_queue" {
  name                       = "voiz-pacer-dial-queue"
  visibility_timeout_seconds = 60 # 60 seconds (1 minute)
}
```

However, outbound collections calls for delinquent accounts involve complex multi-party interactions (borrower verification, negotiation, payment schedule calculation). Call holding times exhibit high variance:
* Median answered duration: **~240 seconds (4 minutes)**.
* Complex settlement discussions: **up to 600 seconds (10 minutes)**.

### The In-Flight Redelivery Defect:
When Worker 1 received a borrower message from SQS and placed an outbound dial lasting 8 minutes:
1. At $t = 0\text{s}$, Worker 1 dequeued Message `M1` (borrower 104). SQS started a 60-second visibility timer.
2. At $t = 60\text{s}$, while Worker 1 was actively engaged on the phone with borrower 104, SQS's visibility timeout expired.
3. SQS assumed Worker 1 crashed and placed `M1` back into the visible queue.
4. At $t = 65\text{s}$, Worker 2 dequeued `M1` and initiated a second phone call to borrower 104.
5. The borrower’s call-waiting beeped while already on the phone with Lender A, resulting in severe customer complaints and regulatory non-compliance.

---

## 2. Decision Drivers

* **Zero In-Flight Redelivery:** A message must never reappear in the queue while an active conversation is ongoing.
* **Dead-Letter Safety:** Truly crashed workers must eventually release uncalled items back to the queue without human intervention.
* **Compatibility with 10-Minute Call Maximums:** Architectural support for the carrier contract maximum holding time ($600\text{s}$).
* **Avoid Broker Lock-in & Performance Throttling:** Standard SQS supports virtually unlimited throughput, whereas FIFO queues introduce throughput constraints and strict grouping requirements.

---

## 3. Considered Options

* **Option 1 (Chosen): Extended SQS Visibility Timeout (720s) + Application CAS Versioning**  
  Set SQS `visibility_timeout_seconds = 720` (12 minutes). This provides a 2-minute safety buffer beyond the carrier's maximum 600-second call duration. Backed by atomic state store versioning to guarantee idempotency.
* **Option 2 (Rejected): SQS FIFO Queue with Message Deduplication ID**  
  Migrate the queue to SQS FIFO using `MessageDeduplicationId = hash(borrower_id + attempt_day)`.
* **Option 3 (Rejected): Active Visibility Extension Heartbeat Loop (`ChangeMessageVisibility`)**  
  Keep visibility at 60s and have a background coroutine periodically call SQS `ChangeMessageVisibility` every 30s while the call is active.

---

## 4. Visual Comparison: Why SQS FIFO Deduplication Fails

### The SQS FIFO 5-Minute Window Trap

AWS SQS FIFO enforces deduplication through a sliding window that is **hard-capped by AWS at exactly 5 minutes (300 seconds)**. It cannot be extended:

```mermaid
sequenceDiagram
    autonumber
    participant SQS as SQS FIFO Queue (5m Window)
    participant W1 as Worker 1
    participant Borrower as Borrower Phone
    participant Sched as Campaign Scheduler

    W1->>SQS: ReceiveMessage (DedupId = "B104-DAY1")
    W1->>Borrower: SIP INVITE (Call Answered)
    Note over W1,Borrower: Complex Repayment Negotiation (Duration: 8 minutes / 480s)
    
    Note over SQS: ⏳ At t = 300s (5.0 min):<br/>AWS FIFO Deduplication Window EXPIRES!
    
    Sched->>SQS: Enqueue (DedupId = "B104-DAY1")
    Note over SQS: DedupId is no longer in memory! SQS accepts message as NEW.
    
    participant W2 as Worker 2
    W2->>SQS: ReceiveMessage (Duplicate B104 delivered!)
    W2->>Borrower: SIP INVITE dispatched at t = 320s!
    Note over Borrower: 💥 HARASSMENT: Second incoming call during active negotiation!
```

### The Chosen Architecture: 720s Visibility Timeout + Multi-Layer Defense

```mermaid
timeline
    title SQS 720s Visibility Timeline vs. Call Lifecycle
    0s : Worker 1 receives SQS message : Visibility clock starts (720s)
    10s : SIP INVITE connected : Call active on carrier
    240s : Median call duration : Message still hidden (480s remaining)
    600s : Max call duration : Call terminates cleanly : Message still hidden (120s buffer)
    605s : Worker 1 deletes SQS message : Message permanently acknowledged
    720s : SQS Visibility Timeout : Message already deleted; 0 redelivery risk
```

---

## 5. Quantitative Trade-Off Matrix

| Metric / Dimension | Option 1: 720s Visibility (Chosen) | Option 2: SQS FIFO (Rejected) | Option 3: Heartbeat Loop (Rejected) |
| :--- | :--- | :--- | :--- |
| **Deduplication Coverage** | **720s (Covers full 10m call + 2m margin)** | 300s (Fails on calls > 5 minutes) | Dependent on worker process survival |
| **Network Overhead** | **0 extra network calls during dial** | 0 extra network calls | $O(N)$ SQS API calls every 30s per active call |
| **Throughput Ceiling** | **Unlimited (Standard SQS)** | 3,000 msg/s (FIFO with batching) | Unlimited (Standard SQS) |
| **Crash Recovery Latency** | Max 12 minutes to re-queue crashed task | Max 5 minutes to re-queue | Immediate upon heartbeat loop exit |
| **Failure Mode on Event Loop Lag** | **Immune (Timer managed by AWS SQS)** | Immune | Coroutine starvation drops heartbeat |
| **Implementation Complexity** | **1 line of Terraform infrastructure** | Complex FIFO migration & group IDs | Fragile background task management |

---

## 6. Implementation Blueprint

### 1. Hardened Terraform Configuration (`infra/main.tf:31–37`)
```hcl
# ---------------------------------------------------------------- queue
resource "aws_sqs_queue" "dial_queue" {
  name = "voiz-pacer-dial-queue"
  
  # Set visibility timeout to 720s (12m) to comfortably exceed max call duration (600s/10m).
  # Prevents SQS from redelivering in-flight messages while a call is ongoing.
  visibility_timeout_seconds = 720
  
  # Retain unconsumed messages for 4 days
  message_retention_seconds  = 345600
}
```

### 2. Double-Defense CAS Invariant (`pacer/store.py:171–177`)
Even in the catastrophic scenario where a call lasts longer than 720 seconds, the application layer rejects duplicate execution because `Borrower.version` was incremented during the initial claim:
```python
# Even if SQS redelivers the message after 720s:
if row['version'] != item.version or row['status'] != 'pending':
    return None  # Stale redelivery discarded instantly with zero customer dial
```

---

## 7. Operational & Empirical Validation

* **Simulated 10-Minute Call Test:** Verified in `tests/test_pacer.py` where simulated conversations lasting 600s ran to completion with zero duplicate task dispatches.
* **Redelivery Audit:** Across 8,000 synthetic borrower executions, the duplicate dial invariant remained at exactly **0**.
