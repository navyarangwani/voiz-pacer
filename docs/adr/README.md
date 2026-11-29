# Architecture Decision Records (ADRs) · VOIZ Pacer Engine

This directory documents the core architectural and distributed systems decisions made during the post-mortem analysis and production remediation of **INC-2411 (SEV-1)** on the VOIZ outbound collections pacer.

Each record follows the **MADR (Markdown Architectural Decision Records)** standard, incorporating formal mathematical models, trade-off matrices, failure mode analyses, and Mermaid sequence/flow diagrams.

---

## 📑 Architectural Decision Index

| ADR ID | Decision Title | Status | Core Impact & Invariants | Key Technologies & Files |
| :--- | :--- | :--- | :--- | :--- |
| [**ADR-001**](ADR-001-relational-cas-vs-redis-redlock.md) | **Relational Optimistic CAS Versioning vs. Redis Redlock** | `Accepted` | Eliminates split-brain races on 10m calls; enforces absorbing terminal lock on Promise-to-Pay (PTP). | `pacer/store.py`<br/>`pacer/dispatcher.py` |
| [**ADR-002**](ADR-002-trunk-capacity-littles-law-vs-cpu-autoscaling.md) | **Enforcing Physical Trunk Bounds via Little's Law ($L = \lambda W$) vs. CPU Autoscaling** | `Accepted` | Disproves horizontal CPU autoscaling on fixed 40-channel trunks; unlocks +7.5% capacity via ring timeout tuning. | `infra/main.tf`<br/>`pacer/store.py` |
| [**ADR-003**](ADR-003-sqs-extended-visibility-vs-fifo-deduplication.md) | **Extended SQS Visibility Timeout (720s) vs. SQS FIFO Deduplication ID** | `Accepted` | Overcomes SQS FIFO's 5-minute sliding window expiration; guarantees zero in-flight redelivery during 10m calls. | `infra/main.tf`<br/>Amazon SQS |
| [**ADR-004**](ADR-004-two-phase-calling-window-guard.md) | **Two-Phase Calling Window Guard with 5s Setup Buffer vs. Enqueue-Only Validation** | `Accepted` | Strictly enforces `< 19:00:00 IST` for RBI compliance; eliminates the queue latency trap with 5s closing buffer. | `pacer/compliance.py`<br/>`pacer/store.py` |

---

## 🏛️ Architectural Principles

1. **Zero Customer Harm Takes Absolute Precedence:**  
   In collections pacing, false positives (harassment, duplicate dials, calling after payment promise, out-of-window contact) cause irreparable regulatory and human harm. When in doubt, the system fails closed (holding ambiguous calls in `review` rather than blind redialing).

2. **Durable Relational Truth Over Secondary In-Memory Caches:**  
   Distributed lock managers (e.g., Redis Redlock) introduce dual-state split-brain vulnerabilities when network delays or process pauses exceed lock TTLs. The pacer maintains all state transitions inside the primary ACID database using atomic compare-and-swap (CAS) row versioning.

3. **Physics Over Cloud Provisioning (Little's Law):**  
   More compute containers cannot create physical telephony lines. Fixed SIP trunks ($L = 40$) enforce a strict mathematical maximum throughput ($\lambda = L / W$). Scaling containers horizontally without expanding SIP trunk capacity only produces 429 throttling cascades.

4. **Multi-Layer Defensive Validation:**  
   Every regulatory invariant (calling hours, daily caps, terminal PTP) is validated at **both** enqueue time and pre-dial execution time, guarding against queue backlog propagation delays.

---

## 🔄 Lifecycle of an Architecture Decision Record

```mermaid
stateDiagram-v2
    [*] --> Proposed: Incident / Scaling Need
    Proposed --> Evaluated: Mathematical Modeling & Trade-Off Matrix
    Evaluated --> Accepted: Simulation Validation (0 Invariant Violations)
    Accepted --> Implemented: Committed to Production Codebase
    Implemented --> Superceded: Major Topology Shift (Multi-Trunk DRR)
```
