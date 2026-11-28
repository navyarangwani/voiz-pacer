"""Automated 5-Minute Master MP4 Video Generator for VOIZ Pacer (INC-2411).

Follows the exact unified master script:
- Scene 1: Problem Introduction & The Hook (0:00 - 0:45)
- Scene 2: Phase 2A: Fixing Late Calls (pacer/compliance.py lines 9-19)
- Scene 3: Phase 2B: Fixing Slot Leaks & 429 Storms (pacer/dispatcher.py lines 41-50, 76-87)
- Scene 4: Phase 2C: Fixing Duplicate Calls & Post-PTP Redials (pacer/store.py lines 171-188, 269-286)
- Scene 5: Phase 2D: Infrastructure & Scale-In Protection (infra/main.tf lines 15, 35, 85, 213, 263-269)
- Scene 6: Phase 3: Live Verification in Terminal (pytest, replay check, dashboard)
- Scene 7: Phase 4: Little's Law Scaling Proof & Sign-Off (L = lambda W, conditional pause)

Renders 1080p slide visuals via Chrome headless, synthesizes speech via Windows Speech API,
and stitches the final video using imageio-ffmpeg.
"""
import os
import shutil
import subprocess
import wave
from pathlib import Path
import imageio_ffmpeg

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build_video"
BUILD_DIR.mkdir(parents=True, exist_ok=True)

FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

SCENES = [
    {
        "id": "scene_01",
        "phase": "Phase 1: Problem Introduction & The Hook",
        "title": "PREDIXION AI · VOIZ CAMPAIGN PACER (INC-2411)",
        "subtitle": "SEV-1 Post-Mortem, Systems Architecture & Production Remediation",
        "narration": (
            "Hi everyone, I'm Navya, and this is my platform engineering walkthrough for INC-2411 "
            "on Predixion AI's VOIZ collections pacer. On November 24th, our client Lender A hit a "
            "SEV-1 production failure across their credit card and personal loan portfolio: "
            "Borrowers were getting duplicate calls within minutes. "
            "Borrowers who had already promised to pay were getting called again. "
            "Calls were going out as late as 7:41 PM IST, a direct breach of the Reserve Bank of India's 7:00 PM cutoff rule. "
            "And by 11:00 AM, pacing collapsed to zero calls an hour, followed by over thirty live conversations "
            "abruptly dropped at 6:00 PM scale-in. "
            "The original team claimed nothing was stuck in the queue. But when I investigated, I discovered that an "
            "unhandled timeout on two percent carrier hangs leaked every single concurrency slot in memory, while dual "
            "uncoordinated schedulers flooded the queue with duplicates. "
            "Let me share my screen and walk you through the exact files and lines of code I changed to fix this."
        ),
        "type": "cards_4",
        "cards": [
            ("🚨 Duplicate Dials & Harassment", "Borrowers called multiple times within minutes due to uncoordinated schedulers and zero queue-level deduplication."),
            ("🚨 Late Calls Past 19:00 IST", "Direct RBI regulation breach: calls placed as late as 19:41 IST due to flawed inclusive checks evaluated only at enqueue time."),
            ("🚨 Total Pacer Stall by 11:00 AM", "Telephony vendor 2% carrier hangs timed out at 600s, skipping slot release and leaking all 40 concurrency slots in memory."),
            ("🚨 18:00 Scale-In Call Dropping", "Fargate default 30s stopTimeout sent SIGKILL to 10-minute active calls, dropping 30+ live borrower conversations.")
        ]
    },
    {
        "id": "scene_02",
        "phase": "Phase 2A: Fixing Late Calls (Past 19:00 IST)",
        "title": "Strict Calling Window & 5s Setup Buffer",
        "subtitle": "pacer/compliance.py (Lines 9–19) · Eliminating Out-of-Window Dials",
        "narration": (
            "First, in pacer slash compliance dot py, look at lines 11 through 13. "
            "The original code used an inclusive check: start dot hour less than or equal to 19. "
            "This literally allowed calls all the way up to 7:59 PM IST! "
            "Line 13 fixes this by strictly enforcing cfg dot window start less than or equal to now dot time, "
            "strictly less than cfg dot window end, strictly excluding 7:00 PM IST onwards. "
            "Now look at lines 16 to 19: can submit. The original code only checked time at enqueue. "
            "If a task was delayed in the queue, it dialed late. Line 18 introduces a five-second pre-dial setup buffer, "
            "guaranteeing that no SIP INVITE packet ever leaves the network after 6:59:55 PM IST, completely eliminating late dials."
        ),
        "type": "code_diff",
        "filename": "pacer/compliance.py",
        "before_label": "BEFORE (Flawed Inclusive Check at Enqueue)",
        "before_code": """# Defective Implementation: Allowed dials up to 19:59:59 IST!
def within_calling_window(start: datetime, cfg: PacerConfig) -> bool:
    # BUG: hour <= 19 permits 19:41 IST calls. Only checked at enqueue!
    return cfg.window_start <= start.hour <= cfg.window_end""",
        "after_label": "AFTER (Strict < 19:00 IST Window + 5s Closing Buffer)",
        "after_code": """ 9: def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
10:     \"\"\"Borrowers may only be called between 08:00 and 19:00.\"\"\"
11:     if now.tzinfo is None:
12:         raise ValueError("Calling decisions require an aware timestamp")
13:     return cfg.window_start <= now.astimezone(IST).time() < cfg.window_end  # < 19:00 STRICT
14: 
15: 
16: def can_submit(now: datetime, cfg: PacerConfig) -> bool:
17:     return within_calling_window(now, cfg) and within_calling_window(
18:         now + timedelta(seconds=cfg.closing_margin_s), cfg  # 5s PRE-DIAL SETUP BUFFER
19:     )""",
        "highlight_notes": [
            ("Line 13", "Strict inequality `< cfg.window_end` excludes 19:00:00+ IST entirely."),
            ("Lines 16-19", "5-second closing setup buffer (`now + 5s < 19:00 IST`) eliminates queue latency late dials.")
        ]
    },
    {
        "id": "scene_03",
        "phase": "Phase 2B: Fixing Slot Leaks & 429 Storms",
        "title": "Slot Leak Elimination & Throttling Backoff",
        "subtitle": "pacer/dispatcher.py (Lines 41–50 & 76–87) · Unconditional Cleanup & Uncharged Backoff",
        "narration": (
            "Next, in pacer slash dispatcher dot py, here is why the pacer collapsed to zero dials by 11:00 AM. "
            "Our telephony vendor has a two percent carrier hang rate. In the original code, when a 600-second timeout fired, "
            "an unhandled TimeoutError skipped cleanup entirely. Within three hours, all 40 local concurrency slots leaked, "
            "completely freezing the pacer. "
            "Look at line 48: I moved self dot slots dot release into an unconditional finally block so slots can never leak in memory. "
            "Now look at lines 82 to 87: On line 82, when HTTP four twenty-nine occurs, we back off for 60 seconds with zero attempt "
            "charge against the borrower's budget, because rate limiting is a carrier bottleneck, not a customer contact. "
            "And on line 86, when a carrier hang times out, we mark it outcome equals unknown, holding the borrower in review state "
            "rather than blindly redialing a phone line that might still be ringing."
        ),
        "type": "code_double",
        "filename": "pacer/dispatcher.py",
        "block1_title": "Lines 41–50: Unconditional Slot Cleanup in finally",
        "block1_code": """41:         try:
42:             if self.protection:
43:                 protected = await self.protection.acquire()
44:                 if not protected:
45:                     return
46:             await self._handle_claim(item, b)
47:         finally:
48:             self.slots.release()  # GUARANTEED CLEANUP: Never leaks slots on hangs!
49:             if protected:
50:                 await self.protection.release()""",
        "block2_title": "Lines 76–87: Uncharged 429 Backoff & Unknown Carrier Hang State",
        "block2_code": """76:             try:
77:                 result = await asyncio.wait_for(self._dial(attempt_id, b),
78:                     timeout=self.cfg.dial_timeout_s / self.clock.speed)
79:                 outcome = result.outcome
80:             except SubmissionDeferred:
81:                 outcome = 'cancelled'
82:             except RateLimited:
83:                 outcome = 'rate_limited'  # 60s backoff; 0 borrower attempt charge!
84:             except TelephonyError:
85:                 outcome = 'failed'
86:             except asyncio.TimeoutError:
87:                 outcome = 'unknown'       # 2% hangs held in review; no blind redial!""",
    },
    {
        "id": "scene_04",
        "phase": "Phase 2C: Fixing Duplicate Calls & Post-PTP Redials",
        "title": "Atomic CAS Row Claiming & Absorbing PTP Lock",
        "subtitle": "pacer/store.py (Lines 171–188 & 269–286) · Mutual Exclusion & Terminal State Protection",
        "narration": (
            "Now in pacer slash store dot py, look at lines 171 through 188. This fixes the duplicate calls. "
            "Inside an atomic database transaction, line 174 verifies that status is pending and version equals item dot version. "
            "Line 181 immediately transitions the row to in progress. If a second worker tries to claim the same borrower, "
            "line 174 rejects it immediately. This is our atomic compare-and-swap lock. "
            "Now scroll down to lines 269 through 286 in finish attempt. Here is our absorbing terminal state protection. "
            "Once a borrower confirms Promise to Pay, line 270 permanently locks their status to done. "
            "Any stale completion or callback from an earlier attempt is rejected. Promise to Pay can never be overwritten."
        ),
        "type": "code_double",
        "filename": "pacer/store.py",
        "block1_title": "Lines 171–188: claim_due_attempt() Atomic Compare-And-Swap (CAS)",
        "block1_code": """171:         with self.transaction():
172:             row = self.db.execute("SELECT * FROM borrowers WHERE id=?", (item.borrower_id,)).fetchone()
173:             if (not row or row['lender_id'] != cfg.lender_id or item.lender_id != cfg.lender_id
174:                     or row['status'] != 'pending' or row['version'] != item.version  # CAS VERSION
175:                     or row['next_attempt_at'] > due_time(now) or self.paused(cfg.lender_id)
176:                     or not can_submit(now, cfg)):
177:                 return None  # Instant rejection: concurrent workers cannot double-claim
181:             self.db.execute("UPDATE borrowers SET status='in_progress',attempts=?,attempt_day=? WHERE id=?",
182:                             (count, day, item.borrower_id))  # Atomic transition""",
        "block2_title": "Lines 269–286: _finish() Absorbing Terminal Promise to Pay (PTP)",
        "block2_code": """269:         if terminal:
270:             status = 'done'
271:             if 'ptp' in (b['last_outcome'], outcome):
272:                 final_outcome = 'ptp'  # Absorbing PTP state: immune to stale callbacks!
273:             else:
274:                 final_outcome = b['last_outcome'] if b['last_outcome'] in TERMINAL else outcome
275:         elif outcome == 'unknown':
276:             status = 'review'        # Held in review until carrier CDR reconciliation
283:         self.db.execute(\"\"\"UPDATE borrowers SET status=?,attempts=?,attempt_day=?,
284:             next_attempt_at=?,last_outcome=?,version=version+? WHERE id=?\"\"\", ...)""",
    },
    {
        "id": "scene_05",
        "phase": "Phase 2D: Infrastructure & Scale-In Protection",
        "title": "AWS Mumbai Architecture & Scale-In Protection",
        "subtitle": "infra/main.tf (Lines 15, 35, 85, 213, 263–269) · DPDP Residency & Trunk Capacity Bounds",
        "narration": (
            "Turning to cloud infrastructure in infra slash main dot tf: "
            "Line 15 migrates the region to ap south 1 Mumbai for strict RBI data localization and DPDP Act 2023 compliance. "
            "Line 35 raises SQS visibility timeout from 60 to 720 seconds, so active 10-minute calls never get redelivered as duplicates. "
            "Line 85 makes RDS private, encrypted at rest with KMS, with security group ingress strictly from ECS. "
            "Line 213 sets stop timeout to 120 seconds combined with the ECS Task Protection API, giving active calls up to 15 minutes to drain safely during deployments or scale-in. "
            "And lines 263 to 269: I pinned ECS task capacity to 2 strictly for High Availability and removed CPU autoscaling. "
            "Because the SIP trunk has a hard ceiling of 40 channels, scaling tasks on a fixed trunk does not license more channels; it only triggers four twenty-nine storms."
        ),
        "type": "code_cards",
        "filename": "infra/main.tf",
        "cards": [
            ("Line 15 · Data Residency", "<code>region = \"ap-south-1\"</code><br/>Strict RBI borrower data localization and DPDP Act 2023 compliance in Mumbai."),
            ("Line 35 · SQS Visibility", "<code>visibility_timeout_seconds = 720</code><br/>Raised from 60s to 12 minutes; prevents SQS redelivering messages while 10m calls are live."),
            ("Line 85 · Private RDS", "<code>publicly_accessible = false, storage_encrypted = true</code><br/>KMS encryption at rest, private subnets, security group ingress strictly from ECS."),
            ("Line 213 · Scale-In Drain", "<code>stopTimeout = 120 + Task Protection API</code><br/>Gives draining tasks up to 15 minutes to finish active calls without dropping conversations."),
            ("Lines 263–269 · Trunk Bounds", "<code>min_capacity = 2, max_capacity = 2</code><br/>Removed CPU autoscaling! Trunk hard ceiling is 40 channels; 6 tasks triggers 240 dials & 429 storms.")
        ]
    },
    {
        "id": "scene_06",
        "phase": "Phase 3: Live Verification in Terminal",
        "title": "Regression Suite & Telemetry Dashboard",
        "subtitle": "92/92 Unit & Concurrency Tests · Cryptographic SHA-256 Manifests · Zero Customer Harm",
        "narration": (
            "Now let me prove that these fixes work with zero regressions. Here is our full test suite: "
            "all 92 unit and concurrency tests pass cleanly in under two seconds. "
            "Next, our cryptographic verification. This command checks our saved empirical benchmarks against line-ending-normalized SHA-256 manifests. "
            "Every single number reported in our documentation is mathematically tied to raw simulation runs. "
            "And finally, here is our live operations terminal dashboard running against our SQLite ledger in read-only mode. "
            "Look at our live compliance audit at the bottom: "
            "Calls after 7:00 PM IST: PASSED, zero. "
            "Duplicate dials within 10 minutes: PASSED, zero. "
            "Calls after confirmed PTP: PASSED, zero. "
            "Daily 3-attempt cap: PASSED, zero. "
            "Zero PII in logs: PASSED, zero. "
            "Across 8,000 borrowers, we achieved 100% zero customer harm."
        ),
        "type": "terminal_audit",
        "img_test": ROOT / "assets" / "test_suite_execution.png",
        "img_dash": ROOT / "assets" / "dashboard_live.png",
        "invariants": [
            ("Calls after 19:00 IST", "PASSED (0)", "0 out-of-window attempts"),
            ("Duplicate dials within 10m", "PASSED (0)", "0 duplicate calls placed"),
            ("Calls after confirmed PTP", "PASSED (0)", "0 post-PTP contacts"),
            ("Daily attempt cap violations", "PASSED (0)", "0 borrowers called >3 times"),
            ("Unredacted phone numbers", "PASSED (0)", "0 PII leaks in system logs")
        ]
    },
    {
        "id": "scene_07",
        "phase": "Phase 4: Little's Law Scaling Proof & Sign-Off",
        "title": "Little's Law Mathematical Capacity & Production Restart",
        "subtitle": "Physical Trunk Bound (L = λW) · Ring Timeout Optimization · Conditional Pause Restart",
        "narration": (
            "To conclude, I evaluated the scaling bottleneck using Little's Law: L equals lambda W. "
            "With a 40-channel physical trunk license and an average call holding time of 113.5 seconds, "
            "maximum physical throughput is strictly bounded at lambda equals 40 over 113.5 seconds, "
            "which is approximately 21.15 calls per minute, or roughly 1,269 calls an hour. "
            "Autoscaling ECS tasks from 2 to 6 on a fixed trunk does not create phone lines; it only creates slot contention. "
            "However, we discovered that reducing telephony ring timeout from 37.5 seconds to 20 seconds unlocks an immediate "
            "7.5% free throughput uplift. "
            "My restart recommendation for Lender A is a CONDITIONAL PAUSE gated on four prerequisites: "
            "reconciling the 124 held review cases via our SHA-256 CDR import tool, "
            "verifying multi-task locking on PostgreSQL, "
            "exercising the 120-second graceful drain, and "
            "conducting a live CloudWatch SNS paging drill. "
            "Thank you for watching, and I look forward to your questions!"
        ),
        "type": "math_and_restart",
        "math_items": [
            ("Little's Law Formula", "L = λW → λ = L / W = 40 / 113.48s = 0.3526 calls/sec = 21.15 calls/min (1,269 calls/hr)"),
            ("Autoscaling Fallacy", "Scaling tasks from 2 to 6 attempts 240 concurrent dials on a 40-channel trunk, causing 100% 429 rejection storm."),
            ("Ring Timeout Optimization", "Decreasing ring timeout from 37.5s to 20s saves 17.5s on unanswered calls → +7.5% free throughput uplift without licensing extra channels.")
        ],
        "restart_items": [
            ("1. CDR Reconciliation", "Reconcile 124 held review cases via SHA-256 CSV import tool against carrier logs."),
            ("2. PostgreSQL Multi-Task Ingress", "Verify atomic row version locking across multiple concurrent container tasks."),
            ("3. Scale-In Drain Verification", "Test ECS Task Protection API and 120s stopTimeout under active 10m call load."),
            ("4. CloudWatch Pager Drill", "Trigger synthetic threshold test verifying P0/P1 alerts reach on-call phone in 5m.")
        ]
    }
]


def generate_audio(scene_id: str, text: str) -> Path:
    wav_path = BUILD_DIR / f"{scene_id}.wav"
    ps_script = f"""
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.Rate = 2
$synth.SetOutputToWaveFile("{wav_path.as_posix()}")
$synth.Speak(@'
{text}
'@)
$synth.Dispose()
"""
    ps_file = BUILD_DIR / f"{scene_id}_tts.ps1"
    ps_file.write_text(ps_script, encoding="utf-8")
    subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ps_file)], check=True)
    ps_file.unlink(missing_ok=True)
    return wav_path


def get_audio_duration(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as w:
        frames = w.getnframes()
        rate = w.getframerate()
        return frames / float(rate)


def render_html_slide(scene: dict) -> Path:
    html_path = BUILD_DIR / f"{scene['id']}.html"
    stype = scene["type"]
    body_content = ""

    if stype == "cards_4":
        body_content = '<div class="grid-2">'
        for title, desc in scene["cards"]:
            body_content += f'''
            <div class="card">
                <div class="card-title">{title}</div>
                <div class="card-desc">{desc}</div>
            </div>'''
        body_content += '</div>'
        body_content += '''
        <div class="callout-box" style="margin-top: 24px;">
            <b>The "Nothing Stuck" Fallacy:</b> The original ops team claimed queues were empty. In reality, an unhandled timeout on 2% carrier hangs permanently leaked all 40 concurrency slots in memory, freezing the pacer by 11:00 AM while dual schedulers flooded the queue.
        </div>'''

    elif stype == "code_diff":
        body_content = f'''
        <div class="file-tag">📄 {scene["filename"]}</div>
        <div class="grid-2" style="margin-top: 10px;">
            <div class="code-box">
                <div class="code-header err">{scene["before_label"]}</div>
                <pre class="code-pre">{scene["before_code"]}</pre>
            </div>
            <div class="code-box">
                <div class="code-header pass">{scene["after_label"]}</div>
                <pre class="code-pre">{scene["after_code"]}</pre>
            </div>
        </div>
        <div class="grid-2" style="margin-top: 14px;">'''
        for label, note in scene["highlight_notes"]:
            body_content += f'''
            <div class="mini-note">
                <span class="pill">{label}</span> {note}
            </div>'''
        body_content += '</div>'

    elif stype == "code_double":
        body_content = f'''
        <div class="file-tag">📄 {scene["filename"]}</div>
        <div class="grid-2" style="margin-top: 10px;">
            <div class="code-box">
                <div class="code-header">{scene["block1_title"]}</div>
                <pre class="code-pre">{scene["block1_code"]}</pre>
            </div>
            <div class="code-box">
                <div class="code-header">{scene["block2_title"]}</div>
                <pre class="code-pre">{scene["block2_code"]}</pre>
            </div>
        </div>'''

    elif stype == "code_cards":
        body_content = f'''
        <div class="file-tag">📄 {scene["filename"]}</div>
        <div class="cards-list" style="margin-top: 12px; display: flex; flex-direction: column; gap: 14px;">'''
        for title, desc in scene["cards"]:
            body_content += f'''
            <div class="infra-card">
                <div class="infra-title">{title}</div>
                <div class="infra-desc">{desc}</div>
            </div>'''
        body_content += '</div>'

    elif stype == "terminal_audit":
        img_dash_uri = scene["img_dash"].resolve().as_uri()
        body_content = f'''
        <div class="grid-2" style="align-items: center; gap: 30px;">
            <div style="text-align: center;">
                <img src="{img_dash_uri}" style="width: 100%; border-radius: 10px; border: 1px solid rgba(255,255,255,0.15); box-shadow: 0 10px 30px rgba(0,0,0,0.6);" />
            </div>
            <div>
                <div class="card-title" style="margin-bottom: 12px; font-size: 20px;">🛡️ Automated Regulatory & Invariant Audit</div>
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>Regulatory Invariant</th>
                            <th>Status</th>
                            <th>Audit Evidence</th>
                        </tr>
                    </thead>
                    <tbody>'''
        for inv, status, ev in scene["invariants"]:
            body_content += f'''
                        <tr>
                            <td><b>{inv}</b></td>
                            <td class="status-pass">{status}</td>
                            <td>{ev}</td>
                        </tr>'''
        body_content += f'''
                    </tbody>
                </table>
                <div class="mini-note" style="margin-top: 16px;">
                    <span class="pill">Pytest</span> <b>92/92 passed in 1.48s</b> · <span class="pill">Replay Check</span> Line-ending normalized SHA-256 verified
                </div>
            </div>
        </div>'''

    elif stype == "math_and_restart":
        body_content = '''
        <div class="grid-2" style="gap: 30px;">
            <div class="code-box" style="padding: 20px;">
                <div class="card-title" style="color: #58a6ff; font-size: 20px; margin-bottom: 14px;">📐 Little's Law Scaling Proof (L = λW)</div>'''
        for t, d in scene["math_items"]:
            body_content += f'''
                <div style="margin-bottom: 14px;">
                    <div style="font-weight: 700; color: #ffffff; font-size: 15px; margin-bottom: 4px;">• {t}</div>
                    <div style="font-size: 14px; color: #8b949e; line-height: 1.5;">{d}</div>
                </div>'''
        body_content += '''
            </div>
            <div class="code-box" style="padding: 20px;">
                <div class="card-title" style="color: #3fb950; font-size: 20px; margin-bottom: 14px;">✅ Conditional Pause Restart Prerequisites</div>'''
        for t, d in scene["restart_items"]:
            body_content += f'''
                <div style="margin-bottom: 14px;">
                    <div style="font-weight: 700; color: #ffffff; font-size: 15px; margin-bottom: 4px;">{t}</div>
                    <div style="font-size: 14px; color: #8b949e; line-height: 1.5;">{d}</div>
                </div>'''
        body_content += '''
            </div>
        </div>'''

    html_content = f'''<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1920px;
    height: 1080px;
    background: #090d16;
    color: #e6edf3;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    padding: 50px 70px;
    overflow: hidden;
  }}
  header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid rgba(255, 255, 255, 0.1);
    padding-bottom: 16px;
  }}
  .brand {{ font-size: 18px; font-weight: 700; color: #58a6ff; letter-spacing: 0.5px; }}
  .badge {{ background: rgba(88, 166, 255, 0.15); color: #58a6ff; padding: 6px 14px; border-radius: 12px; font-size: 13px; font-weight: 600; }}
  
  .content {{ flex: 1; display: flex; flex-direction: column; justify-content: center; margin: 20px 0; }}
  .phase-tag {{ font-size: 14px; font-weight: 700; color: #3fb950; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 6px; }}
  h2 {{ font-size: 34px; font-weight: 800; color: #ffffff; margin-bottom: 8px; }}
  .sub {{ font-size: 17px; color: #8b949e; margin-bottom: 20px; }}
  
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }}
  
  .card {{
    background: #121824;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 10px;
    padding: 20px 24px;
    box-shadow: 0 10px 25px rgba(0,0,0,0.3);
  }}
  .card-title {{ font-size: 18px; font-weight: 700; color: #ffffff; margin-bottom: 8px; }}
  .card-desc {{ font-size: 15px; color: #8b949e; line-height: 1.5; }}
  
  .callout-box {{
    background: rgba(248, 81, 73, 0.1);
    border: 1px solid rgba(248, 81, 73, 0.3);
    border-radius: 10px;
    padding: 16px 20px;
    font-size: 15px;
    color: #ff7b72;
    line-height: 1.5;
  }}
  
  .file-tag {{ display: inline-block; background: #1f2937; color: #58a6ff; padding: 4px 12px; border-radius: 6px; font-family: monospace; font-size: 14px; margin-bottom: 6px; }}
  
  .code-box {{
    background: #0d1117;
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 8px;
    overflow: hidden;
  }}
  .code-header {{
    background: #161b22;
    padding: 10px 16px;
    font-size: 14px;
    font-weight: 600;
    color: #c9d1d9;
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  }}
  .code-header.err {{ color: #ff7b72; border-left: 4px solid #f85149; }}
  .code-header.pass {{ color: #3fb950; border-left: 4px solid #2ea043; }}
  .code-pre {{
    padding: 16px;
    font-family: "Consolas", "Courier New", monospace;
    font-size: 14px;
    line-height: 1.6;
    color: #e6edf3;
    white-space: pre-wrap;
  }}
  
  .mini-note {{ background: #161b22; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 12px 16px; font-size: 14px; color: #8b949e; line-height: 1.5; }}
  .pill {{ background: rgba(88, 166, 255, 0.2); color: #58a6ff; font-weight: 700; padding: 2px 8px; border-radius: 4px; font-size: 12px; }}
  
  .infra-card {{
    background: #121824;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    padding: 12px 18px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .infra-title {{ font-size: 16px; font-weight: 700; color: #58a6ff; width: 280px; flex-shrink: 0; }}
  .infra-desc {{ font-size: 14px; color: #8b949e; flex: 1; }}
  .infra-desc code {{ background: #1f2937; color: #7ee787; padding: 2px 6px; border-radius: 4px; font-family: monospace; font-size: 13px; }}

  .audit-table {{ width: 100%; border-collapse: collapse; margin-top: 6px; font-size: 14px; }}
  .audit-table th, .audit-table td {{ padding: 10px 14px; text-align: left; border-bottom: 1px solid rgba(255, 255, 255, 0.08); }}
  .audit-table th {{ background: #161b22; color: #ffffff; font-weight: 600; }}
  .status-pass {{ color: #3fb950; font-weight: 700; }}

  footer {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-top: 1px solid rgba(255, 255, 255, 0.1);
    padding-top: 14px;
    font-size: 13px;
    color: #8b949e;
  }}
</style>
</head>
<body>
  <header>
    <div class="brand">PREDIXION AI · VOIZ CAMPAIGN PACER (INC-2411)</div>
    <div class="badge">Senior Platform Engineering Walkthrough</div>
  </header>

  <div class="content">
    <div class="phase-tag">{scene['phase']}</div>
    <h2>{scene['title']}</h2>
    <div class="sub">{scene['subtitle']}</div>
    {body_content}
  </div>

  <footer>
    <div>Presenter: Navya Rangwani · Founding / Senior Platform Engineer Candidate</div>
    <div>VOIZ Pacer Code Walkthrough & Regulatory Invariants</div>
  </footer>
</body>
</html>'''

    html_path.write_text(html_content, encoding="utf-8")
    return html_path


def render_image(html_path: Path, out_png: Path):
    cmd = [
        CHROME_EXE,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--window-size=1920,1080",
        f"--screenshot={out_png.resolve()}",
        str(html_path.resolve())
    ]
    subprocess.run(cmd, check=True)


def main():
    print("=" * 80)
    print("   GENERATING 5-MINUTE MASTER MP4 VIDEO FOLLOWING EXACT UNIFIED SCRIPT")
    print("=" * 80)

    segments = []
    total_duration = 0.0

    for i, sc in enumerate(SCENES, 1):
        sc_id = sc["id"]
        print(f"\n[Scene {i}/{len(SCENES)}] Processing {sc['title']}...")

        # 1. Generate Audio Narration via Windows TTS
        wav_file = generate_audio(sc_id, sc["narration"])
        dur = get_audio_duration(wav_file)
        total_duration += dur
        print(f"  ✔ Audio synthesized: {dur:.1f}s")

        # 2. Render Slide to 1080p Image via Chrome Headless
        html_file = render_html_slide(sc)
        png_file = BUILD_DIR / f"{sc_id}.png"
        render_image(html_file, png_file)
        print(f"  ✔ 1080p slide rendered: {png_file.name}")

        # 3. Create MP4 segment with ffmpeg
        segment_mp4 = BUILD_DIR / f"{sc_id}.mp4"
        cmd = [
            FFMPEG_EXE,
            "-y",
            "-loop", "1",
            "-i", str(png_file.resolve()),
            "-i", str(wav_file.resolve()),
            "-c:v", "libx264",
            "-tune", "stillimage",
            "-c:a", "aac",
            "-b:a", "192k",
            "-pix_fmt", "yuv420p",
            "-shortest",
            str(segment_mp4.resolve())
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        print(f"  ✔ Segment MP4 created: {segment_mp4.name} ({dur:.1f}s)")
        segments.append(segment_mp4)

    # 4. Concatenate all segments into master MP4
    concat_list = BUILD_DIR / "concat_list.txt"
    with open(concat_list, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg.resolve().as_posix()}'\n")

    output_video = ROOT / "VOIZ_Pacer_Demo_Walkthrough.mp4"
    print("\nConcatenating all segments into master video...")
    concat_cmd = [
        FFMPEG_EXE,
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_list.resolve()),
        "-c", "copy",
        str(output_video.resolve())
    ]
    subprocess.run(concat_cmd, check=True)

    # Copy to brain artifact directory as well
    artifact_dir = Path(r"C:\Users\Navya Rangwani\.gemini\antigravity\brain\be9eb059-184c-4b27-8943-c5df4f235a2d")
    artifact_video = artifact_dir / "VOIZ_Pacer_Demo_Walkthrough.mp4"
    shutil.copy2(output_video, artifact_video)
    print(f"  ✔ Copied to artifact directory: {artifact_video}")

    mins = int(total_duration // 60)
    secs = int(total_duration % 60)
    print("\n" + "=" * 80)
    print(f"   SUCCESS! MASTER VIDEO CREATED: {output_video.name}")
    print(f"   Duration: {mins} minutes {secs} seconds ({total_duration:.1f}s)")
    print(f"   Resolution: 1920x1080 (1080p High-Definition)")
    print(f"   File Size: {output_video.stat().st_size / (1024*1024):.2f} MB")
    print("=" * 80)


if __name__ == "__main__":
    main()
