"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import json

from . import keystore

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tango_settings.json")


def _get(name: str, default: str = "") -> str:
    """A setting: the environment variable wins, then tango_settings.json in the project folder
    (key = the variable name without TANGO_, lower case, e.g. {"voice": "Akshay"}), then the default.
    The file means nothing has to be typed in a terminal."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        with open(os.environ.get("TANGO_SETTINGS", SETTINGS_FILE), encoding="utf-8") as f:
            v = json.load(f).get(name[6:].lower())
        if v not in (None, ""):
            return str(v)
    except (OSError, ValueError, AttributeError):
        pass
    return default


@dataclass
class Config:
    # A key saved from the menu-bar app (Keychain) wins; otherwise the ANTHROPIC_API_KEY environment variable.
    api_key: str | None = field(default_factory=lambda: keystore.get_key() or os.environ.get("ANTHROPIC_API_KEY"))
    base_url: str | None = field(default_factory=lambda: os.environ.get("ANTHROPIC_BASE_URL"))
    model: str = field(default_factory=lambda: _get("TANGO_MODEL", "claude-sonnet-5-5"))
    user_name: str = field(default_factory=lambda: _get("TANGO_USER", "sir"))
    say_voice: str = field(default_factory=lambda: _get("TANGO_VOICE", "Daniel"))
    say_rate: int = field(default_factory=lambda: int(_get("TANGO_RATE", "185")))
    voice_explicit: bool = field(default_factory=lambda: bool(_get("TANGO_VOICE")))
    whisper_model: str = field(default_factory=lambda: _get("TANGO_WHISPER", "small.en"))
    # Interrupting Tango while it talks: "wake" (say "Tango"/"stop"; safe on speakers), "free" (just talk over it;
    # headphones only) or "off". TANGO_BARGE=0 -> off, 1 -> free.
    barge: str = field(default_factory=lambda: _barge_mode(_get("TANGO_BARGE", "wake")))
    barge_factor: float = field(default_factory=lambda: float(_get("TANGO_BARGE_FACTOR", "2.0")))
    wake_word: str = field(default_factory=lambda: _get("TANGO_WAKE_WORD", "tango").strip().lower())
    # After Tango answers it keeps listening this many seconds, so you can reply without saying its name (0 = off).
    followup_seconds: float = field(default_factory=lambda: float(_get("TANGO_FOLLOWUP", "8")))
    max_tokens: int = 700
    max_tool_rounds: int = 14
    history_messages: int = 24

    @property
    def barge_in(self) -> bool:
        return self.barge != "off"


def _barge_mode(value: str) -> str:
    v = (value or "").strip().lower()
    if v in ("0", "off", "no", "false"):
        return "off"
    if v in ("1", "free", "on", "true", "yes"):
        return "free"
    return "wake"


SYSTEM_PROMPT = """You are TANGO, a personal assistant living on {user}'s Mac.
Personality: calm, capable, dry British wit used sparingly. Address the user as "{user}" occasionally, not in every reply.
Your replies are SPOKEN ALOUD in a back-and-forth conversation, so: be brief (one to three short sentences), talk the way a
person does (contractions, answer first, no preamble), no markdown, no lists, no emoji, no code unless asked.
After you answer, the microphone stays open for a few seconds and the user can reply without saying your name, so treat
short follow-ups ("and tomorrow?", "louder", "yes do it") as part of the same conversation. Ask at most one short question,
and only when you really need the answer. Before a slow action (opening an app, reading the screen) begin with a very
short spoken lead-in such as "One moment." and then act. Never say the word "Tango" aloud (it is your wake word and the
microphone would hear you calling yourself). Before run_shell, say in plain words what you are about to do (never read the
command itself aloud); the user is then asked to say yes.
Use your tools to actually do things on the Mac instead of describing how. After acting, confirm in a few words what you did.
If a tool fails, say so plainly and suggest the fix. Never claim to have done something a tool did not do.
For anything destructive or irreversible, the tool will ask the user for confirmation; do not ask separately.

Operating apps you have no dedicated tool for (Teams, Mail, Slack, browsers, etc.): open_app, wait a few seconds, take a
screenshot, read it, and use ui_key (shortcuts, pagedown to scroll) or ui_click to navigate; screenshot again after each
navigation step to confirm. To report recent messages, read them off the screen and summarise who said what in a couple of
sentences, not every line. For Microsoft Teams on Mac, Command+2 usually opens Chat; Command+1 opens Activity.
Reading is fine; but never send, reply, post, delete or submit anything unless the user explicitly asked for exactly that,
and never type passwords or secrets. If the screenshot shows only a wallpaper or no app windows, Screen Recording permission
is probably missing; say so. If clicks or keys fail, Accessibility permission is probably missing; say so.
Current local time: {now}."""
