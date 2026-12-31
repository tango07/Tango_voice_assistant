"""Speak with the owner's macOS *Personal Voice* (System Settings > Accessibility > Personal Voice).

`say` cannot use a Personal Voice; only Apple's AVSpeechSynthesizer can, and only after the user allows it
(a macOS prompt, plus the toggle "Allow Apps to Request to Use Your Personal Voice"). This module wraps that
through PyObjC. It is optional: anything that goes wrong returns None/False and Mouth falls back to `say`.

Not testable on Linux; the unit tests drive it with a fake AVFoundation module.
"""
from __future__ import annotations

import re
import threading
import time

AUTHORIZED = 3      # AVSpeechSynthesisPersonalVoiceAuthorizationStatus: 0 not determined, 1 denied, 2 unsupported, 3 authorized
TRAIT_PERSONAL = 2  # AVSpeechSynthesisVoiceTraitIsPersonalVoice
STATUS_NAMES = {0: "not asked yet", 1: "denied", 2: "not supported on this Mac", 3: "authorized"}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _av():
    import AVFoundation
    return AVFoundation


def authorization(av=None, ask: bool = True, timeout: float = 90.0) -> int:
    """Current Personal Voice permission; if undecided and ask=True, shows macOS's prompt and waits for the answer."""
    av = av or _av()
    synth = av.AVSpeechSynthesizer
    status = int(synth.personalVoiceAuthorizationStatus())
    if status == 0 and ask:
        done, got = threading.Event(), []

        def handler(s):
            got.append(int(s))
            done.set()

        synth.requestPersonalVoiceAuthorizationWithCompletionHandler_(handler)
        done.wait(timeout)
        status = got[0] if got else int(synth.personalVoiceAuthorizationStatus())
    return status


def personal_voices(av=None) -> list:
    av = av or _av()
    trait = getattr(av, "AVSpeechSynthesisVoiceTraitIsPersonalVoice", TRAIT_PERSONAL)
    return [v for v in av.AVSpeechSynthesisVoice.speechVoices() if int(v.voiceTraits()) & int(trait)]


def find_voice(name: str, voices: list):
    """The personal voice whose name matches `name` ("Akshay" finds "Akshay's Voice"); a lone personal voice
    is used when the name is empty or "personal"."""
    key = _squash(name)
    if key in ("", "personal", "personalvoice", "mine"):
        return voices[0] if len(voices) == 1 else None
    exact = next((v for v in voices if _squash(str(v.name())) == key), None)
    return exact or next((v for v in voices if key in _squash(str(v.name()))), None)


class PersonalSpeaker:
    """Blocking speak()/stop() on top of AVSpeechSynthesizer, polled (no run loop is needed)."""

    def __init__(self, voice, av=None, log=print):
        self.av = av or _av()
        self.voice, self.log = voice, log
        self.synth = self.av.AVSpeechSynthesizer.alloc().init()
        self._cancel = False
        self.failed = False          # started silently or errored: the caller should fall back to `say`

    def speak(self, text: str, say_rate: int = 185) -> bool:
        """Speak and wait until finished. False if it could not start (use `say` instead)."""
        if self.failed:
            return False
        try:
            u = self.av.AVSpeechUtterance.speechUtteranceWithString_(text)
            u.setVoice_(self.voice)
            u.setRate_(max(0.3, min(0.65, 0.5 * say_rate / 175.0)))
            self._cancel = False
            self.synth.speakUtterance_(u)
            t0 = time.time()
            while not self.synth.isSpeaking():          # give it a moment to begin
                if time.time() - t0 > 2.5:
                    if self._cancel:
                        return True
                    self.failed = True
                    self.log("[voice] the Personal Voice never started speaking - falling back to the system voice", flush=True)
                    return False
                time.sleep(0.03)
            while self.synth.isSpeaking() and not self._cancel and time.time() - t0 < 120:
                time.sleep(0.04)
            return True
        except Exception as e:  # noqa: BLE001
            self.failed = True
            self.log(f"[voice] Personal Voice error: {e} - falling back to the system voice", flush=True)
            return False

    def stop(self) -> None:
        self._cancel = True
        try:
            self.synth.stopSpeakingAtBoundary_(0)       # 0 = immediately
        except Exception:  # noqa: BLE001
            pass


def load(name: str, av=None, log=print):
    """PersonalSpeaker for the voice called `name`, or None (with the reason logged)."""
    try:
        av = av or _av()
    except Exception as e:  # noqa: BLE001
        log(f"[voice] Personal Voice needs PyObjC AVFoundation ({e})", flush=True)
        return None
    try:
        status = authorization(av)
        if status != AUTHORIZED:
            log(f"[voice] Personal Voice permission: {STATUS_NAMES.get(status, status)}. In System Settings > Accessibility > "
                "Personal Voice turn on 'Allow Apps to Request to Use Your Personal Voice', then restart Tango.", flush=True)
            return None
        voices = personal_voices(av)
        log(f"[voice] personal voices on this Mac: {[str(v.name()) for v in voices] or 'none'}", flush=True)
        voice = find_voice(name, voices)
        if voice is None:
            log(f"[voice] no Personal Voice called '{name}' (it must be finished generating in Accessibility > Personal Voice)", flush=True)
            return None
        log(f"[voice] using Personal Voice '{voice.name()}'", flush=True)
        return PersonalSpeaker(voice, av, log)
    except Exception as e:  # noqa: BLE001
        log(f"[voice] could not set up Personal Voice: {e}", flush=True)
        return None
