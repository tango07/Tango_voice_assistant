"""`python -m tango --doctor`: step-by-step check of speakers, mic and speech recognition."""
from __future__ import annotations

import subprocess

import numpy as np

from .config import Config
from .voice import SR, Ears, Mouth


def main() -> None:
    cfg = Config()
    print("=== 1. Speaker / voice ===")
    voices = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
    print(f"Configured voice: {cfg.say_voice} ->", "installed" if cfg.say_voice in voices else "NOT installed (will use system default)")
    Mouth(cfg.say_voice, cfg.say_rate).speak("Speaker test. If you can hear this, output is working.")
    input("Did you hear it? (Enter to continue; Ctrl-C to stop and check volume/output device) ")

    print("\n=== 2. Microphone ===")
    try:
        import sounddevice as sd
    except Exception as e:  # noqa: BLE001
        print(f"sounddevice failed to load: {e}\nFix: brew install portaudio && pip install --force-reinstall sounddevice")
        return
    print(sd.query_devices())
    dev = sd.query_devices(kind="input")
    print(f"\nDefault input: {dev['name']}")
    input("Press Enter, then say a sentence for 4 seconds... ")
    audio = sd.rec(int(4 * SR), samplerate=SR, channels=1, dtype="float32")
    sd.wait()
    audio = audio[:, 0]
    rms, peak = float(np.sqrt(np.mean(audio ** 2))), float(np.max(np.abs(audio)))
    print(f"Average level {rms:.4f}, peak {peak:.4f}")
    if peak < 1e-5:
        print("-> PURE SILENCE. macOS is blocking the mic. Open System Settings > Privacy & Security > Microphone and "
              "enable your terminal app (Terminal / iTerm / VS Code), then quit and reopen the terminal.")
        return
    if peak < 0.02:
        print("-> Very quiet. Raise the input volume in System Settings > Sound > Input, or pick another input device.")
    else:
        print("-> Mic level looks fine.")

    print("\n=== 3. Screen + keyboard control (needed for 'read my Teams messages') ===")
    from . import tools
    shot = tools.screenshot()
    print(shot["text"])
    if "image" in shot:
        subprocess.run(["open", shot["image"]])
        print("Opened the screenshot. It must show your real windows. If it shows only the desktop wallpaper, enable your "
              "terminal under System Settings > Privacy & Security > Screen & System Audio Recording, then reopen it.")
    print("Accessibility (clicks/keys): enable your terminal under Privacy & Security > Accessibility. First use will prompt.")

    print("\n=== 4. Speech recognition (first run downloads the Whisper model, ~150 MB) ===")
    text = Ears(cfg.whisper_model).transcribe(audio)
    print(f"Whisper heard: {text!r}")
    if not text:
        print("-> Nothing recognised. Speak closer/louder, or try: export TANGO_WHISPER=small.en")
    else:
        print("-> All good. Try: TANGO_DEBUG=1 python -m tango --voice  to watch the live level meter.")


if __name__ == "__main__":
    main()
