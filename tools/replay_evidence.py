"""Capture or verify the exact simulator inputs used by REPORT.md."""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
SCENARIOS = {"7": ["--seed", "7"], "42": ["--seed", "42"],
             "19-stress": ["--seed", "19", "--replicas", "3", "--hang-rate", "0.05"],
             "7-nohang": ["--seed", "7", "--hang-rate", "0"]}
METRICS = {"Starts": "dials_placed", "PTP": "ptp_borrowers", "429": "vendor_429s",
           "Duplicates": "dup_dials_within_10min", "After PTP": "dials_after_ptp",
           "Outside hours": "out_of_window_dials", "Over cap": "borrowers_over_attempt_cap",
           "Overcharged borrowers": "attempts_burned_without_dial",
           "Phone log lines": "log_lines_with_phone_numbers"}


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def sources(root, required=None):
    if required is not None:
        return {p: digest(root / p) for p in required if (root / p).exists()}
    return {p.relative_to(root).as_posix(): digest(p) for folder in ("pacer", "sim")
            for p in sorted((root / folder).glob("*.py"))}


def capture(root, label):
    root = root.resolve()
    manifest = {"source_sha256": sources(root), "python": platform.python_version(),
                "platform": platform.platform(), "runs": {}}
    rev = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                         capture_output=True, text=True)
    manifest["base_commit"] = rev.stdout.strip() if rev.returncode == 0 else None
    scenarios = SCENARIOS
    if label == "capacity":
        scenarios = {f"{c}-{w}": ["--seed", "53", "--concurrency", str(c), "--workers", str(w)]
                     for c, w in ((20, 20), (40, 40), (40, 80), (80, 80))}
    with tempfile.TemporaryDirectory() as temp:
        for case, flags in scenarios.items():
            filename = f"{label}-{case}.json"
            cmd = ["-m", "sim.run_campaign", *flags, "--log", str(Path(temp) / "pacer.log"),
                   "--json", str(OUT / filename)]
            subprocess.run([sys.executable, *cmd], cwd=root, check=True)
            manifest["runs"][case] = {"argv": ["python", *cmd[:cmd.index("--log")],
                "--log", "<temporary-log>", "--json", f"out/{filename}"],
                "file": filename, "sha256": digest(OUT / filename)}
    (OUT / f"{label}-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def report(check):
    rows = ["| Scenario | Revision | " + " | ".join(METRICS) + " | Review |",
            "|" + "---|" * (len(METRICS) + 3)]
    for case in SCENARIOS:
        for label in ("before", "after"):
            manifest = json.loads((OUT / f"{label}-manifest.json").read_text())
            if label == "after" and manifest["source_sha256"] != sources(ROOT, manifest["source_sha256"]):
                raise ValueError("Current runtime differs from recorded replay inputs")
            run = manifest["runs"][case]
            path = OUT / run["file"]
            if digest(path) != run["sha256"]:
                raise ValueError(f"Changed replay artifact: {path.name}")
            data = json.loads(path.read_text())
            values = [case, label, *(str(data[k]) for k in METRICS.values()),
                      str(data["status_counts"].get("review", 0))]
            rows.append("| " + " | ".join(values) + " |")
    path = ROOT / "REPORT.md"
    original = path.read_text(encoding="utf-8")
    start, end = "<!-- replay:start -->", "<!-- replay:end -->"
    head, section = original.split(start)
    _, tail = section.split(end)
    revised = head + start + "\n\n" + "\n".join(rows) + "\n\n" + end + tail
    capacity = json.loads((OUT / "capacity-manifest.json").read_text())
    if capacity["source_sha256"] != sources(ROOT, capacity["source_sha256"]):
        raise ValueError("Capacity sweep used different runtime inputs")
    capacity_rows = ["| Channels / workers | Starts | Vendor 429s |", "|---:|---:|---:|"]
    for count, run in capacity["runs"].items():
        path_to_run = OUT / run["file"]
        if digest(path_to_run) != run["sha256"]:
            raise ValueError("Changed capacity artifact")
        result = json.loads(path_to_run.read_text())
        capacity_rows.append(f"| {count.replace('-', ' / ')} | {result['dials_placed']} | {result['vendor_429s']} |")
    a, b = "<!-- capacity:start -->", "<!-- capacity:end -->"
    head, section = revised.split(a)
    _, tail = section.split(b)
    revised = head + a + "\n\n" + "\n".join(capacity_rows) + "\n\n" + b + tail
    if check and original != revised:
        raise ValueError("REPORT.md differs from saved evidence")
    if not check:
        path.write_text(revised, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["before", "after", "capacity", "render", "check"])
    parser.add_argument("--original", type=Path)
    args = parser.parse_args()
    if args.action == "before" and not args.original:
        parser.error("--original must point to an extracted original assessment")
    if args.action in ("before", "after", "capacity"):
        capture(args.original if args.action == "before" else ROOT, args.action)
    else:
        report(args.action == "check")
