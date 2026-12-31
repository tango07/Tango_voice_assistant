"""Microphone permission: read it, ask for it, and say what it means.

macOS only lists an app under Privacy & Security > Microphone after that app has asked. A listener that just
opens the microphone gets silence without any prompt if macOS won't prompt for it, so Tango asks explicitly and
shows the answer.
"""
from __future__ import annotations

_NAMES = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized"}


def status() -> str:
    """authorized | denied | restricted | not_determined | unknown (not a Mac / AVFoundation missing)."""
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
        return _NAMES.get(int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)), "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def request(on_result=None) -> bool:
    """Ask macOS for microphone access (shows the system prompt if it is allowed to). Returns False if it could not ask."""
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio

        def handler(granted):
            print(f"[mic-permission] macOS answered: {'allowed' if granted else 'not allowed'}", flush=True)
            if on_result:
                on_result(bool(granted))

        AVCaptureDevice.requestAccessForMediaType_completionHandler_(AVMediaTypeAudio, handler)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[mic-permission] could not ask: {type(e).__name__}: {e}", flush=True)
        return False


def explain(perm: str) -> str:
    """The red warning shown when the microphone has been silent for a while."""
    if perm == "authorized":
        return ("Microphone permission is on, but the input is silent. Open System Settings > Sound > Input, choose your "
                "built-in microphone and check its input volume is up.")
    if perm in ("denied", "restricted"):
        return ("macOS has blocked the microphone for Tango. Click “Allow microphone…”, turn Tango on in the list, "
                "then Stop and Start listening.")
    if perm == "not_determined":
        return "macOS hasn't asked about the microphone yet. Click “Allow microphone…” and choose Allow in the prompt."
    return ("The microphone is silent and I can't read its permission. Click “Allow microphone…” and check "
            "System Settings > Privacy & Security > Microphone.")
