import subprocess
from pathlib import Path

ps_code = """
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.Rate = 0
$synth.SetOutputToWaveFile("test_audio.wav")
$synth.Speak("This is a test of speech synthesis for VOIZ Pacer video.")
$synth.Dispose()
"""

Path("run_tts.ps1").write_text(ps_code, encoding="utf-8")
res = subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File", "run_tts.ps1"], capture_output=True, text=True)
print("Exit code:", res.returncode)
wav_path = Path("test_audio.wav")
print("WAV exists:", wav_path.exists(), "Size:", wav_path.stat().st_size if wav_path.exists() else 0)
Path("run_tts.ps1").unlink(missing_ok=True)
wav_path.unlink(missing_ok=True)
