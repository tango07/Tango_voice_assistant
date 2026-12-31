"""Menu-bar app: starts Tango listening (wake phrase) as soon as it launches.

You normally open this by double-clicking Tango.app (see make_app.sh / bootstrap.sh);
for development:  python -m tango.menubar
"""
from __future__ import annotations

import os
import subprocess
import time

import rumps

from . import autostart, keystore, livestatus, micperm
from .config import Config
from .runner import LOG_PATH, STOP_FILE, Runner
from .window import TangoWindow

ON, OFF, BAD = "🎙", "💤", "⚠️"


def _front() -> None:
    """Menu-bar apps are not 'active' by default; bring our dialogs in front of other windows."""
    try:
        from AppKit import NSApplication
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:  # noqa: BLE001
        pass


def _tell_splash(text: str) -> None:
    """The 'Starting Tango' window (splash.js) watches this file and closes on DONE."""
    path = os.environ.get("TANGO_STATUS_FILE")
    if path:
        try:
            with open(path, "w") as f:
                f.write(text)
        except OSError:
            pass


class TangoBar(rumps.App):
    def __init__(self):
        super().__init__("Tango", title=OFF, quit_button=None)
        try:
            os.remove(STOP_FILE)   # a STOP file left by "Stop Tango.app" must not stop this fresh start
        except OSError:
            pass
        self.runner = Runner()
        self.status = rumps.MenuItem("Starting...")
        self.toggle = rumps.MenuItem("Stop listening", callback=self.on_toggle)
        self.login = rumps.MenuItem("Start at login", callback=self.on_login)
        self.login.state = int(autostart.is_enabled())
        self.menu = [
            self.status, None, self.toggle,
            rumps.MenuItem("Set API key…", callback=self.on_key),
            rumps.MenuItem("Connect to AgentDesk", callback=self.on_agentdesk),
            self.login,
            rumps.MenuItem("Stop talking", callback=lambda _: subprocess.run(["/usr/bin/pkill", "-x", "say"])),
            rumps.MenuItem("Show log", callback=lambda _: subprocess.run(["open", "-a", "Console", LOG_PATH])),
            None, rumps.MenuItem("Quit Tango", callback=self.on_quit),
        ]
        self.window = TangoWindow({
            "toggle": lambda: self.on_toggle(None), "key": lambda: self.on_key(None),
            "agentdesk": lambda: self.on_agentdesk(None), "login": lambda: self.on_login(self.login),
            "stop": lambda: subprocess.run(["/usr/bin/pkill", "-x", "say"]), "quit": lambda: self.on_quit(None),
            "mic": self.on_mic,
        })
        self.window.show()
        _front()
        self.mic_perm = micperm.status()
        print(f"[mic-permission] status at start: {self.mic_perm}", flush=True)
        if self.mic_perm == "not_determined":
            micperm.request()
        self.timer = rumps.Timer(self.refresh, 1)
        self.timer.start()
        self.meter_timer = rumps.Timer(self.meter, 0.3)
        self.meter_timer.start()
        if Config().api_key:
            self.start_listener()
        else:  # first launch: ask for the key right away instead of failing silently
            self.refresh(None)
            self.first = rumps.Timer(self.ask_key_once, 1)
            self.first.start()
        _tell_splash("DONE")

    # -- listener ------------------------------------------------------
    def start_listener(self) -> None:
        self.runner.start()
        self.refresh(None)

    def ask_key_once(self, _):
        self.first.stop()
        self.on_key(None)

    def on_toggle(self, _):
        if self.runner.running:
            self.runner.stop()
        elif not Config().api_key:
            self.on_key(None)
            return
        else:
            self.start_listener()
        self.refresh(None)

    def refresh(self, _):
        if os.path.exists(STOP_FILE):   # emergency stop requested from outside (Stop Tango.app / a STOP file)
            self.on_quit(None)
            return
        wake = Config().wake_word.title()
        login_on = autostart.is_enabled()
        self.login.state = int(login_on)
        listener = self.runner.listener_state()
        if listener == "listening":
            self.title, self.status.title, self.toggle.title = ON, f"Listening for “{wake}”", "Stop listening"
            mode = Config().barge
            hint = ("Just talk over Tango to interrupt it (headphones recommended)." if mode == "free"
                    else f"Say “{wake}”, then your request; you can keep talking without it. Say “{wake}” or “stop” to interrupt."
                    if mode == "wake" else f"Say “{wake}”, then your request. Use “Stop talking” to silence a reply.")
            self.window.update(f"Listening. Say “{wake}”.", hint, False, "Stop listening", login_on)
        elif listener == "loading":
            self.title, self.status.title, self.toggle.title = OFF, "Loading…", "Stop listening"
            head, detail = livestatus.loading_text(livestatus.read(max_age=120))
            self.window.update(head, detail, True, "Stop listening", login_on)
        elif self.runner.exit_code not in (None, 0, -15):  # crashed, not stopped by us
            self.title, self.status.title, self.toggle.title = BAD, f"Stopped (exit {self.runner.exit_code}) - see log", "Restart"
            self.window.update("Stopped unexpectedly.", "Click Show log, or Restart.", False, "Restart", login_on)
        elif not Config().api_key:
            self.title, self.status.title, self.toggle.title = BAD, "Set your API key to begin", "Start listening"
            self.window.update("Needs your Anthropic API key.", "Click “Set API key…”.", False, "Start listening", login_on)
        else:
            self.title, self.status.title, self.toggle.title = OFF, "Not listening", "Start listening"
            self.window.update("Not listening.", "Click Start listening.", False, "Start listening", login_on)

    def meter(self, _):
        """Live mic level and the last thing heard, from the listener's status file."""
        if self.runner.listener_state() != "listening":
            self.window.update_live(0.0, "", "")
            return
        d = livestatus.read()
        if not d:
            self.window.update_live(0.0, "Waiting for the microphone…", "")
            return
        heard = d.get("heard") or ""
        age = time.time() - float(d.get("heard_at") or 0)
        line = f"Last heard: “{heard[:60]}”  ({int(age)}s ago)" if heard else "Nothing heard yet. Say “Tango”."
        warn = ""
        self.mic_perm = micperm.status()
        if float(d.get("silent_for") or 0) > 5:
            warn = micperm.explain(self.mic_perm)
        level = float(d.get("level") or 0)
        self.window.update_live(min(1.0, (level ** 0.5) * 2.5), line, warn)

    def on_mic(self):
        """Ask macOS for the microphone (shows the prompt if it will), then open the settings page to check the toggle."""
        asked = micperm.request()
        print(f"[mic-permission] asked={asked}, status now: {micperm.status()}", flush=True)
        subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"])

    # -- menu actions --------------------------------------------------
    def on_key(self, _):
        _front()
        win = rumps.Window(message="Paste your Anthropic API key. It is stored in your macOS Keychain.",
                           title="Tango", default_text="", ok="Save", cancel="Cancel", dimensions=(340, 24))
        resp = win.run()
        key = (resp.text or "").strip()
        if not resp.clicked or not key:
            return
        ok, msg = keystore.verify_key(key, Config().base_url)
        if ok is False:
            rumps.alert("Tango", msg)
            return
        try:
            keystore.set_key(key)
        except subprocess.SubprocessError:
            rumps.alert("Tango", "Couldn't save the key to your Keychain.")
            return
        rumps.notification("Tango", "API key saved", msg)
        self.window.show()
        self.runner.stop()  # restart so the new key is used
        self.start_listener()

    def on_agentdesk(self, _):
        try:
            import mcp  # noqa: F401
        except ImportError:
            _front()
            rumps.alert("Tango", "The AgentDesk connector package is not installed yet. Quit Tango and open it again "
                                 "(it installs it automatically). If that doesn't help, see logs/setup.log in the project_tango folder.")
            return
        from .install_agentdesk import install
        _front()
        rumps.alert("Tango", install())

    def on_login(self, sender):
        app = os.environ.get("TANGO_APP")
        if not app:
            rumps.alert("Tango", "Open Tango by double-clicking Tango.app to use this option.")
            return
        if autostart.is_enabled():
            autostart.disable()
        else:
            autostart.enable(app)
        sender.state = int(autostart.is_enabled())

    def on_quit(self, _):
        self.runner.stop()
        rumps.quit_application()


def _log_to_file() -> None:
    """Started through macOS (open -a) there is no terminal; keep the output in logs/Tango.log."""
    if os.environ.get("TANGO_LOG_TO_FILE"):
        import sys
        from .runner import LOG_DIR
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            sys.stdout = sys.stderr = open(os.path.join(LOG_DIR, "Tango.log"), "a", buffering=1, encoding="utf-8")
            print(f"--- menu-bar app started, python: {sys.executable}", flush=True)
        except OSError:
            pass


def main() -> None:
    _log_to_file()
    try:
        TangoBar().run()
    except Exception as e:  # noqa: BLE001  never fail silently: say so, and leave the traceback in the log
        import traceback
        traceback.print_exc()
        _tell_splash("CLOSE")
        msg = f"Tango could not start: {type(e).__name__}: {e}".replace('"', "'")[:300]
        subprocess.run(["/usr/bin/osascript", "-e", f'display dialog "{msg}\\n\\nDetails are in logs/Tango.log inside the project_tango folder." '
                        'with title "Tango" buttons {"OK"} default button 1'], capture_output=True)
        raise


if __name__ == "__main__":
    main()
