"""Build PowerPoint Presentation with 1080p slide images and speaker teleprompter notes."""
import shutil
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
blank_layout = prs.slide_layouts[6]

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build_video"

SLIDES_DATA = [
    (
        "Slide 1: Problem Intro & INC-2411 Context",
        "scene_01.png",
        (
            "Hi everyone, I’m Navya, and this is my platform engineering walkthrough for INC-2411 "
            "on Predixion AI’s VOIZ collections pacer.\n\n"
            "On November 24th, our client Lender A hit a SEV-1 production failure across their credit card and personal loan portfolio:\n"
            "• Borrowers were getting duplicate calls within minutes.\n"
            "• Borrowers who had already promised to pay were getting called again.\n"
            "• Calls were going out as late as 19:41 IST — a direct breach of the Reserve Bank of India’s 7:00 PM cutoff rule.\n"
            "• And by 11:00 AM, pacing collapsed to zero calls an hour, followed by over thirty live conversations abruptly dropped at 6:00 PM scale-in.\n\n"
            "The original team claimed nothing was stuck in the queue. But when I investigated, I discovered that an "
            "unhandled timeout on 2% carrier hangs leaked every single concurrency slot in memory, while dual uncoordinated schedulers flooded the queue with duplicates.\n\n"
            "Let me walk you through the exact files and lines of code I changed to fix this."
        )
    ),
    (
        "Slide 2: compliance.py (Lines 9–19)",
        "scene_02.png",
        (
            "First, in pacer/compliance.py, look at lines 11 through 13.\n\n"
            "The original code used an inclusive check: start.hour <= 19. This literally allowed calls all the way up to 19:59 IST! "
            "Line 13 fixes this by strictly enforcing cfg.window_start <= now.astimezone(IST).time() < cfg.window_end, strictly excluding 19:00:00 IST onwards.\n\n"
            "Now look at lines 16 to 19: can_submit. The original code only checked time at enqueue. If a task was delayed in the queue, it dialed late. "
            "Line 18 introduces a 5-second pre-dial setup buffer, guaranteeing that no SIP INVITE packet ever leaves the network after 18:59:55 IST, completely eliminating late dials."
        )
    ),
    (
        "Slide 3: dispatcher.py (Lines 41–50 & 76–87)",
        "scene_03.png",
        (
            "Next, in pacer/dispatcher.py, here is why the pacer collapsed to zero dials by 11:00 AM.\n\n"
            "Our telephony vendor has a 2% carrier hang rate. In the original code, when a 600-second timeout fired, an unhandled TimeoutError skipped cleanup entirely. "
            "Within three hours, all 40 local concurrency slots leaked, completely freezing the pacer.\n\n"
            "Look at line 48: I moved self.slots.release() into an unconditional finally block so slots can never leak in memory.\n\n"
            "Now look at lines 82 to 87:\n"
            "• On line 82, when HTTP 429 occurs, we back off for 60 seconds with zero attempt charge against the borrower's budget, because rate limiting is a carrier bottleneck, not a customer contact.\n"
            "• And on line 86, when a carrier hang times out, we mark it outcome = 'unknown', holding the borrower in review state rather than blindly redialing a phone line that might still be ringing."
        )
    ),
    (
        "Slide 4: store.py (Lines 171–188 & 269–286)",
        "scene_04.png",
        (
            "Now in pacer/store.py, look at lines 171 through 188. This fixes the duplicate calls.\n\n"
            "Inside an atomic database transaction on line 171, line 174 verifies that status is pending AND version equals item.version. "
            "Line 181 immediately transitions the row to in_progress. If a second worker tries to claim the same borrower, line 174 rejects it immediately. "
            "This is our atomic compare-and-swap lock.\n\n"
            "Now scroll down to lines 269 through 286 in finish attempt. Here is our absorbing terminal state protection. "
            "Once a borrower confirms Promise to Pay (PTP), line 270 permanently locks their status to done. "
            "Any stale completion or callback from an earlier attempt is rejected. PTP can never be overwritten."
        )
    ),
    (
        "Slide 5: infra/main.tf (Lines 15, 35, 85, 213, 263–269)",
        "scene_05.png",
        (
            "Turning to cloud infrastructure in infra/main.tf:\n"
            "• Line 15 migrates the region to ap-south-1 (Mumbai) for strict RBI data localization and DPDP Act 2023 compliance.\n"
            "• Line 35 raises SQS visibility timeout from 60 to 720 seconds (12 minutes), so active 10-minute calls never get redelivered as duplicates.\n"
            "• Line 85 makes RDS private, encrypted at rest with KMS, with security group ingress strictly from ECS.\n"
            "• Line 213 sets stopTimeout = 120 combined with the ECS Task Protection API, giving active calls up to 15 minutes to drain safely during deployments or scale-in.\n"
            "• And lines 263 to 269: I pinned ECS task capacity to 2 strictly for High Availability and removed CPU autoscaling. Why? Because the SIP trunk has a hard ceiling of 40 channels. Scaling tasks on a fixed trunk does not license more channels; it only triggers 429 storms."
        )
    ),
    (
        "Slide 6: Terminal Verification & Invariant Audit",
        "scene_06.png",
        (
            "Now let me prove that these fixes work with zero regressions.\n\n"
            "First, our full test suite: all 92 unit and concurrency tests pass cleanly in under 2 seconds.\n\n"
            "Second, our cryptographic verification: python tools/replay_evidence.py check. This command checks our saved empirical benchmarks against line-ending-normalized SHA-256 manifests. Every single number reported in our documentation is mathematically tied to raw simulation runs.\n\n"
            "And third, here is our live operations terminal dashboard running against our SQLite ledger in read-only mode (?mode=ro). Look at our live compliance audit at the bottom:\n"
            "• Calls after 19:00 IST: PASSED (0)\n"
            "• Duplicate dials within 10 min: PASSED (0)\n"
            "• Calls after confirmed PTP: PASSED (0)\n"
            "• Daily 3-attempt cap: PASSED (0)\n"
            "• Zero PII in logs: PASSED (0)\n"
            "Across 8,000 borrowers, we achieved 100% zero customer harm."
        )
    ),
    (
        "Slide 7: Little's Law Scaling Proof & Way Forward",
        "scene_07.png",
        (
            "To conclude, I evaluated the scaling bottleneck using Little’s Law (L = λW).\n\n"
            "With a 40-channel physical trunk license and an average call holding time of 113.5 seconds, maximum physical throughput is strictly bounded at lambda = 40 / 113.5s ≈ 21.15 calls per minute, or roughly 1,269 calls an hour.\n\n"
            "Autoscaling ECS tasks from 2 to 6 on a fixed trunk does not create phone lines; it only creates slot contention. However, we discovered that reducing telephony ring timeout from 37.5s to 20s unlocks an immediate +7.5% free throughput uplift.\n\n"
            "My restart recommendation for Lender A is a CONDITIONAL PAUSE gated on 4 prerequisites:\n"
            "1. Reconciling the 124 held review cases via our SHA-256 CDR import tool.\n"
            "2. Verifying multi-task locking on PostgreSQL.\n"
            "3. Exercising the 120-second graceful drain.\n"
            "4. Conducting a live CloudWatch SNS paging drill.\n\n"
            "Thank you for watching, and I look forward to your questions!"
        )
    ),
]

for title, img_name, notes in SLIDES_DATA:
    img_path = BUILD_DIR / img_name
    slide = prs.slides.add_slide(blank_layout)
    slide.shapes.add_picture(str(img_path), Inches(0), Inches(0), width=Inches(13.333), height=Inches(7.5))
    notes_slide = slide.notes_slide
    text_frame = notes_slide.notes_text_frame
    text_frame.text = f"=== {title} ===\n\n" + notes

out_pptx = ROOT / "VOIZ_Pacer_INC-2411_Presentation.pptx"
prs.save(str(out_pptx))
print(f"SUCCESS: Saved PPTX to {out_pptx} ({out_pptx.stat().st_size / (1024*1024):.2f} MB)")

artifact_dir = Path(r"C:\Users\Navya Rangwani\.gemini\antigravity\brain\be9eb059-184c-4b27-8943-c5df4f235a2d")
artifact_pptx = artifact_dir / "VOIZ_Pacer_INC-2411_Presentation.pptx"
shutil.copy2(out_pptx, artifact_pptx)
print(f"SUCCESS: Copied PPTX to artifact dir: {artifact_pptx}")
