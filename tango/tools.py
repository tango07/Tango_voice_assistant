"""Mac-control tools exposed to Claude.

Every tool is a plain function returning a short string. Tools marked
`confirm=True` are routed through the user-confirmation callback first.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

MAX_OUT = 2000


def run(cmd: list[str], timeout: int = 15) -> str:
    """Run a command, return stdout (or stderr on failure). Never raises."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return f"error: command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    out = (p.stdout or "").strip()
    if p.returncode != 0:
        return f"error: {(p.stderr or out or 'exit ' + str(p.returncode)).strip()}"
    return out


def osa(script: str) -> str:
    return run(["osascript", "-e", script])


def esc(s: str) -> str:
    """Escape a string for embedding in an AppleScript string literal."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def clip(s: str) -> str:
    return s if len(s) <= MAX_OUT else s[:MAX_OUT] + "\n...[truncated]"


@dataclass
class Tool:
    name: str
    description: str
    properties: dict
    required: list[str]
    fn: Callable[..., str]
    confirm: Callable[[dict], str | None] | None = None  # returns prompt text if confirmation needed

    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {"type": "object", "properties": self.properties, "required": self.required},
        }


# ---------------------------------------------------------------- tools

def get_time() -> str:
    return datetime.now().strftime("%A, %d %B %Y, %I:%M %p")


def open_app(name: str) -> str:
    r = run(["open", "-a", name])
    return f"Opened {name}." if not r.startswith("error") else r


def quit_app(name: str) -> str:
    r = osa(f'tell application "{esc(name)}" to quit')
    return f"Quit {name}." if not r.startswith("error") else r


def open_url(url: str) -> str:
    if not re.match(r"^https?://", url):
        return "error: only http(s) URLs are allowed"
    r = run(["open", url])
    return f"Opened {url}." if not r.startswith("error") else r


def get_volume() -> str:
    return "Output volume is " + osa("output volume of (get volume settings)") + " percent."


def set_volume(level: int) -> str:
    level = max(0, min(100, int(level)))
    r = osa(f"set volume output volume {level}")
    return f"Volume set to {level} percent." if not r.startswith("error") else r


def music_control(action: str, app: str = "Music") -> str:
    if app not in ("Music", "Spotify"):
        return "error: app must be Music or Spotify"
    verbs = {"play": "play", "pause": "pause", "next": "next track", "previous": "previous track", "toggle": "playpause"}
    if action == "status":
        r = osa(
            f'tell application "{app}" to if player state is playing then '
            f'(name of current track) & " by " & (artist of current track) else "Nothing is playing"'
        )
        return r
    if action not in verbs:
        return "error: action must be play, pause, toggle, next, previous or status"
    r = osa(f'tell application "{app}" to {verbs[action]}')
    return f"{app}: {action} done." if not r.startswith("error") else r


def search_files(query: str, folder: str = "~", limit: int = 10) -> str:
    root = os.path.expanduser(folder)
    r = run(["mdfind", "-onlyin", root, "-name", query])
    if r.startswith("error"):
        return r
    lines = [l for l in r.splitlines() if l][: max(1, min(int(limit), 25))]
    return "\n".join(lines) if lines else "No matching files."


def open_path(path: str) -> str:
    p = os.path.expanduser(path)
    if not os.path.exists(p):
        return f"error: {p} does not exist"
    r = run(["open", p])
    return f"Opened {p}." if not r.startswith("error") else r


def read_clipboard() -> str:
    return clip(run(["pbpaste"])) or "Clipboard is empty."


def set_clipboard(text: str) -> str:
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=5, check=True)
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
    return "Copied to clipboard."


def notify(title: str, message: str) -> str:
    r = osa(f'display notification "{esc(message)}" with title "{esc(title)}"')
    return "Notification sent." if not r.startswith("error") else r


def system_status() -> str:
    batt = run(["pmset", "-g", "batt"])
    up = run(["uptime"])
    disk = run(["df", "-h", "/"])
    return clip(f"{batt}\n{up}\n{disk}")


def run_shell(command: str) -> str:
    r = run(["/bin/zsh", "-c", command], timeout=30)
    return clip(r) or "(no output)"


BLOCKED_SHELL = re.compile(r"(\bsudo\b|rm\s+-[a-z]*r[a-z]*f?\s+(/|~)(\s|$)|mkfs|dd\s+if=|:\(\)\s*\{)")


def shell_confirm(args: dict) -> str | None:
    cmd = args.get("command", "")
    if BLOCKED_SHELL.search(cmd):
        return "BLOCK"
    return f"Run this shell command: {cmd}"


# ------------------------------------------------ screen vision + UI control
# Needs: Screen Recording permission (screenshots) and Accessibility permission
# (clicks/keystrokes) for the terminal app running Tango.

_scale = 1.0  # screen points per screenshot pixel, set by the last screenshot
MAX_IMG_W = 1568


PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS_DIR = os.environ.get("TANGO_SHOTS_DIR", os.path.join(PROJECT_DIR, "screenshots"))


def prune_screenshots(directory: str | None = None, max_age_hours: float | None = None,
                      max_files: int | None = None) -> int:
    """Delete screenshots older than max_age_hours, then the oldest beyond max_files. Returns how many were removed.
    Defaults: TANGO_SHOT_KEEP_HOURS=24, TANGO_SHOT_MAX_FILES=50."""
    d = directory or SHOTS_DIR
    age = (max_age_hours if max_age_hours is not None else float(os.environ.get("TANGO_SHOT_KEEP_HOURS", "24"))) * 3600
    cap = max_files if max_files is not None else int(os.environ.get("TANGO_SHOT_MAX_FILES", "50"))
    if not os.path.isdir(d):
        return 0
    files = sorted((os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(".jpg")), key=os.path.getmtime)
    now, removed = time.time(), 0
    for i, f in enumerate(files):
        too_old = now - os.path.getmtime(f) > age
        too_many = i < len(files) - cap
        if too_old or too_many:
            try:
                os.remove(f)
                removed += 1
            except OSError:
                pass
    return removed


def screen_points() -> tuple[int, int]:
    r = osa('tell application "Finder" to get bounds of window of desktop')
    try:
        _, _, w, h = [int(float(x)) for x in r.split(",")]
        return w, h
    except ValueError:
        return 1440, 900


def screenshot() -> dict:
    """Capture the main screen. Returns {'image': path, 'text': note}; the agent attaches the image."""
    global _scale
    os.makedirs(SHOTS_DIR, mode=0o700, exist_ok=True)
    prune_screenshots()
    path = os.path.join(SHOTS_DIR, datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jpg")
    r = run(["screencapture", "-x", "-t", "jpg", path])
    if r.startswith("error") or not os.path.exists(path) or not os.path.getsize(path):
        return {"text": r if r.startswith("error") else "error: screenshot failed (grant Screen Recording to your terminal)"}
    w, h = screen_points()
    img_w = min(w, MAX_IMG_W)
    run(["sips", "--resampleWidth", str(img_w), path])
    _scale = w / img_w
    img_h = round(h * img_w / w)
    return {"image": path, "text": f"Screenshot {img_w}x{img_h}px. ui_click coordinates are pixels in this image."}


def ui_click(x: int, y: int) -> str:
    px, py = round(int(x) * _scale), round(int(y) * _scale)
    r = osa(f'tell application "System Events" to click at {{{px}, {py}}}')
    return f"Clicked ({x},{y})." if not r.startswith("error") else r + " (grant Accessibility to your terminal)"


def ui_type(text: str) -> str:
    r = osa(f'tell application "System Events" to keystroke "{esc(text)}"')
    return f"Typed {len(text)} characters." if not r.startswith("error") else r


KEYCODES = {"return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "esc": 53,
            "left": 123, "right": 124, "down": 125, "up": 126, "pageup": 116, "pagedown": 121}
MODS = {"command", "control", "option", "shift"}


def ui_key(key: str, modifiers: list[str] | None = None) -> str:
    mods = [m.lower() for m in (modifiers or [])]
    if any(m not in MODS for m in mods):
        return "error: modifiers must be from command, control, option, shift"
    using = f" using {{{', '.join(m + ' down' for m in mods)}}}" if mods else ""
    k = key.lower()
    if k in KEYCODES:
        action = f"key code {KEYCODES[k]}"
    elif len(key) == 1:
        action = f'keystroke "{esc(key)}"'
    else:
        return f"error: unknown key {key}"
    r = osa(f'tell application "System Events" to {action}{using}')
    return f"Pressed {'+'.join(mods + [key])}." if not r.startswith("error") else r


def ui_key_confirm(args: dict) -> str | None:
    if str(args.get("key", "")).lower() in ("return", "enter"):
        return "Press Return? In a chat or form this sends or submits it."
    return None


def ui_type_confirm(args: dict) -> str | None:
    t = str(args.get("text", ""))
    return "The text contains a line break, which may send it. Type it?" if "\n" in t or "\r" in t else None


def wait(seconds: float) -> str:
    s = max(0.0, min(float(seconds), 10.0))
    time.sleep(s)
    return f"Waited {s:g}s."


def make_timer_tool(on_fire: Callable[[str], None]) -> Tool:
    def set_timer(seconds: int, label: str = "Timer") -> str:
        seconds = int(seconds)
        if not 1 <= seconds <= 86400:
            return "error: seconds must be between 1 and 86400"
        t = threading.Timer(seconds, on_fire, args=(label,))
        t.daemon = True
        t.start()
        return f"Timer '{label}' set for {seconds} seconds."

    return Tool(
        "set_timer",
        "Set a countdown timer; the user is alerted by voice and notification when it ends.",
        {"seconds": {"type": "integer", "description": "Duration in seconds"}, "label": {"type": "string"}},
        ["seconds"],
        set_timer,
    )


def default_tools(on_timer: Callable[[str], None] | None = None) -> list[Tool]:
    S, I = {"type": "string"}, {"type": "integer"}
    tools = [
        Tool("get_time", "Get the current local date and time.", {}, [], get_time),
        Tool("open_app", "Open or focus a macOS application by name, e.g. 'Safari'.", {"name": S}, ["name"], open_app),
        Tool("quit_app", "Quit a running application.", {"name": S}, ["name"], quit_app,
             confirm=lambda a: f"Quit {a.get('name')}?"),
        Tool("open_url", "Open an http(s) URL in the default browser.", {"url": S}, ["url"], open_url),
        Tool("get_volume", "Get the current output volume (0-100).", {}, [], get_volume),
        Tool("set_volume", "Set output volume 0-100.", {"level": I}, ["level"], set_volume),
        Tool("music_control", "Control Music or Spotify: play, pause, toggle, next, previous, status.",
             {"action": S, "app": {"type": "string", "enum": ["Music", "Spotify"]}}, ["action"], music_control),
        Tool("search_files", "Find files by name using Spotlight.",
             {"query": S, "folder": {"type": "string", "description": "Folder to search, default ~"}, "limit": I},
             ["query"], search_files),
        Tool("open_path", "Open a file or folder with its default app.", {"path": S}, ["path"], open_path),
        Tool("read_clipboard", "Read the text currently on the clipboard.", {}, [], read_clipboard),
        Tool("set_clipboard", "Put text on the clipboard.", {"text": S}, ["text"], set_clipboard),
        Tool("notify", "Show a macOS notification.", {"title": S, "message": S}, ["title", "message"], notify),
        Tool("system_status", "Battery, uptime and disk usage.", {}, [], system_status),
        Tool("screenshot", "Look at the screen: returns an image of the main display so you can read what any app is showing "
             "(chats, emails, web pages). Use after opening an app and waiting for it to load.", {}, [], screenshot),
        Tool("ui_click", "Click at (x, y) in the most recent screenshot's pixel coordinates.", {"x": I, "y": I}, ["x", "y"], ui_click),
        Tool("ui_type", "Type text into the focused field (does not press Return).", {"text": S}, ["text"], ui_type,
             confirm=ui_type_confirm),
        Tool("ui_key", "Press a key with optional modifiers, e.g. key='2' modifiers=['command'], or key='pagedown' to scroll. "
             "Return/Enter needs user confirmation.",
             {"key": S, "modifiers": {"type": "array", "items": {"type": "string", "enum": sorted(MODS)}}}, ["key"], ui_key,
             confirm=ui_key_confirm),
        Tool("wait", "Pause up to 10 seconds, e.g. for an app to finish opening.", {"seconds": {"type": "number"}}, ["seconds"], wait),
        Tool("run_shell", "Run a zsh command (30s limit). Always requires user confirmation; sudo and wiping commands are blocked.",
             {"command": S}, ["command"], run_shell, confirm=shell_confirm),
    ]
    if on_timer:
        tools.append(make_timer_tool(on_timer))
    return tools
