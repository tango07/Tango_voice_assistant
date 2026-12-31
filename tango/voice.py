"""Ears and mouth: mic capture, local Whisper STT, macOS `say` TTS, Whisper-based wake phrase.

Heavy deps (sounddevice, faster-whisper) are imported lazily so the
rest of the app and the tests work without them.

Conversation-friendly pieces (all pure/testable, no audio needed):
  endpoint_silence()  how long a pause means "done talking" (short commands end fast, long thoughts get room)
  looks_unfinished()  "open the" / "and" / trailing comma -> keep listening a moment longer
  is_noise()          Whisper's usual hallucinations on room noise ("you", "thank you for watching")
  SentenceSplitter    turns Claude's streamed text into speakable sentences
  Speaker             speaks sentences as they arrive, can be cut off instantly
  Watcher             lets the user interrupt while Tango talks (by saying "Tango"/"stop", or free talk-over)
  pick_voice()        uses the Enhanced/Premium version of the chosen voice when it is installed
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import threading
import time
from collections import deque

import numpy as np

SR = 16000
FRAME = 1280  # 80 ms

STOP_WORDS = {"stop", "stop it", "stop talking", "cancel", "never mind", "nevermind", "quiet", "be quiet", "enough",
              "okay", "ok", "okay stop", "that's enough", "shut up", "tango stop", "wait", "hold on"}


def model_cached(name: str) -> bool:
    """True if the Whisper model is already on this Mac (so starting up only loads it, no download)."""
    if os.path.isdir(name):
        return True
    hf = os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface"))
    for hub in (os.environ.get("HF_HUB_CACHE"), os.path.join(hf, "hub")):
        snaps = os.path.join(hub or "", f"models--Systran--faster-whisper-{name}", "snapshots")
        if hub and os.path.isdir(snaps) and any(os.scandir(snaps)):
            return True
    return False


# --------------------------------------------------------------------------- text helpers

def norm(text: str) -> str:
    return (text or "").lower().strip(" .!?,;:-")


def endpoint_silence(speech_seconds: float) -> float:
    """Pause (seconds) that ends an utterance. Quick commands finish fast; long, thoughtful speech gets
    more room so a breath mid-sentence does not cut the person off."""
    if speech_seconds < 1.2:
        return 0.65
    if speech_seconds < 4.0:
        return 0.9
    return 1.2


CONTINUERS = {
    "and", "but", "or", "also", "because", "if", "when", "while", "to", "of", "for", "with", "in", "on", "at", "by",
    "from", "into", "the", "a", "an", "my", "your", "his", "her", "their", "our", "is", "are", "was", "be", "can",
    "could", "would", "should", "will", "um", "uh", "i", "i'm", "i'd", "i'll", "what's", "how", "where", "why",
}   # NOT here: words that can end a finished request ("please", "it", "that", "so", "me", "open")


def looks_unfinished(text: str) -> bool:
    """True if the transcript ends mid-thought (Whisper adds a full stop even to half sentences, so look at
    the last word, a trailing comma or an ellipsis)."""
    t = (text or "").strip()
    if not t:
        return False
    if t.endswith((",", "-", "…", "...", ";", ":")):
        return True
    words = re.findall(r"[\w']+", t.lower())
    return bool(words) and words[-1] in CONTINUERS


NOISE_TEXTS = {"you", "thank you", "thanks", "thanks for watching", "thank you for watching", "bye", "boop", "uh", "um",
               "hmm", "mm", "mhm", "huh", "oh", "ah", "the", "so", "music", "applause", "subtitles by the amaraorg community"}


def is_noise(text: str) -> bool:
    """Whisper invents these on room noise. Dropping them keeps junk out of the log, the window and the model."""
    t = norm(re.sub(r"[\[\(][^\]\)]*[\]\)]", "", text or ""))   # [MUSIC], (applause), ...
    return t == "" or t in NOISE_TEXTS


_ABBREV = {"mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e", "approx"}
_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+|\n+")


class SentenceSplitter:
    """Feed it streamed text, get back complete sentences as soon as they are finished."""

    def __init__(self, max_len: int = 180):
        self.buf, self.max_len = "", max_len

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        pos = 0
        while True:
            m = _END.search(self.buf, pos)
            if not m:
                break
            sentence = self.buf[:m.start()].strip()
            last = re.findall(r"[\w.]+", sentence.lower())[-1:] or [""]
            if last[0].rstrip(".") in _ABBREV and not m.group().startswith("\n"):
                pos = m.end()          # "Dr. Smith": not a sentence end
                continue
            if sentence:
                out.append(sentence)
            self.buf, pos = self.buf[m.end():], 0
        if len(self.buf) > self.max_len:           # a very long run-on: break at a comma rather than wait
            cut = max(self.buf.rfind(", ", 0, self.max_len), self.buf.rfind("; ", 0, self.max_len))
            if cut < 40:
                cut = self.buf.rfind(" ", 0, self.max_len)
            if cut > 0:
                out.append(self.buf[:cut + 1].strip())
                self.buf = self.buf[cut + 1:].lstrip()
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


# --------------------------------------------------------------------------- voices

_VOICE_LINE = re.compile(r"^(?P<name>.+?)\s+(?P<loc>[a-z]{2}[_-][A-Za-z0-9]{2,})\s+#")


def parse_voices(listing: str) -> list[tuple[str, str]]:
    out = []
    for line in (listing or "").splitlines():
        m = _VOICE_LINE.match(line.strip())
        if m:
            out.append((m.group("name").strip(), m.group("loc")))
    return out


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def pick_voice(listing: str, preferred: str, explicit: bool = False) -> str | None:
    """Choose the `say` voice. The Premium/Enhanced build of the preferred voice wins when it is installed
    (same character, much more natural). With no preference installed, any English Premium/Enhanced voice.
    None means "use the system default"."""
    voices = parse_voices(listing)
    by_lower = {n.lower(): n for n, _ in voices}
    pref = (preferred or "").strip()
    if pref:
        for tag in ("Premium", "Enhanced"):
            hit = by_lower.get(f"{pref} ({tag})".lower())
            if hit:
                return hit
        hit = by_lower.get(pref.lower())
        if hit:
            return hit
        # Newer macOS lists voices as "Daniel (English (UK))": match the part before the bracket, English first.
        base = [(n, loc) for n, loc in voices if n.split(" (")[0].strip().lower() == pref.lower()]
        for tag in ("(Premium)", "(Enhanced)"):
            hit = next((n for n, _ in base if tag in n), None)
            if hit:
                return hit
        hit = next((n for n, loc in base if loc.lower().startswith("en")), None) or (base[0][0] if base else None)
        if hit:
            return hit
        key = _squash(pref)                     # "Akshay" finds "Akshay’s Voice" (curly quotes, case, spaces)
        if len(key) >= 4:
            hit = next((n for n, _ in voices if _squash(n) == key), None) or \
                  next((n for n, _ in voices if key in _squash(n)), None)
            if hit:
                return hit
    if explicit:
        return None
    english = [n for n, loc in voices if loc.lower().startswith("en")]
    for tag in ("(Premium)", "(Enhanced)"):
        hit = next((n for n in english if tag in n), None)
        if hit:
            return hit
    return None


# --------------------------------------------------------------------------- mouth

class Mouth:
    def __init__(self, voice: str = "Daniel", rate: int = 185, explicit_voice: bool = False):
        self.voice, self.rate, self.explicit = voice, rate, explicit_voice
        self.proc: subprocess.Popen | None = None
        self._resolved: str | None = None
        self._resolved_done = False
        self.personal = None          # PersonalSpeaker when the chosen voice is a macOS Personal Voice

    def resolve_voice(self) -> str | None:
        if not self._resolved_done:
            try:
                listing = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
            except Exception:  # noqa: BLE001
                listing = ""
            self._dump(listing)
            self._resolved = pick_voice(listing, self.voice, self.explicit) if listing else (self.voice or None)
            self._resolved_done = True
            if self.explicit and self.voice and not self._resolved:
                # not a `say` voice: maybe the owner's Personal Voice, which only AVSpeechSynthesizer can use
                from . import personal_voice
                self.personal = personal_voice.load(self.voice)
                if self.personal:
                    return self._resolved
            if self._resolved:
                print(f"[voice] using {self._resolved}", flush=True)
                if "(" not in self._resolved:
                    print(f"[voice] tip: for a more natural voice download '{self._resolved} (Enhanced)' in "
                          "System Settings > Accessibility > Spoken Content > System Voice > Manage Voices.", flush=True)
            else:
                print(f"[voice '{self.voice}' is not installed - using the system default]", flush=True)
                print(f"[voice] tip: download '{self.voice} (Enhanced)' (or any Enhanced/Premium English voice) in System Settings > "
                      "Accessibility > Spoken Content > System Voice > Manage Voices; Tango picks it up on the next start.", flush=True)
        return self._resolved

    @staticmethod
    def _dump(listing: str) -> None:
        """Write the voices macOS offers to logs/voices.txt (so a missing custom voice can be diagnosed)."""
        try:
            d = os.environ.get("TANGO_LOG_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "voices.txt"), "w", encoding="utf-8") as f:
                f.write(listing or "(say -v '?' returned nothing)\n")
        except OSError:
            pass

    def speak(self, text: str, block: bool = True) -> None:
        text = re.sub(r"[*_`#]", "", text).strip()
        if not text:
            return
        self.stop()
        self.resolve_voice()
        if self.personal and not self.personal.failed:
            if self.personal.speak(text, self.rate):
                return
        self.proc = subprocess.Popen(self._cmd(text))
        if block:
            self.proc.wait()

    def _cmd(self, text: str) -> list[str]:
        v = self.resolve_voice()
        return ["say", *(["-v", v] if v else []), "-r", str(self.rate), text]

    def stop(self) -> None:
        if self.personal:
            self.personal.stop()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class Speaker:
    """Speaks sentences one after another on a background thread, so Tango can start talking while
    Claude is still writing the rest of the answer. stop() silences everything at once."""

    def __init__(self, mouth: Mouth):
        self.mouth = mouth
        self.q: queue.Queue = queue.Queue()
        self.splitter = SentenceSplitter()
        self.lock = threading.Lock()
        self.idle = threading.Event()
        self.idle.set()
        self.pending = 0
        self.gen = 0
        self.cancelled = False   # set by stop(); late text from the interrupted turn is dropped
        self.protected = False   # True while Tango asks a question and must not be interrupted
        self.fed = False         # has anything been spoken or queued this turn?
        self.current = ""        # the sentence being spoken right now
        self.recent: deque[str] = deque(maxlen=6)   # the last few sentences, to recognise Tango's own voice in the mic
        self.first_at: float | None = None          # when the first sentence of this turn was queued
        threading.Thread(target=self._work, daemon=True).start()

    # -- queueing
    def _enqueue(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        with self.lock:
            self.pending += 1
            if not self.fed:
                self.first_at = time.time()
            self.fed = True
            self.idle.clear()
            self.q.put((self.gen, text))

    def begin_turn(self) -> None:
        self.cancelled, self.fed = False, False
        self.splitter = SentenceSplitter()

    def feed(self, delta: str) -> None:
        """Streamed text from the model; speaks each sentence as soon as it is complete."""
        if self.cancelled:
            return
        for s in self.splitter.feed(delta):
            self._enqueue(s)

    def flush(self) -> None:
        if self.cancelled:
            self.splitter = SentenceSplitter()
            return
        for s in self.splitter.flush():
            self._enqueue(s)

    def say(self, text: str) -> None:
        """Speak a fixed phrase (always, even right after an interruption)."""
        self.cancelled = False
        self.flush()
        self._enqueue(text)

    def say_blocking(self, text: str) -> None:
        """Speak and wait until it has been said; nothing can interrupt it. For questions Tango needs answered."""
        self.protected = True
        try:
            self.say(text)
            self.wait()
        finally:
            self.protected = False

    def is_own_voice(self, heard: str, phrase: str = "") -> bool:
        """True if `heard` is probably Tango's own speech coming back through the mic: it is saying its own
        name right now, or most of the words match what it has just said."""
        words = re.findall(r"[\w']+", (heard or "").lower())
        if phrase and phrase.lower() in self.current.lower():
            return True                         # "I'm Tango, ..." would otherwise trip the wake word
        spoken = set(re.findall(r"[\w']+", " ".join(self.recent).lower()))
        return len(words) >= 4 and sum(w in spoken for w in words) / len(words) >= 0.7

    # -- state
    @property
    def busy(self) -> bool:
        return not self.idle.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self.idle.wait(timeout)

    def stop(self) -> None:
        with self.lock:
            self.gen += 1
            self.cancelled = True
            self.splitter = SentenceSplitter()
            while True:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    break
            self.pending = 0
            self.idle.set()
        self.mouth.stop()

    def _work(self) -> None:
        while True:
            gen, text = self.q.get()
            if gen == self.gen:
                self.current = text
                self.recent.append(text)
                try:
                    self.mouth.speak(text)
                except Exception as e:  # noqa: BLE001
                    print(f"[speak error] {e}", flush=True)
                self.current = ""
            with self.lock:
                if gen == self.gen:
                    self.pending = max(0, self.pending - 1)
                    if self.pending == 0:
                        self.idle.set()


class Watcher(threading.Thread):
    """Listens while Tango talks so the user can cut in.

    mode "wake": only "Tango ..." or a stop word interrupts. The burst is transcribed while Tango keeps
                 talking, so Tango's own voice (which never starts with its name) cannot cut it off. Works on speakers.
    mode "free": any sustained speech louder than Tango's own echo interrupts at once (headphones only).
    The interrupting text is left in `result` (a bare "Tango" or stop word becomes "stop").
    """

    def __init__(self, speaker: Speaker, ears: "Ears", mode: str = "wake", phrase: str = "tango",
                 factor: float = 2.0, min_level: float = 0.02):
        super().__init__(daemon=True)
        self.speaker, self.ears, self.mode, self.phrase = speaker, ears, mode, phrase
        self.factor, self.min_level = factor, min_level
        self.enabled = True
        self.result: str | None = None
        self._lock = threading.Lock()

    def arm(self) -> None:
        with self._lock:
            self.result = None

    def take(self) -> str | None:
        with self._lock:
            r, self.result = self.result, None
            return r

    def _active(self) -> bool:
        return self.enabled and self.speaker.busy and not self.speaker.protected

    def run(self) -> None:
        while True:
            time.sleep(0.05)
            if self._active():
                try:
                    self.watch_once()
                except Exception as e:  # noqa: BLE001  never let the watcher kill the listener
                    print(f"[interrupt watcher error] {e}", flush=True)
                    time.sleep(1)

    def watch_once(self) -> None:
        import sounddevice as sd

        levels: deque[float] = deque(maxlen=25)
        recent: deque[np.ndarray] = deque(maxlen=6)    # pre-roll so the first word is not lost
        hot = 0
        with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME) as stream:
            while self._active():
                data = stream.read(FRAME)[0][:, 0]
                level = float(np.sqrt(np.mean(data ** 2)))
                recent.append(data)
                trig = max(self.min_level, self.factor * float(np.median(levels))) if len(levels) >= 8 else max(2 * self.min_level, 0.06)
                if level <= trig:
                    hot = 0
                    levels.append(level)
                    continue
                hot += 1
                if hot < 3:                      # ~240 ms sustained: ignore clicks and coughs
                    continue
                hot = 0
                if self.mode == "free":
                    self.speaker.stop()
                    audio = self._capture(stream, list(recent), 0.012, 20.0, 1.0)
                    text = self.ears.transcribe(audio)
                    self._set(text)
                    return
                audio = self._capture(stream, list(recent), 0.012, 3.5, 0.5)   # Tango keeps talking meanwhile
                heard = self.ears.transcribe(audio) if self._active() else ""
                if self.speaker.is_own_voice(heard, self.phrase):
                    levels.clear()                # that was Tango itself (it even says its own name sometimes)
                    continue
                rest = match_wake(heard, self.phrase)
                if rest is not None:
                    self.speaker.stop()
                    self._set(rest or "stop")
                    return
                text = norm(heard)
                if text in STOP_WORDS:
                    self.speaker.stop()
                    self._set("stop")
                    return
                levels.clear()                    # not for us: relearn how loud our own voice is

    def _capture(self, stream, chunks: list, end_threshold: float, max_seconds: float, silence: float) -> np.ndarray:
        chunks, quiet_for, t = list(chunks), 0.0, 0.0
        while t < max_seconds:
            d = stream.read(FRAME)[0][:, 0]
            chunks.append(d)
            t += FRAME / SR
            quiet_for = 0.0 if float(np.sqrt(np.mean(d ** 2))) > end_threshold else quiet_for + FRAME / SR
            if quiet_for >= silence:
                break
        return np.concatenate(chunks)

    def _set(self, text: str) -> None:
        with self._lock:
            self.result = text


# --------------------------------------------------------------------------- ears

class Ears:
    def __init__(self, whisper_model: str = "small.en", prompt: str = ""):
        self.whisper_name = whisper_model
        self.prompt = prompt          # hint for Whisper (the wake word), so "Tango" is not heard as "tengo"
        self._whisper = None
        self._lock = threading.Lock()  # one transcription at a time (the interrupt watcher shares the model)

    # -- capture -------------------------------------------------------
    def record(self, max_seconds: float = 20, silence_seconds: float | None = None,
               start_timeout: float = 6.0, threshold: float = 0.012) -> np.ndarray:
        """Record until the speaker pauses. Returns float32 mono audio at 16 kHz
        (empty array if nobody spoke within start_timeout). silence_seconds=None adapts the pause length."""
        import sounddevice as sd

        debug = bool(os.environ.get("TANGO_DEBUG"))
        chunks: list[np.ndarray] = []
        preroll: list[np.ndarray] = []  # last few quiet frames, so the first syllable isn't clipped
        spoke, quiet_for, t0, noise = False, 0.0, time.time(), []
        peak = 0.0
        with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME) as stream:
            while time.time() - t0 < max_seconds:
                data, _ = stream.read(FRAME)
                data = data[:, 0]
                level = float(np.sqrt(np.mean(data ** 2)))
                peak = max(peak, level)
                if len(noise) < 4:  # first ~0.3s calibrates the room's noise floor
                    noise.append(level)
                    thr = threshold
                else:
                    thr = min(threshold, max(0.004, 3 * float(np.mean(noise))))
                loud = level > thr
                if debug:
                    print(f"\r level={level:.4f} thr={thr:.4f} {'#' * min(40, int(level * 800))}".ljust(70), end="")
                if loud:
                    if not spoke:
                        chunks.extend(preroll)
                    spoke, quiet_for = True, 0.0
                elif spoke:
                    quiet_for += FRAME / SR
                if spoke:
                    chunks.append(data)
                    need = silence_seconds if silence_seconds is not None else endpoint_silence(len(chunks) * FRAME / SR - quiet_for)
                    if quiet_for >= need:
                        break
                else:
                    preroll = (preroll + [data])[-3:]
                    if time.time() - t0 > start_timeout:
                        if peak < 1e-5:
                            print("\n[mic gave pure silence - check System Settings > Privacy & Security > Microphone for your terminal]")
                        elif debug or peak < threshold:
                            print(f"\n[heard nothing above threshold; loudest level {peak:.4f}]")
                        return np.zeros(0, dtype="float32")
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype="float32")

    def warm(self) -> None:
        """Load the Whisper model now (the first time this downloads a few hundred MB)."""
        with self._lock:
            if self._whisper is None:
                from faster_whisper import WhisperModel
                self._whisper = WhisperModel(self.whisper_name, device="cpu", compute_type="int8")

    # -- speech to text --------------------------------------------------
    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < SR * 0.3:
            return ""
        self.warm()
        top = float(np.max(np.abs(audio)))
        if 0 < top < 0.5:  # quiet mics: normalise so Whisper sees a healthy signal
            audio = audio * (0.8 / top)
        with self._lock:
            segs, _ = self._whisper.transcribe(
                audio.astype("float32"), language="en", beam_size=1,
                vad_filter=True, vad_parameters={"min_silence_duration_ms": 400},
                condition_on_previous_text=False, initial_prompt=self.prompt or None,
                no_speech_threshold=0.6)
            kept = []
            for s in segs:
                if getattr(s, "no_speech_prob", 0.0) > 0.6 and getattr(s, "avg_logprob", 0.0) < -1.0:
                    continue          # Whisper itself says this is not speech
                kept.append(s.text.strip())
        text = " ".join(kept).strip()
        return "" if is_noise(text) else text

    def listen(self, **kw) -> str:
        """Record one utterance and transcribe it; if it trails off mid-thought, wait a moment for the rest."""
        audio = self.record(**kw)
        text = self.transcribe(audio)
        if text and looks_unfinished(text):
            more = self.record(max_seconds=8, start_timeout=2.0)
            if more.size:
                audio = np.concatenate([audio, np.zeros(int(SR * 0.3), "float32"), more])
                text = self.transcribe(audio) or text
        return text

    def _tail(self, stream, thr: float, start_timeout: float = 2.0, max_seconds: float = 8.0, on_level=None) -> np.ndarray | None:
        """On an already-open stream, catch the rest of a sentence that trailed off. None if nothing comes."""
        chunks: list[np.ndarray] = []
        spoke, quiet_for, frames = False, 0.0, 0
        while frames * FRAME / SR < max_seconds:
            d = stream.read(FRAME)[0][:, 0]
            frames += 1
            lv = float(np.sqrt(np.mean(d ** 2)))
            if on_level:
                on_level(lv)
            if lv > thr:
                spoke, quiet_for = True, 0.0
                chunks.append(d)
            elif spoke:
                quiet_for += FRAME / SR
                chunks.append(d)
            elif frames * FRAME / SR > start_timeout:
                return None
            if spoke and quiet_for >= endpoint_silence(len(chunks) * FRAME / SR - quiet_for):
                break
        return np.concatenate(chunks) if chunks else None

    # -- wake word -------------------------------------------------------
    def wait_for_wake(self, phrase: str = "tango", max_utterance: float = 10.0, silence_seconds: float | None = None,
                      on_level=None, on_heard=None) -> str:
        """Block until an utterance starts with the wake word ("Tango", "Tango, open Teams", "Hey Tango").

        Whisper transcribes each burst of speech on this Mac; nothing is sent anywhere. Returns whatever
        was said after the wake word ("" if only the word), so "Tango, open Teams" works in one go.
        on_level(rms) is called for every audio frame and on_heard(text) for every transcribed utterance
        (the Tango window shows both). Everything heard is also written to the log.
        """
        import sounddevice as sd

        noise: deque[float] = deque(maxlen=25)
        preroll: deque[np.ndarray] = deque(maxlen=4)

        def rms(x: np.ndarray) -> float:
            return float(np.sqrt(np.mean(x ** 2)))

        try:
            print(f"[mic] input device: {sd.query_devices(kind='input')['name']}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[mic] could not read the input device: {e}", flush=True)

        peak = total = 0.0
        frames, report_at = 0, time.time() + 5

        def stats(level: float, thr: float) -> None:
            nonlocal peak, total, frames, report_at
            peak, total, frames = max(peak, level), total + level, frames + 1
            if time.time() >= report_at:
                print(f"[mic] last 5s: peak={peak:.4f} avg={total / max(frames, 1):.4f} trigger-level={thr:.4f}", flush=True)
                peak = total = 0.0
                frames, report_at = 0, time.time() + 5

        with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME) as stream:
            while True:
                data = stream.read(FRAME)[0][:, 0]
                level = rms(data)
                thr = min(0.012, max(0.004, 3 * float(np.median(noise)))) if len(noise) >= 5 else 0.012
                stats(level, thr)
                if on_level:
                    on_level(level)
                if level <= thr:
                    noise.append(level)
                    preroll.append(data)
                    continue
                chunks, quiet_for, t0 = list(preroll) + [data], 0.0, time.time()
                while time.time() - t0 < max_utterance:
                    d = stream.read(FRAME)[0][:, 0]
                    chunks.append(d)
                    lv = rms(d)
                    if on_level:
                        on_level(lv)
                    quiet_for = 0.0 if lv > thr else quiet_for + FRAME / SR
                    need = silence_seconds if silence_seconds is not None else endpoint_silence(len(chunks) * FRAME / SR - quiet_for)
                    if quiet_for >= need:
                        break
                audio = np.concatenate(chunks)
                preroll.clear()
                if audio.size < SR * 0.3:
                    continue
                heard = self.transcribe(audio)
                rest = match_wake(heard, phrase)
                if rest and looks_unfinished(rest):     # "Tango, open the ..." : give them a moment to finish
                    more = self._tail(stream, thr, on_level=on_level)
                    if more is not None:
                        audio = np.concatenate([audio, np.zeros(int(SR * 0.3), "float32"), more])
                        heard = self.transcribe(audio) or heard
                        rest = match_wake(heard, phrase)
                print(f"[wake] heard: {heard!r}", flush=True)
                if heard and on_heard:
                    on_heard(heard)
                if rest is not None:
                    return rest


GREETINGS = {"hey", "hay", "hi", "hello", "ok", "okay", "yo", "a", "oh"}


def match_wake(text: str, phrase: str = "tango", min_ratio: float = 0.72) -> str | None:
    """If `text` starts with [greeting] + wake phrase (fuzzy, to survive mishearing), return the
    remaining words ("" if none); otherwise None."""
    import difflib

    words = list(re.finditer(r"[\w']+", text or ""))
    i = 1 if words and words[0].group().lower() in GREETINGS else 0
    n = len(phrase.split())
    best_ratio, best_end = 0.0, None
    for k in (n, n + 1):  # n+1 covers a split-up mishearing like "tan go"
        if i + k > len(words):
            continue
        heard = "".join(w.group().lower() for w in words[i:i + k])
        ratio = difflib.SequenceMatcher(None, heard, phrase.replace(" ", "").lower()).ratio()
        if ratio > best_ratio:
            best_ratio, best_end = ratio, words[i + k - 1].end()
    if best_end is not None and best_ratio >= min_ratio:
        return text[best_end:].strip(" ,.!?-:;")
    return None


YES = re.compile(r"\b(yes|yeah|yep|sure|go ahead|do it|confirm|proceed|affirmative|okay|ok)\b", re.I)


def is_yes(text: str) -> bool:
    return bool(YES.search(text or ""))


DISMISSALS = {"thanks", "thank you", "thanks tango", "thank you tango", "that's all", "that is all", "that will be all",
              "that's it", "no", "nope", "no thanks", "no thank you", "nothing", "nothing else", "all good", "i'm good",
              "i am good", "cool", "great", "perfect", "got it", "nice"}


def is_dismissal(text: str) -> bool:
    """A polite end to the conversation: no need to call the model, just go quiet."""
    t = norm(text)
    return t in DISMISSALS or t in STOP_WORDS
