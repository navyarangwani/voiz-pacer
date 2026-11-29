# VOIZ Campaign Pacer — On-Call Incident Operations Runbook

**Service:** `voiz-pacer`  
**Severity Tier:** P0 (Regulatory Compliance / Borrower Safety) & P1 (Trunk Capacity & Availability)  
**Target Environment:** Staging & Production ECS Fargate Tasks  

---

## 1. P0 Incident: Emergency Campaign Pause

### Trigger Conditions
* CloudWatch Alarm `Pacer-OutsideCallingWindow` fires (`OutsideWindow >= 1` in any 1-minute window).
* Operator or compliance notification of post-PTP contact or duplicate dials within 10 minutes.
* Carrier reports vendor rate saturation or unauthorized burst traffic.

### Immediate Escalation & Execution (Target SLA: < 2 minutes)
1. **Connect to Operational Bastion / ECS Task:**
   Execute an interactive AWS SSM Session or Bastion connection pointing to the campaign state:
   ```bash
   aws ssm start-session --target <pacer-bastion-instance-id>
   ```

2. **Execute Campaign Pause via Admin Tool:**
   ```bash
   python -m pacer.admin pause --store /var/data/pacer.sqlite --lender LENDER_A --apply
   ```
   *Note: In multi-tenant environments, specify `--lender <ID>` for each affected lender. The `--apply` flag commits the transactional pause state; omitting it executes a safe in-memory dry-run.*

3. **Verify Pause State via Admin & Dashboard:**
   Query the store status directly:
   ```bash
   python -m pacer.admin status --store /var/data/pacer.sqlite --lender LENDER_A
   ```
   Confirm `"paused": true` in the JSON output. Then query the operational dashboard:
   ```bash
   python -m pacer.dashboard --store /var/data/pacer.sqlite --once
   ```
   **Acceptance Criteria:**
   * `Campaign State:` displays `[PAUSED BY OPERATOR]`.
   * Active trunk workers immediately stop claiming new accounts from the backlog (`admitted=False`).
   * In-flight calls are permitted to complete naturally; no new dials are initiated.

---

## 2. P1 Incident: Telephony Trunk Capacity & Leak Recovery

### Trigger Conditions
* CloudWatch Alarm `Pacer-DemandWithoutStarts` fires (eligible borrower backlog exists, but 0 starts are placed).
* Dashboard reports `Unresolved Held: > 0` with `Trunk Headroom: 0 channels free`.

### Diagnostic & Recovery Workflow
1. **Inspect Active Lease Reaper Telemetry:**
   Check if worker crashes or Fargate spot preemption left orphaned channels in `review` state:
   ```bash
   python -c "from pacer.dashboard import fetch_telemetry; from pathlib import Path; d = fetch_telemetry(Path('/var/data/pacer.sqlite')); print('Unresolved held channels:', d.get('unresolved_held_channels'))"
   ```

2. **Conservative Channel Retention Policy:**
   * If calls crashed during `submitting`, the channel is conservatively retained to prevent carrier over-allocation until carrier CDR records confirm call termination.
   * Do **not** forcefully drop channels without carrier CDR proof.

3. **Ingest Carrier Reconciliation Evidence:**
   Once the vendor exports the carrier ledger (CDR stream):
   ```bash
   python -m pacer.admin reconcile --apply --store /var/data/pacer.sqlite --evidence /tmp/cdr_export.json
   ```
   * Upon successful reconciliation, `channel_held` drops back to 0, restoring trunk headroom automatically.

---

## 3. Resuming Campaign Traffic

Before resuming any campaign from pause:
1. Ensure the calling window is active (between 08:00 IST and 18:59:55 IST).
2. Confirm zero unresolved compliance alerts on the dashboard.
3. Execute resume:
   ```bash
   python -m pacer.admin resume --store /var/data/pacer.sqlite --lender LENDER_A --apply
   ```
4. Confirm campaign active:
   ```bash
   python -m pacer.admin status --store /var/data/pacer.sqlite --lender LENDER_A
   ```
   Confirm `"paused": false` in the output.
5. Monitor dashboard for 5 minutes:
   ```bash
   python -m pacer.dashboard --store /var/data/pacer.sqlite
   ```
   Confirm `Campaign State: [RUNNING / PACING]` and pacing throughput stabilizes within licensed channel caps.
