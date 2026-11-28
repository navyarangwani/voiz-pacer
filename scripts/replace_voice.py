"""Voice Replacement Tool for VOIZ Pacer Demo Video.

Supports two modes:
1. Mode A (Recommended - Scene by Scene):
   Place your voice clips into `my_voice/` as:
     my_voice/scene_01.m4a (or .mp3, .wav)
     my_voice/scene_02.m4a
     ...
     my_voice/scene_07.m4a
   The script automatically adjusts each slide's visual duration to match YOUR exact speaking speed!

2. Mode B (Full Track):
   Place your single recording as:
     my_voice/full_recording.m4a (or .mp3, .wav)
   Replaces the audio track directly onto the master video.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path
import imageio_ffmpeg

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build_video"
VOICE_DIR = ROOT / "my_voice"
VOICE_DIR.mkdir(parents=True, exist_ok=True)
FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()

SCENE_IDS = [f"scene_{i:02d}" for i in range(1, 8)]


def find_audio_file(base_name: str) -> Path | None:
    for ext in [".m4a", ".mp3", ".wav", ".aac", ".ogg", ".wma"]:
        p = VOICE_DIR / f"{base_name}{ext}"
        if p.exists():
            return p
    return None


def replace_scene_by_scene():
    print("=" * 80)
    print("   RE-RENDERING VIDEO WITH YOUR SCENE-BY-SCENE VOICE RECORDINGS")
    print("=" * 80)

    missing = []
    found_audio = {}
    for sid in SCENE_IDS:
        f = find_audio_file(sid)
        if f:
            found_audio[sid] = f
        else:
            missing.append(sid)

    if missing:
        print(f"Error: Missing audio clips in '{VOICE_DIR}': {missing}")
        print("Please record and save audio files named:")
        for sid in missing:
            print(f"  - my_voice/{sid}.m4a (or .mp3, .wav)")
        return False

    segments = []
    for sid in SCENE_IDS:
        audio_file = found_audio[sid]
        png_file = BUILD_DIR / f"{sid}.png"
        if not png_file.exists():
            print(f"Error: {png_file} missing. Run generate_video.py first to create slides.")
            return False

        out_seg = BUILD_DIR / f"{sid}_custom.mp4"
        print(f"Encoding {sid} with your audio: {audio_file.name}...")

        cmd = [
            FFMPEG_EXE,
            "-y",
            "-loop", "1",
            "-i", str(png_file.resolve()),
            "-i", str(audio_file.resolve()),
            "-c:v", "libx264",
            "-tune", "stillimage",
            "-c:a", "aac",
            "-b:a", "192k",
            "-pix_fmt", "yuv420p",
            "-shortest",
            str(out_seg.resolve())
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        segments.append(out_seg)

    concat_list = BUILD_DIR / "concat_custom_list.txt"
    with open(concat_list, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg.resolve().as_posix()}'\n")

    out_video = ROOT / "VOIZ_Pacer_With_My_Voice.mp4"
    print("\nConcatenating segments into final video...")
    concat_cmd = [
        FFMPEG_EXE,
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_list.resolve()),
        "-c", "copy",
        str(out_video.resolve())
    ]
    subprocess.run(concat_cmd, check=True)

    print("\n" + "=" * 80)
    print(f"   SUCCESS! YOUR CUSTOM VIDEO IS READY: {out_video.name}")
    print(f"   Path: {out_video}")
    print("=" * 80)
    return True


def replace_full_track(audio_path: Path):
    print("=" * 80)
    print(f"   REPLACING AUDIO TRACK WITH: {audio_path.name}")
    print("=" * 80)

    base_video = ROOT / "VOIZ_Pacer_Demo_Walkthrough.mp4"
    if not base_video.exists():
        print("Error: Master video not found.")
        return False

    out_video = ROOT / "VOIZ_Pacer_With_My_Voice.mp4"
    cmd = [
        FFMPEG_EXE,
        "-y",
        "-i", str(base_video.resolve()),
        "-i", str(audio_path.resolve()),
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-shortest",
        str(out_video.resolve())
    ]
    subprocess.run(cmd, check=True)

    print("\n" + "=" * 80)
    print(f"   SUCCESS! YOUR CUSTOM VIDEO IS READY: {out_video.name}")
    print(f"   Path: {out_video}")
    print("=" * 80)
    return True


def main():
    # Check for single full recording first
    for name in ["full_recording", "my_voice", "voice"]:
        f = find_audio_file(name)
        if f:
            replace_full_track(f)
            return

    # Check for scene-by-scene recordings
    success = replace_scene_by_scene()
    if not success:
        print("\nHow to use:")
        print(f"1. Open '{VOICE_DIR.resolve()}'")
        print("2. Drop your voice recording as:")
        print("   EITHER 'full_recording.m4a' (or .mp3)")
        print("   OR 7 files: 'scene_01.m4a' to 'scene_07.m4a'")
        print("3. Run: python scripts/replace_voice.py")


if __name__ == "__main__":
    main()
