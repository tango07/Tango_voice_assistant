"""Conversation smoothness: streaming speech, follow-ups, interruption, pauses, voices. No audio hardware needed."""
import sys
import threading
import time
import types

import numpy as np
import pytest

from tango import tools as T
from tango import voice
from tango.agent import Agent
from tango.config import Config
from tango.voice import (SentenceSplitter, Speaker, Watcher, endpoint_silence, is_dismissal, is_noise,
                         looks_unfinished, parse_voices, pick_voice)


def block(type_, **kw):
    return types.SimpleNamespace(type=type_, **kw)


def resp(blocks, stop):
    return types.SimpleNamespace(content=blocks, stop_reason=stop)


# ---------------------------------------------------------------- pauses and unfinished sentences

def test_endpoint_silence_adapts():
    assert endpoint_silence(0.5) < endpoint_silence(2.0) < endpoint_silence(6.0)


@pytest.mark.parametrize("text", ["open the", "Tango, open the.", "and", "I want to,", "set a timer for...", "what time is"])
def test_unfinished(text):
    assert looks_unfinished(text)


@pytest.mark.parametrize("text", ["", "open Teams", "what time is it?", "turn the volume down", "play some music."])
def test_finished(text):
    assert not looks_unfinished(text)


@pytest.mark.parametrize("text", ["", "you", "Thank you.", "Thanks for watching!", "[MUSIC]", "(applause)", "Boop"])
def test_whisper_hallucinations_dropped(text):
    assert is_noise(text)


def test_real_speech_is_not_noise():
    assert not is_noise("Open Teams") and not is_noise("What's the weather")


def test_dismissals():
    assert is_dismissal("Thanks!") and is_dismissal("that's all") and is_dismissal("stop") and not is_dismissal("what about tomorrow")


# ---------------------------------------------------------------- sentence splitting

def test_splitter_speaks_sentences_as_they_complete():
    s = SentenceSplitter()
    out = []
    for d in ["Sure thing. It is ", "half past three", " and sunny! Anything ", "else?"]:
        out += s.feed(d)
    assert out == ["Sure thing.", "It is half past three and sunny!"]
    assert s.flush() == ["Anything else?"]


def test_splitter_keeps_abbreviations_and_decimals():
    s = SentenceSplitter()
    got = s.feed("Dr. Smith owes 3.5 dollars. Next") + s.flush()
    assert got == ["Dr. Smith owes 3.5 dollars.", "Next"]


def test_splitter_newline_flushes_a_round():
    s = SentenceSplitter()
    assert s.feed("One moment\n") == ["One moment"]


def test_splitter_breaks_long_run_ons():
    s = SentenceSplitter(max_len=80)
    got = s.feed("this is a very long sentence with no full stop, " + "and it just keeps going on and on and on without a pause")
    assert got and got[0].endswith(",") and len(got[0]) < 80


# ---------------------------------------------------------------- streaming agent

class FakeStream:
    def __init__(self, response, chunks):
        self.response, self.chunks = response, chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        return iter(self.chunks)

    def get_final_message(self):
        return self.response


class StreamClient:
    def __init__(self, rounds):
        self.rounds, self.messages = list(rounds), self

    def stream(self, **kw):
        r, chunks = self.rounds.pop(0)
        return FakeStream(r, chunks)


def agent_for(client, tools=None):
    return Agent(client, tools or T.default_tools(), lambda p: True, Config(api_key="x"))


def test_agent_streams_text_and_marks_round_ends(monkeypatch):
    monkeypatch.setattr(T, "run", lambda *a, **k: "")
    client = StreamClient([
        (resp([block("text", text="One moment."), block("tool_use", id="1", name="open_app", input={"name": "Safari"})], "tool_use"),
         ["One mo", "ment."]),
        (resp([block("text", text="Safari is open.")], "end_turn"), ["Safari ", "is open."]),
    ])
    got, tools = [], []
    reply = agent_for(client).ask("open safari", on_text=got.append, on_tool=tools.append)
    assert reply == "Safari is open." and tools == [["open_app"]]
    assert "".join(got) == "One moment.\nSafari is open.\n"


def test_agent_without_stream_still_feeds_on_text():
    class Plain:
        def __init__(self):
            self.messages = self

        def create(self, **kw):
            return resp([block("text", text="Hello there.")], "end_turn")

    got = []
    assert agent_for(Plain()).ask("hi", on_text=got.append) == "Hello there."
    assert "".join(got) == "Hello there.\n"


def test_failed_turn_leaves_no_half_finished_history():
    class Boom:
        def __init__(self):
            self.messages = self

        def create(self, **kw):
            raise RuntimeError("network down")

    a = agent_for(Boom())
    a.messages = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": [block("text", text="ok")]}]
    with pytest.raises(RuntimeError):
        a.ask("hi")
    assert len(a.messages) == 2


def test_should_stop_ends_the_turn_between_rounds(monkeypatch):
    monkeypatch.setattr(T, "run", lambda *a, **k: "")
    loop = resp([block("tool_use", id="1", name="get_time", input={})], "tool_use")
    client = StreamClient([(loop, []), (loop, []), (loop, [])])
    a = agent_for(client)
    a.ask("x", on_text=lambda d: None, should_stop=lambda: True)
    assert len(client.rounds) == 2            # only one round ran
    assert a.messages[-1]["role"] == "user"    # tool_result already recorded: history stays valid


# ---------------------------------------------------------------- speaker

class FakeMouth:
    def __init__(self, delay=0.05):
        self.spoken, self.delay, self.stopped = [], delay, 0
        self._stop = threading.Event()

    def speak(self, text):
        self._stop.clear()
        self.spoken.append(text)
        self._stop.wait(self.delay)

    def stop(self):
        self.stopped += 1
        self._stop.set()


def test_speaker_speaks_in_order_and_goes_idle():
    m = FakeMouth(0.02)
    sp = Speaker(m)
    sp.begin_turn()
    for d in ["Hello there. How are", " you today? Fine."]:
        sp.feed(d)
    sp.flush()
    assert sp.wait(3) and m.spoken == ["Hello there.", "How are you today?", "Fine."]
    assert sp.fed


def test_speaker_stop_drops_queue_and_late_text():
    m = FakeMouth(0.5)
    sp = Speaker(m)
    sp.begin_turn()
    sp.feed("First sentence. Second sentence. Third sentence. ")
    time.sleep(0.1)
    sp.stop()
    sp.feed("Late text from the interrupted turn. ")      # the model is still streaming: must stay silent
    sp.flush()
    assert sp.wait(1) and not sp.busy
    time.sleep(0.2)
    assert m.spoken == ["First sentence."]
    sp.say("Yes?")                                         # a fixed phrase works again straight after
    assert sp.wait(2) and m.spoken[-1] == "Yes?"


def test_say_blocking_is_protected_from_interruption():
    m = FakeMouth(0.1)
    sp = Speaker(m)
    seen = []
    t = threading.Thread(target=sp.say_blocking, args=("Shall I send it?",))
    t.start()
    time.sleep(0.03)
    seen.append(sp.protected)
    t.join(2)
    assert seen == [True] and not sp.protected and m.spoken == ["Shall I send it?"]


# ---------------------------------------------------------------- interruption watcher

def mic_rig(monkeypatch, levels):
    st = {"i": 0}

    class Stream:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass

        def read(self, n):
            lv = levels[min(st["i"], len(levels) - 1)]
            st["i"] += 1
            return np.full((n, 1), lv, "float32"), False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=Stream))
    return st


class FakeSpeaker:
    def __init__(self, busy_frames=10_000):
        self.protected, self.stopped, self._left = False, 0, busy_frames

    @property
    def busy(self):
        self._left -= 1
        return self._left > 0 and not self.stopped

    def stop(self):
        self.stopped += 1

    def is_own_voice(self, heard, phrase=""):
        return False


class FakeEars:
    def __init__(self, text):
        self.text = text

    def transcribe(self, audio):
        return self.text


ECHO, USER, QUIET = 0.03, 0.25, 0.001


@pytest.mark.parametrize("said,expected", [("Tango, stop", "stop"), ("Hey Tango", "stop"), ("tango what time is it", "what time is it"), ("stop", "stop")])
def test_wake_mode_interrupts_on_name_or_stop_word(monkeypatch, said, expected):
    mic_rig(monkeypatch, [ECHO] * 12 + [USER] * 6 + [QUIET] * 30)
    sp = FakeSpeaker()
    w = Watcher(sp, FakeEars(said), "wake", "tango")
    w.watch_once()
    assert sp.stopped == 1 and w.take() == expected


def test_wake_mode_ignores_tangos_own_voice_and_chatter(monkeypatch):
    mic_rig(monkeypatch, [ECHO] * 12 + [USER] * 6 + [QUIET] * 30)
    sp = FakeSpeaker(busy_frames=80)
    w = Watcher(sp, FakeEars("It is half past three and sunny"), "wake", "tango")
    w.watch_once()
    assert sp.stopped == 0 and w.take() is None


def test_free_mode_stops_immediately_and_returns_text(monkeypatch):
    mic_rig(monkeypatch, [ECHO] * 12 + [USER] * 6 + [QUIET] * 30)
    sp = FakeSpeaker()
    w = Watcher(sp, FakeEars("actually make it louder"), "free")
    w.watch_once()
    assert sp.stopped == 1 and w.take() == "actually make it louder"


def test_steady_echo_or_a_cough_never_interrupt(monkeypatch):
    for levels in ([0.05] * 40, [ECHO] * 12 + [0.3] * 2 + [ECHO] * 30):
        mic_rig(monkeypatch, levels)
        sp = FakeSpeaker(busy_frames=40)
        w = Watcher(sp, FakeEars("tango stop"), "free")
        w.watch_once()
        assert sp.stopped == 0 and w.take() is None


# ---------------------------------------------------------------- ears: continuation and hallucination filtering

def test_wait_for_wake_waits_for_the_rest_of_a_trailing_sentence(monkeypatch):
    # "Tango, open the ..." then a pause, then "Teams": should come back as one command
    sched = [0.001] * 8 + [0.1] * 6 + [0.001] * 12 + [0.1] * 6 + [0.001] * 40
    mic_rig(monkeypatch, sched)
    said = iter(["Hey Tango, open the", "Hey Tango, open the Teams"])
    e = voice.Ears()
    monkeypatch.setattr(e, "transcribe", lambda audio: next(said))
    assert e.wait_for_wake("tango") == "open the Teams"


def test_transcribe_filters_hallucinations_and_non_speech(monkeypatch):
    e = voice.Ears()
    segs = [types.SimpleNamespace(text=" Thank you.", no_speech_prob=0.1, avg_logprob=-0.2)]
    e._whisper = types.SimpleNamespace(transcribe=lambda a, **k: (segs, None))
    assert e.transcribe(np.ones(voice.SR, "float32") * 0.3) == ""          # classic room-noise hallucination
    segs[:] = [types.SimpleNamespace(text=" Open Teams.", no_speech_prob=0.1, avg_logprob=-0.2),
               types.SimpleNamespace(text=" blah", no_speech_prob=0.9, avg_logprob=-2.0)]
    assert e.transcribe(np.ones(voice.SR, "float32") * 0.3) == "Open Teams."


def test_transcribe_uses_vad_and_wake_word_hint(monkeypatch):
    seen = {}
    e = voice.Ears("small.en", prompt="Hey Tango.")
    e._whisper = types.SimpleNamespace(transcribe=lambda a, **k: (seen.update(k) or [], None))
    e.transcribe(np.ones(voice.SR, "float32") * 0.3)
    assert seen["vad_filter"] is True and seen["initial_prompt"] == "Hey Tango."


# ---------------------------------------------------------------- voices

LISTING = """Alex                 en_US    # Most people recognize me by my voice.
Daniel               en_GB    # Hello! My name is Daniel.
Daniel (Enhanced)    en_GB    # Hello! My name is Daniel.
Eddy (English (UK))  en_GB    # Hello! My name is Eddy.
Zoe (Premium)        en_US    # Hello! My name is Zoe.
Amelie               fr_CA    # Bonjour!
"""


def test_parse_voices_handles_parentheses():
    names = [n for n, _ in parse_voices(LISTING)]
    assert "Eddy (English (UK))" in names and "Daniel (Enhanced)" in names


def test_pick_voice_prefers_enhanced_build_of_same_voice():
    assert pick_voice(LISTING, "Daniel") == "Daniel (Enhanced)"
    assert pick_voice(LISTING.replace("Daniel (Enhanced)", "Daniel (Premium)"), "Daniel") == "Daniel (Premium)"


def test_pick_voice_falls_back():
    plain = "Alex en_US # hi\nDaniel en_GB # hi\n"
    assert pick_voice(plain, "Daniel") == "Daniel"
    assert pick_voice(plain, "Nobody") is None
    assert pick_voice(LISTING, "Nobody") == "Zoe (Premium)"             # no preference installed: any good English voice
    assert pick_voice(LISTING, "Nobody", explicit=True) is None          # but an explicit choice is never swapped


# ---------------------------------------------------------------- config

def test_conversation_defaults(monkeypatch):
    for k in ("TANGO_FOLLOWUP", "TANGO_WHISPER", "TANGO_VOICE"):
        monkeypatch.delenv(k, raising=False)
    c = Config(api_key="x")
    assert c.followup_seconds == 8 and c.whisper_model == "small.en" and not c.voice_explicit
    monkeypatch.setenv("TANGO_FOLLOWUP", "0")
    monkeypatch.setenv("TANGO_VOICE", "Zoe")
    c = Config(api_key="x")
    assert c.followup_seconds == 0 and c.voice_explicit


# ---------------------------------------------------------------- the whole loop, with fake ears, mouth and Claude

def test_full_voice_conversation_with_followups(monkeypatch):
    from tango import livestatus, main as M

    monkeypatch.setenv("TANGO_BARGE", "0")
    monkeypatch.setenv("TANGO_FOLLOWUP", "5")

    class Mouth(FakeMouth):
        def __init__(self, *a, **k):
            super().__init__(0.01)
            spoken.append(self)

    spoken: list = []
    heard_follow = iter(["and what about tomorrow?", "thanks"])
    wakes = iter(["what's the weather"])

    class Ears:
        def __init__(self, *a, **k): pass
        def warm(self): pass

        def wait_for_wake(self, *a, **k):
            try:
                return next(wakes)
            except StopIteration:
                raise KeyboardInterrupt

        def listen(self, **k):
            return next(heard_follow, "")

    class Live:
        def __init__(self, *a, **k): pass
        def set(self, **k): pass
        def heard(self, t): pass
        def level(self, v): pass

    client = StreamClient([
        (resp([block("text", text="Sunny and warm.")], "end_turn"), ["Sunny and ", "warm. Anything else?"]),
        (resp([block("text", text="Rain tomorrow.")], "end_turn"), ["Rain tomorrow."]),
    ])
    monkeypatch.setattr(voice, "Ears", Ears)
    monkeypatch.setattr(voice, "Mouth", Mouth)
    monkeypatch.setattr(livestatus, "LiveStatus", Live)
    monkeypatch.setattr(M, "build_client", lambda cfg: client)
    monkeypatch.setattr(M, "prune_screenshots", lambda *a, **k: 0, raising=False)
    monkeypatch.setattr(T, "prune_screenshots", lambda *a, **k: 0)
    from tango import runner
    monkeypatch.setattr(runner, "stop_reason", lambda *a, **k: None)   # the real logs/STOP file would os._exit the test run

    M.main(["--wake"])

    said = spoken[0].spoken
    assert said[0] == "Online and at your service."
    assert "Sunny and warm." in said and "Anything else?" in said and "Rain tomorrow." in said   # streamed sentence by sentence
    assert not client.rounds                                  # exactly two model calls: the follow-up needed no wake word
    assert next(heard_follow, None) is None                   # "thanks" ended the chat without a model call


# ---------------------------------------------------------------- fixes from the first real run (2026-12-25 log)

def test_tango_does_not_react_to_its_own_name(monkeypatch):
    """Real log: Tango said "I'm Tango, sir's assistant..." and its own voice came back as a wake-word interruption."""
    m = FakeMouth(0.3)
    sp = Speaker(m)
    sp.begin_turn()
    sp.feed("Hello, I'm Tango, sir's assistant, so ask me anything. ")
    time.sleep(0.1)
    assert sp.is_own_voice("Tango, sir's assistant, so ask me anything", "tango")           # name in what it is saying now
    sp.wait(2)
    assert sp.is_own_voice("I'm Tango sir's assistant so ask me anything", "tango")          # mostly its own words
    assert not sp.is_own_voice("Tango stop", "tango")                                         # a real command still gets through
    assert not sp.is_own_voice("Tango what's the weather in Delhi today", "tango")


def test_watcher_ignores_a_burst_that_is_tangos_own_voice(monkeypatch):
    mic_rig(monkeypatch, [ECHO] * 12 + [USER] * 6 + [QUIET] * 30)

    class Sp(FakeSpeaker):
        def is_own_voice(self, heard, phrase=""):
            return True

    sp = Sp(busy_frames=80)
    w = Watcher(sp, FakeEars("Tango, sir's assistant. So if there's anything"), "wake", "tango")
    w.watch_once()
    assert sp.stopped == 0 and w.take() is None


def test_shell_commands_are_not_read_aloud():
    from tango.main import spoken_confirm
    s = spoken_confirm("Run this shell command: osascript -e 'tell application \"System Events\"' -e 'end tell'")
    assert "osascript" not in s and "yes" in s.lower()
    assert spoken_confirm("Quit Chrome?") == "Quit Chrome? Say yes to confirm."


@pytest.mark.parametrize("reply,expected", [
    ("Sunny and warm. Anything else?", True), ("Do you want me to shut it down, or just put it to sleep?", True),
    ("Done, sir.", False), ("Chrome is open. I've sent YouTube to your browser.", False), ("", False)])
def test_followup_window_is_longer_after_a_question(reply, expected):
    from tango.main import followup_expected
    assert followup_expected(reply) is expected


def test_confirmation_retries_once_when_nothing_was_heard(monkeypatch):
    from tango import livestatus, main as M, runner

    class Mouth(FakeMouth):
        def __init__(self, *a, **k):
            super().__init__(0.01)
            mouths.append(self)

    mouths: list = []
    answers = iter(["", "yes please"])        # first attempt: silence, second: yes
    listened = []

    class Ears:
        def __init__(self, *a, **k): pass
        def warm(self): pass

        def wait_for_wake(self, *a, **k):
            if listened:
                raise KeyboardInterrupt
            return "quit chrome"

        def listen(self, **k):
            listened.append(k)
            return next(answers, "")

    class Live:
        def __init__(self, *a, **k): pass
        def set(self, **k): pass
        def heard(self, t): pass
        def level(self, v): pass

    quit_tool = T.Tool("quit_app", "quit", {"name": {"type": "string"}}, ["name"], lambda name: f"quit {name}",
                       confirm=lambda a: f"Quit {a['name']}?")
    client = StreamClient([
        (resp([block("tool_use", id="1", name="quit_app", input={"name": "Chrome"})], "tool_use"), []),
        (resp([block("text", text="Chrome is closed.")], "end_turn"), ["Chrome is closed."]),
    ])
    monkeypatch.setenv("TANGO_BARGE", "0")
    monkeypatch.setenv("TANGO_FOLLOWUP", "0")
    monkeypatch.setattr(voice, "Ears", Ears)
    monkeypatch.setattr(voice, "Mouth", Mouth)
    monkeypatch.setattr(livestatus, "LiveStatus", Live)
    monkeypatch.setattr(M, "build_client", lambda cfg: client)
    monkeypatch.setattr(M, "default_tools", lambda on_timer: [quit_tool])
    monkeypatch.setattr(T, "prune_screenshots", lambda *a, **k: 0)
    monkeypatch.setattr(runner, "stop_reason", lambda *a, **k: None)

    M.main(["--wake"])
    said = mouths[0].spoken
    assert "Quit Chrome? Say yes to confirm." in said and "Sorry, I didn't catch that. Yes or no?" in said
    assert "Chrome is closed." in said                       # the retry's "yes please" was accepted


def test_custom_voice_found_by_fuzzy_name():
    listing = "Alex en_US # hi\nAkshay’s Voice en_US # hello\n"
    assert pick_voice(listing, "Akshay", explicit=True) == "Akshay’s Voice"
    assert pick_voice(listing, "akshays voice", explicit=True) == "Akshay’s Voice"
    assert pick_voice(listing, "Bob", explicit=True) is None


def test_settings_file_sets_voice_without_a_terminal(tmp_path, monkeypatch):
    f = tmp_path / "s.json"
    f.write_text('{"voice": "Akshay", "followup": 3}')
    monkeypatch.setenv("TANGO_SETTINGS", str(f))
    monkeypatch.delenv("TANGO_VOICE", raising=False)
    monkeypatch.delenv("TANGO_FOLLOWUP", raising=False)
    c = Config(api_key="x")
    assert c.say_voice == "Akshay" and c.voice_explicit and c.followup_seconds == 3
    monkeypatch.setenv("TANGO_VOICE", "Zoe")                  # an environment variable still wins
    assert Config(api_key="x").say_voice == "Zoe"


def test_voice_listed_with_language_suffix_is_found():
    """Real list from the owner's Mac: 'Daniel (English (UK))', no bare 'Daniel'."""
    listing = ("Amélie (French (Canada)) fr_CA # Bonjour\nDaniel (French (France)) fr_FR # Bonjour\n"
               "Daniel (English (UK)) en_GB # Hello! My name is Daniel.\nSamantha en_US # Hello\n")
    assert pick_voice(listing, "Daniel") == "Daniel (English (UK))"
    assert pick_voice(listing, "Daniel", explicit=True) == "Daniel (English (UK))"


# ---------------------------------------------------------------- Personal Voice (fake AVFoundation)

class FakeVoice:
    def __init__(self, name, traits=2):
        self._n, self._t = name, traits

    def name(self): return self._n
    def voiceTraits(self): return self._t


def fake_av(status=3, voices=None, speaks=True, ask_result=3):
    spoken = []

    class Synth:
        _status = status
        speaking_for = 0

        @classmethod
        def personalVoiceAuthorizationStatus(cls): return cls._status

        @classmethod
        def requestPersonalVoiceAuthorizationWithCompletionHandler_(cls, handler):
            cls._status = ask_result
            handler(ask_result)

        @classmethod
        def alloc(cls): return cls()
        def init(self): return self
        def speakUtterance_(self, u):
            spoken.append(u)
            self.speaking_for = 3 if speaks else 0

        def isSpeaking(self):
            if self.speaking_for > 0:
                self.speaking_for -= 1
                return True
            return False

        def stopSpeakingAtBoundary_(self, b):
            self.speaking_for = 0

    class Utt:
        def __init__(self, text): self.text, self.rate, self.voice = text, None, None
        @classmethod
        def speechUtteranceWithString_(cls, text): return cls(text)
        def setVoice_(self, v): self.voice = v
        def setRate_(self, r): self.rate = r

    class VoiceCls:
        @staticmethod
        def speechVoices(): return voices if voices is not None else [FakeVoice("Siri"[:0] + "Daniel", 0), FakeVoice("Akshay’s Voice")]

    av = types.SimpleNamespace(AVSpeechSynthesizer=Synth, AVSpeechUtterance=Utt, AVSpeechSynthesisVoice=VoiceCls,
                               AVSpeechSynthesisVoiceTraitIsPersonalVoice=2)
    av.spoken = spoken
    return av


def test_personal_voice_found_by_name_and_spoken():
    from tango import personal_voice as pv
    logs = []
    sp = pv.load("Akshay", fake_av(), log=lambda m, **k: logs.append(m))
    assert sp is not None and any("Akshay" in m for m in logs)
    assert sp.speak("Good evening.") is True
    assert sp.av.spoken[0].text == "Good evening." and sp.av.spoken[0].voice.name() == "Akshay’s Voice"


def test_personal_voice_asks_permission_once_then_works():
    from tango import personal_voice as pv
    assert pv.load("Akshay", fake_av(status=0, ask_result=3), log=lambda *a, **k: None) is not None


@pytest.mark.parametrize("status,words", [(1, "denied"), (2, "not supported")])
def test_personal_voice_denied_explains_what_to_switch_on(status, words):
    from tango import personal_voice as pv
    logs = []
    assert pv.load("Akshay", fake_av(status=status), log=lambda m, **k: logs.append(m)) is None
    assert words in logs[0] and "Personal Voice" in logs[0]


def test_personal_voice_missing_name_is_reported():
    from tango import personal_voice as pv
    logs = []
    assert pv.load("Nobody", fake_av(), log=lambda m, **k: logs.append(m)) is None
    assert any("no Personal Voice called 'Nobody'" in m for m in logs)


def test_personal_voice_silent_start_falls_back(monkeypatch):
    from tango import personal_voice as pv
    ticks = iter(range(0, 1000))
    monkeypatch.setattr(pv.time, "time", lambda: next(ticks) * 0.5)
    monkeypatch.setattr(pv.time, "sleep", lambda s: None)
    sp = pv.load("Akshay", fake_av(speaks=False), log=lambda *a, **k: None)
    assert sp.speak("hello") is False and sp.failed          # never started: caller must use `say`
    assert sp.speak("again") is False


def test_mouth_uses_personal_voice_then_falls_back_to_say(monkeypatch):
    from tango import personal_voice as pv
    calls = []

    class FakePersonal:
        failed = False
        def speak(self, text, rate): calls.append(("personal", text)); return True
        def stop(self): pass

    monkeypatch.setattr(pv, "load", lambda name, **k: FakePersonal())
    monkeypatch.setattr(voice.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout="Alex en_US # hi\n"))
    started = []
    monkeypatch.setattr(voice.subprocess, "Popen", lambda cmd, *a, **k: started.append(cmd) or types.SimpleNamespace(wait=lambda: 0, poll=lambda: 0))
    m = voice.Mouth("Akshay", 185, explicit_voice=True)
    m.speak("Hello there")
    assert calls == [("personal", "Hello there")] and not started       # spoke with the Personal Voice, no `say`
    m.personal.failed = True
    m.speak("Second")
    assert started and started[0][0] == "say" and started[0][-1] == "Second"
