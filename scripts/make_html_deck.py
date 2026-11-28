"""Build interactive browser presentation deck with full-bleed 1080p slides and script drawer."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build_video"
OUT_HTML = ROOT / "tools" / "presentation.html"
OUT_HTML.parent.mkdir(parents=True, exist_ok=True)

html_content = '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>VOIZ Pacer (INC-2411) — Senior Platform Engineering Walkthrough</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #06090f;
    color: #e6edf3;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    overflow: hidden;
    height: 100vh;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
  }
  .stage {
    position: relative;
    width: 100vw;
    height: 100vh;
    display: flex;
    justify-content: center;
    align-items: center;
    background: #06090f;
  }
  .slide-img {
    max-width: 100vw;
    max-height: 100vh;
    width: auto;
    height: auto;
    aspect-ratio: 16/9;
    object-fit: contain;
    box-shadow: 0 10px 40px rgba(0,0,0,0.8);
  }
  .hud {
    position: fixed;
    bottom: 20px;
    left: 50%;
    transform: translateX(-50%);
    background: rgba(18, 24, 36, 0.85);
    backdrop-filter: blur(12px);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 30px;
    padding: 8px 24px;
    display: flex;
    align-items: center;
    gap: 18px;
    z-index: 100;
    box-shadow: 0 10px 25px rgba(0,0,0,0.5);
    transition: opacity 0.3s;
  }
  .hud button {
    background: #21262d;
    border: 1px solid rgba(255, 255, 255, 0.15);
    color: #ffffff;
    padding: 6px 14px;
    border-radius: 16px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.2s;
  }
  .hud button:hover { background: #30363d; }
  .hud .counter { font-size: 14px; font-weight: 700; color: #58a6ff; min-width: 70px; text-align: center; }
  .hud .key-hint { font-size: 12px; color: #8b949e; }
  
  .script-modal {
    display: none;
    position: fixed;
    top: 20px;
    right: 20px;
    width: 440px;
    max-height: 85vh;
    background: rgba(13, 17, 23, 0.95);
    backdrop-filter: blur(16px);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 12px;
    padding: 20px 24px;
    overflow-y: auto;
    z-index: 200;
    box-shadow: 0 20px 50px rgba(0,0,0,0.8);
    font-size: 14px;
    line-height: 1.6;
    color: #e6edf3;
  }
  .script-title { font-size: 16px; font-weight: 700; color: #58a6ff; margin-bottom: 12px; }
</style>
</head>
<body>

<div class="stage">
  <img id="slideDisplay" class="slide-img" src="" alt="Slide">
</div>

<div class="hud" id="hud">
  <button onclick="prevSlide()">◀ Prev (←)</button>
  <span class="counter" id="slideNum">1 / 7</span>
  <button onclick="nextSlide()">Next (→) ▶</button>
  <button onclick="toggleScript()" id="scriptBtn">🎙️ Teleprompter Script (T)</button>
  <span class="key-hint">Press <b>F11</b> for Fullscreen · <b>Space</b> / <b>Arrows</b> to navigate</span>
</div>

<div class="script-modal" id="scriptBox">
  <div class="script-title" id="scriptTitle">Slide Script</div>
  <div id="scriptText"></div>
</div>

<script>
const slides = [
  {
    num: 1,
    img: "../build_video/scene_01.png",
    title: "Slide 1: Problem Intro & INC-2411 Context",
    script: "Hi everyone, I’m Navya, and this is my platform engineering walkthrough for INC-2411 on Predixion AI’s VOIZ collections pacer.<br><br>On November 24th, our client Lender A hit a SEV-1 production failure across their credit card and personal loan portfolio:<br>• Borrowers were getting duplicate calls within minutes.<br>• Borrowers who had already promised to pay were getting called again.<br>• Calls were going out as late as 19:41 IST — a direct breach of the Reserve Bank of India’s 7:00 PM cutoff rule.<br>• And by 11:00 AM, pacing collapsed to zero calls an hour, followed by over thirty live conversations abruptly dropped at 6:00 PM scale-in.<br><br>The original team claimed nothing was stuck in the queue. But when I investigated, I discovered that an unhandled timeout on 2% carrier hangs leaked every single concurrency slot in memory, while dual uncoordinated schedulers flooded the queue with duplicates.<br><br>Let me walk you through the exact files and lines of code I changed to fix this."
  },
  {
    num: 2,
    img: "../build_video/scene_02.png",
    title: "Slide 2: compliance.py (Lines 9–19)",
    script: "First, in pacer/compliance.py, look at lines 11 through 13.<br><br>The original code used an inclusive check: start.hour <= 19. This literally allowed calls all the way up to 19:59 IST! Line 13 fixes this by strictly enforcing cfg.window_start <= now.astimezone(IST).time() < cfg.window_end, strictly excluding 19:00:00 IST onwards.<br><br>Now look at lines 16 to 19: can_submit. The original code only checked time at enqueue. If a task was delayed in the queue, it dialed late. Line 18 introduces a 5-second pre-dial setup buffer, guaranteeing that no SIP INVITE packet ever leaves the network after 18:59:55 IST, completely eliminating late dials."
  },
  {
    num: 3,
    img: "../build_video/scene_03.png",
    title: "Slide 3: dispatcher.py (Lines 41–50 & 76–87)",
    script: "Next, in pacer/dispatcher.py, here is why the pacer collapsed to zero dials by 11:00 AM.<br><br>Our telephony vendor has a 2% carrier hang rate. In the original code, when a 600-second timeout fired, an unhandled TimeoutError skipped cleanup entirely. Within three hours, all 40 local concurrency slots leaked, completely freezing the pacer.<br><br>Look at line 48: I moved self.slots.release() into an unconditional finally block so slots can never leak in memory.<br><br>Now look at lines 82 to 87:<br>• On line 82, when HTTP 429 occurs, we back off for 60 seconds with zero attempt charge against the borrower's budget, because rate limiting is a carrier bottleneck, not a customer contact.<br>• And on line 86, when a carrier hang times out, we mark it outcome = 'unknown', holding the borrower in review state rather than blindly redialing a phone line that might still be ringing."
  },
  {
    num: 4,
    img: "../build_video/scene_04.png",
    title: "Slide 4: store.py (Lines 171–188 & 269–286)",
    script: "Now in pacer/store.py, look at lines 171 through 188. This fixes the duplicate calls.<br><br>Inside an atomic database transaction on line 171, line 174 verifies that status is pending AND version equals item.version. Line 181 immediately transitions the row to in_progress. If a second worker tries to claim the same borrower, line 174 rejects it immediately. This is our atomic compare-and-swap lock.<br><br>Now scroll down to lines 269 through 286 in finish attempt. Here is our absorbing terminal state protection. Once a borrower confirms Promise to Pay (PTP), line 270 permanently locks their status to done. Any stale completion or callback from an earlier attempt is rejected. PTP can never be overwritten."
  },
  {
    num: 5,
    img: "../build_video/scene_05.png",
    title: "Slide 5: infra/main.tf (Lines 15, 35, 85, 213, 263–269)",
    script: "Turning to cloud infrastructure in infra/main.tf:<br>• Line 15 migrates the region to ap-south-1 (Mumbai) for strict RBI data localization and DPDP Act 2023 compliance.<br>• Line 35 raises SQS visibility timeout from 60 to 720 seconds (12 minutes), so active 10-minute calls never get redelivered as duplicates.<br>• Line 85 makes RDS private, encrypted at rest with KMS, with security group ingress strictly from ECS.<br>• Line 213 sets stopTimeout = 120 combined with the ECS Task Protection API, giving active calls up to 15 minutes to drain safely during deployments or scale-in.<br>• And lines 263 to 269: I pinned ECS task capacity to 2 strictly for High Availability and removed CPU autoscaling. Why? Because the SIP trunk has a hard ceiling of 40 channels. Scaling tasks on a fixed trunk does not license more channels; it only triggers 429 storms."
  },
  {
    num: 6,
    img: "../build_video/scene_06.png",
    title: "Slide 6: Terminal Verification & Invariant Audit",
    script: "Now let me prove that these fixes work with zero regressions.<br><br>First, our full test suite: all 92 unit and concurrency tests pass cleanly in under 2 seconds.<br><br>Second, our cryptographic verification: python tools/replay_evidence.py check. This command checks our saved empirical benchmarks against line-ending-normalized SHA-256 manifests. Every single number reported in our documentation is mathematically tied to raw simulation runs.<br><br>And third, here is our live operations terminal dashboard running against our SQLite ledger in read-only mode (?mode=ro). Look at our live compliance audit at the bottom:<br>• Calls after 19:00 IST: PASSED (0)<br>• Duplicate dials within 10 min: PASSED (0)<br>• Calls after confirmed PTP: PASSED (0)<br>• Daily 3-attempt cap: PASSED (0)<br>• Zero PII in logs: PASSED (0)<br>Across 8,000 borrowers, we achieved 100% zero customer harm."
  },
  {
    num: 7,
    img: "../build_video/scene_07.png",
    title: "Slide 7: Little's Law Scaling Proof & Way Forward",
    script: "To conclude, I evaluated the scaling bottleneck using Little’s Law (L = λW).<br><br>With a 40-channel physical trunk license and an average call holding time of 113.5 seconds, maximum physical throughput is strictly bounded at lambda = 40 / 113.5s ≈ 21.15 calls per minute, or roughly 1,269 calls an hour.<br><br>Autoscaling ECS tasks from 2 to 6 on a fixed trunk does not create phone lines; it only creates slot contention. However, we discovered that reducing telephony ring timeout from 37.5s to 20s unlocks an immediate +7.5% free throughput uplift.<br><br>My restart recommendation for Lender A is a CONDITIONAL PAUSE gated on 4 prerequisites:<br>1. Reconciling the 124 held review cases via our SHA-256 CDR import tool.<br>2. Verifying multi-task locking on PostgreSQL.<br>3. Exercising the 120-second graceful drain.<br>4. Conducting a live CloudWatch SNS paging drill.<br><br>Thank you for watching, and I look forward to your questions!"
  }
];

let idx = 0;
function render() {
  const s = slides[idx];
  document.getElementById("slideDisplay").src = s.img;
  document.getElementById("slideNum").innerText = (idx + 1) + " / " + slides.length;
  document.getElementById("scriptTitle").innerText = s.title;
  document.getElementById("scriptText").innerHTML = s.script;
}

function nextSlide() {
  if (idx < slides.length - 1) { idx++; render(); }
}

function prevSlide() {
  if (idx > 0) { idx--; render(); }
}

function toggleScript() {
  const box = document.getElementById("scriptBox");
  box.style.display = box.style.display === "block" ? "none" : "block";
}

document.addEventListener("keydown", (e) => {
  if (e.key === "ArrowRight" || e.key === " " || e.key === "PageDown") { nextSlide(); }
  else if (e.key === "ArrowLeft" || e.key === "PageUp") { prevSlide(); }
  else if (e.key === "t" || e.key === "T") { toggleScript(); }
});

render();
</script>
</body>
</html>'''

OUT_HTML.write_text(html_content, encoding="utf-8")
print(f"Interactive presentation deck saved to: {OUT_HTML}")
