"""CLI entry point.

  python -m tango --text     type to Tango, replies printed and spoken
  python -m tango --voice    press Enter, then speak (push-to-talk)
  python -m tango --wake     say "Tango", then speak (hands-free)

Voice conversation flow (--wake / --voice):
  * replies are streamed and spoken sentence by sentence, so Tango starts talking while Claude is still writing
  * a short "One moment." covers slow actions (opening apps, reading the screen)
  * after each reply the mic stays open for a few seconds: answer without saying "Tango" again
  * say "Tango" (or "stop") while it talks to cut in; with headphones you can simply talk over it (TANGO_BARGE=free)
"""
from __future__ import annotations

import argparse
import os
import random
import sys

from .agent import Agent
from .config import Config
from .tools import default_tools, notify
from .voice import STOP_WORDS, is_dismissal, match_wake, norm

QUIT_WORDS = ("quit", "exit", "goodbye", "good bye", "shut down")
SLOW_TOOLS = {"open_app", "quit_app", "open_url", "screenshot", "ui_click", "ui_type", "ui_key", "search_files",
              "wait", "music_control", "system_status", "open_path"}
ACKS = ("One moment.", "On it.", "Let me check.", "Sure, one second.")


def spoken_confirm(prompt: str) -> str:
    """What to say aloud for a confirmation. A raw shell command is unreadable by ear (the model explains the
    action in plain words first), so only ask; the full command stays in the log."""
    if prompt.startswith("Run this shell command"):
        return "Shall I run that? Say yes to go ahead."
    return f"{prompt} Say yes to confirm."


def followup_expected(reply: str) -> bool:
    """True if Tango's last words were a question, so an answer is likely."""
    tail = (reply or "").strip()[-160:]
    return "?" in tail.split(".")[-1] or tail.endswith("?")


def build_client(cfg: Config):
    import anthropic

    if not cfg.api_key:
        sys.exit("Set ANTHROPIC_API_KEY first (export ANTHROPIC_API_KEY=sk-ant-...).")
    kw = {"api_key": cfg.api_key}
    if cfg.base_url:
        kw["base_url"] = cfg.base_url
    return anthropic.Anthropic(**kw)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="tango")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--text", action="store_true", help="typed input (default)")
    g.add_argument("--voice", action="store_true", help="push-to-talk: press Enter, then speak")
    g.add_argument("--wake", action="store_true", help='hands-free: say "Tango"')
    ap.add_argument("--mute", action="store_true", help="do not speak replies")
    ap.add_argument("--doctor", action="store_true", help="test speaker, mic and speech recognition")
    args = ap.parse_args(argv)
    if args.doctor:
        from .doctor import main as doctor
        return doctor()

    cfg = Config()
    voice_in = args.voice or args.wake
    mouth = ears = speaker = watcher = None
    if not args.mute or voice_in:
        from .voice import Ears, Mouth, Speaker, Watcher
        mouth = Mouth(cfg.say_voice, cfg.say_rate, cfg.voice_explicit)
        ears = Ears(cfg.whisper_model, prompt=f"Hey {cfg.wake_word.title()}.") if voice_in else None
        if not args.mute:
            speaker = Speaker(mouth)
            if voice_in and cfg.barge != "off":
                watcher = Watcher(speaker, ears, cfg.barge, cfg.wake_word, cfg.barge_factor)
                watcher.start()

    def speak(text: str) -> None:
        """A fixed phrase: printed and spoken (no waiting)."""
        print(f"\nTango: {text}")
        if speaker:
            speaker.say(text)

    def confirm(prompt: str) -> bool:
        if voice_in:
            from .voice import is_yes
            print(f"\nTango: {prompt} Say yes to confirm.")
            ask = spoken_confirm(prompt)
            for attempt in range(2):            # one retry if nothing was heard at all (a quick "yes" can slip past)
                if speaker:
                    speaker.say_blocking(ask if attempt == 0 else "Sorry, I didn't catch that. Yes or no?")
                heard = ears.listen(max_seconds=8, start_timeout=6)
                if heard:
                    return is_yes(heard)
            return False
        return input(f"\n[confirm] {prompt} [y/N] ").strip().lower() in ("y", "yes")

    def on_timer(label: str) -> None:
        notify("Tango", f"{label} is up")
        if mouth and not args.mute:
            mouth.speak(f"{cfg.user_name}, your {label} is up.")

    import threading
    import time
    from .tools import prune_screenshots

    def janitor() -> None:  # tidy old screenshots at startup and then hourly
        while True:
            prune_screenshots()
            time.sleep(3600)

    threading.Thread(target=janitor, daemon=True).start()

    from .runner import stop_reason

    def watchdog() -> None:   # never run on alone: exit (and go quiet) when the app that started us is gone
        while True:
            time.sleep(1)
            why = stop_reason(os.environ.get("TANGO_PARENT_PID"))
            if why:
                print(f"(stopping: {why})", flush=True)
                try:
                    if mouth:
                        mouth.stop()
                finally:
                    os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()

    agent = Agent(build_client(cfg), default_tools(on_timer), confirm, cfg)
    from .livestatus import LiveStatus
    live = LiveStatus()
    live.set(state="loading")
    if ears:
        from .voice import model_cached
        cached = model_cached(cfg.whisper_model)
        live.set(state="loading", model_cached=cached)
        print("Loading the speech model from this Mac..." if cached else
              "Downloading the speech model (a few hundred MB, first time only)...", flush=True)
        ears.warm()

    last_reply = [""]

    # ------------------------------------------------------------------ one turn
    def respond(text: str) -> str | None:
        """Ask Claude and speak the answer as it streams. Returns what the user said to cut in, else None."""
        if speaker:
            speaker.begin_turn()
        if watcher:
            watcher.arm()

        def on_tool(names: list[str]) -> None:   # nothing said yet and a slow action coming: fill the silence
            if speaker and not speaker.fed and SLOW_TOOLS & set(names):
                speaker.say(random.choice(ACKS))

        reply, t0 = None, time.time()
        try:
            reply = agent.ask(text, on_text=speaker.feed if speaker else None, on_tool=on_tool,
                              should_stop=(lambda: speaker.cancelled) if speaker else None)
        except Exception as e:  # noqa: BLE001  a network hiccup must not end the conversation
            print(f"(error talking to Claude: {e})", flush=True)
            speak("Sorry, I couldn't reach my brain just now. Try again in a moment.")
        if speaker:
            speaker.flush()
        if reply is not None:
            print(f"\nTango: {reply}")
            last_reply[0] = reply
        if speaker:
            speaker.wait()
            if speaker.first_at:
                print(f"[timing] first words after {speaker.first_at - t0:.1f}s, finished after {time.time() - t0:.1f}s", flush=True)
        return watcher.take() if watcher else None

    def follow_up() -> str:
        """After a reply, keep the mic open a few seconds so the user can answer without the wake word."""
        if not (voice_in and cfg.followup_seconds > 0):
            return ""
        time.sleep(0.4)                           # let the tail of Tango's own voice die away
        # Tango asked something: wait the full time. A plain statement: only a short window, so a video or
        # a conversation in the room is less likely to be mistaken for a reply.
        window = cfg.followup_seconds if followup_expected(last_reply[0]) else min(cfg.followup_seconds, 4.0)
        while True:
            print("(listening for a follow-up...)", flush=True)
            live.set(state="listening")
            heard = ears.listen(start_timeout=window, max_seconds=20)
            if not heard:
                return ""
            live.heard(heard)
            print(f"You: {heard}", flush=True)
            rest = match_wake(heard, cfg.wake_word)
            if rest is not None:                  # they said "Tango, ..." anyway: strip it
                heard = rest
                if not heard:
                    speak("Yes?")
                    speaker and speaker.wait()
                    heard = ears.listen()
            if not heard:
                continue
            if is_dismissal(heard):               # "thanks", "that's all": end the chat quietly
                return ""
            return heard

    # ------------------------------------------------------------------ a whole conversation
    def converse(first: str) -> bool:
        """Handle `first`, then keep talking (interruptions, follow-ups) until the user is done.
        Returns True if the user asked Tango to quit."""
        nxt, interrupted, chain = first, False, 0
        while nxt:
            text, clean = nxt, norm(nxt)
            if clean in QUIT_WORDS:
                speak("Goodbye.")
                speaker and speaker.wait()
                return True
            heard = None
            if interrupted and clean in STOP_WORDS:
                print("(stopped)")                # they just wanted quiet; no need to call the model
            else:
                if interrupted:
                    text = f"(The user interrupted your previous spoken reply.) {text}"
                heard = respond(text)
            if heard:
                chain += 1
                if cfg.barge == "free":
                    fragment = len(heard.split()) < 2 and norm(heard) not in STOP_WORDS
                    if chain > 2:                 # Tango is probably hearing itself: switch talk-over off for good
                        print("(too many interruptions in a row: probably Tango hearing its own voice; talk-over is now off)", flush=True)
                        cfg.barge = "off"
                        if watcher:
                            watcher.enabled = False
                        return False
                    if fragment:
                        print("(ignored: a fragment, probably Tango's own voice)", flush=True)
                        heard = None
                if heard:
                    print(f"You (interrupting): {heard}")
                    nxt, interrupted = heard, True
                    continue
            interrupted, chain = False, 0
            nxt = follow_up()
        return False

    speak("Online and at your service.")
    speaker and speaker.wait()

    try:
        while True:
            if args.wake:
                print(f"(listening for '{cfg.wake_word.title()}'...)", flush=True)
                live.set(state="listening")
                text = ears.wait_for_wake(cfg.wake_word, on_level=live.level, on_heard=live.heard)  # words said after the wake word, if any
                if text:
                    print(f"You: {text}")
                else:
                    speak("Yes?")
                    speaker and speaker.wait()
                    text = ears.listen()
            elif args.voice:
                input("\n[press Enter, then speak] ")
                text = ears.listen()
                print(f"You: {text}")
            else:
                text = input("\nYou: ").strip()
            if text and converse(text):
                break
    except (KeyboardInterrupt, EOFError):
        print()


if __name__ == "__main__":
    main()
