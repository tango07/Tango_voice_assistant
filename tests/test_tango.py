import copy
import os
import types

import pytest

from tango import tools as T
from tango.agent import Agent
from tango.config import Config
from tango.voice import is_yes


def block(type_, **kw):
    return types.SimpleNamespace(type=type_, **kw)


def resp(blocks, stop):
    return types.SimpleNamespace(content=blocks, stop_reason=stop)


class FakeClient:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.messages = self

    def create(self, **kw):
        self.calls.append({**kw, "messages": copy.deepcopy(kw["messages"])})  # snapshot what the model saw
        return self.script.pop(0)


def make(script, confirm=lambda p: True, tools=None):
    return Agent(FakeClient(script), tools or T.default_tools(), confirm, Config(api_key="x"))


def test_plain_reply():
    a = make([resp([block("text", text="Good evening.")], "end_turn")])
    assert a.ask("hi") == "Good evening."


def test_tool_roundtrip(monkeypatch):
    seen = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: seen.append(cmd) or "")
    script = [
        resp([block("text", text="One moment."), block("tool_use", id="1", name="open_app", input={"name": "Safari"})], "tool_use"),
        resp([block("text", text="Safari is open.")], "end_turn"),
    ]
    a = make(script)
    assert a.ask("open safari") == "Safari is open."
    assert seen == [["open", "-a", "Safari"]]
    # tool_result was fed back
    last_user = a.messages[-2]
    assert last_user["content"][0]["tool_use_id"] == "1"


def test_shell_requires_confirmation_and_decline(monkeypatch):
    ran = []
    monkeypatch.setattr(T, "run", lambda *a, **k: ran.append(a) or "ok")
    script = [
        resp([block("tool_use", id="1", name="run_shell", input={"command": "ls"})], "tool_use"),
        resp([block("text", text="Understood.")], "end_turn"),
    ]
    asked = []
    a = make(script, confirm=lambda p: asked.append(p) or False)
    a.ask("list files")
    assert asked and "ls" in asked[0]
    assert not ran
    assert "declined" in a.messages[-2]["content"][0]["content"]


@pytest.mark.parametrize("cmd", ["sudo rm x", "rm -rf /", "rm -rf ~", "dd if=/dev/zero of=/dev/disk0"])
def test_dangerous_shell_blocked(cmd, monkeypatch):
    ran = []
    monkeypatch.setattr(T, "run", lambda *a, **k: ran.append(a) or "ok")
    script = [
        resp([block("tool_use", id="1", name="run_shell", input={"command": cmd})], "tool_use"),
        resp([block("text", text="No.")], "end_turn"),
    ]
    a = make(script, confirm=lambda p: True)
    a.ask("x")
    assert not ran
    assert "blocked" in a.messages[-2]["content"][0]["content"]


def test_unknown_tool_and_bad_args():
    script = [
        resp([block("tool_use", id="1", name="nope", input={}), block("tool_use", id="2", name="set_volume", input={})], "tool_use"),
        resp([block("text", text="ok")], "end_turn"),
    ]
    a = make(script)
    a.ask("x")
    res = a.messages[-2]["content"]
    assert "unknown tool" in res[0]["content"] and "bad arguments" in res[1]["content"]


def test_tool_round_limit():
    loop = resp([block("tool_use", id="1", name="get_time", input={})], "tool_use")
    a = make([loop] * 20)
    a.cfg.max_tool_rounds = 3
    assert "ran out" in a.ask("loop")


def test_history_trim_never_splits_tool_pairs():
    a = make([])
    a.cfg.history_messages = 6
    for i in range(5):
        a.messages += [
            {"role": "user", "content": f"q{i}"},
            {"role": "assistant", "content": [block("tool_use", id=str(i), name="get_time", input={})]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(i), "content": "t"}]},
            {"role": "assistant", "content": [block("text", text="a")]},
        ]
    a._trim()
    assert a.messages[0]["role"] == "user" and isinstance(a.messages[0]["content"], str)
    assert len(a.messages) <= 8


def test_applescript_escaping(monkeypatch):
    got = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: got.append(cmd) or "")
    T.notify('He said "hi"', "a\\b")
    assert '\\"hi\\"' in got[0][2] and "a\\\\b" in got[0][2]


def test_volume_clamped(monkeypatch):
    got = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: got.append(cmd) or "")
    T.set_volume(250)
    assert "volume output volume 100" in got[0][2]


def test_url_scheme_enforced():
    assert T.open_url("file:///etc/passwd").startswith("error")
    assert T.open_url("javascript:alert(1)").startswith("error")


def test_music_app_whitelist():
    assert T.music_control("play", "Evil").startswith("error")


def test_timer_fires():
    import threading
    ev = threading.Event()
    t = T.make_timer_tool(lambda label: ev.set())
    assert "set" in t.fn(1, "tea")
    assert ev.wait(3)
    assert t.fn(0).startswith("error")


def test_screenshot_becomes_image_then_is_stripped(tmp_path):
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8fakejpeg")
    shot = T.Tool("screenshot", "d", {}, [], lambda: {"image": str(img), "text": "Screenshot 100x50px."})
    script = [
        resp([block("tool_use", id="1", name="screenshot", input={})], "tool_use"),
        resp([block("text", text="You have two messages.")], "end_turn"),
    ]
    a = make(script, tools=[shot])
    assert a.ask("what's on screen") == "You have two messages."
    sent = a.client.calls[1]["messages"][-1]["content"][0]["content"]  # what Claude saw on round 2
    assert sent[0]["type"] == "image" and sent[0]["source"]["data"]
    assert img.exists()  # kept on disk; prune_screenshots handles cleanup
    assert a.messages[-2]["content"][0]["content"] == "[screenshot omitted from history]"


def test_screenshot_failure_is_plain_text(monkeypatch):
    monkeypatch.setattr(T, "run", lambda *a, **k: "error: nope")
    assert T.screenshot()["text"].startswith("error")
    assert "image" not in T.screenshot()


def test_prune_screenshots_by_age_and_count(tmp_path):
    import os
    import time

    now = time.time()
    for i in range(6):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(b"x")
        os.utime(p, (now - i * 60, now - i * 60))  # 0 is newest
    old = tmp_path / "old.jpg"
    old.write_bytes(b"x")
    os.utime(old, (now - 48 * 3600,) * 2)
    (tmp_path / "keep.txt").write_text("not a screenshot")

    assert T.prune_screenshots(str(tmp_path), max_age_hours=24, max_files=4) == 3  # old.jpg + 2 oldest of the rest
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["0.jpg", "1.jpg", "2.jpg", "3.jpg", "keep.txt"]
    assert T.prune_screenshots(str(tmp_path / "missing")) == 0


def test_screenshot_saved_in_project_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(T, "SHOTS_DIR", str(tmp_path / "shots"))

    def fake_run(cmd, timeout=15):
        if cmd[0] == "screencapture":
            open(cmd[-1], "wb").write(b"jpegdata")
        return ""

    monkeypatch.setattr(T, "run", fake_run)
    monkeypatch.setattr(T, "screen_points", lambda: (1440, 900))
    out = T.screenshot()
    assert out["image"].startswith(str(tmp_path / "shots")) and os.path.exists(out["image"])


def test_ui_return_key_needs_confirmation(monkeypatch):
    ran = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: ran.append(cmd) or "")
    script = [
        resp([block("tool_use", id="1", name="ui_key", input={"key": "return"})], "tool_use"),
        resp([block("text", text="ok")], "end_turn"),
    ]
    a = make(script, confirm=lambda p: False)
    a.ask("send it")
    assert not ran and "declined" in a.messages[-2]["content"][0]["content"]


def test_ui_key_builds_applescript(monkeypatch):
    got = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: got.append(cmd[2]) or "")
    T.ui_key("2", ["command"])
    T.ui_key("pagedown")
    assert 'keystroke "2" using {command down}' in got[0]
    assert got[1].endswith("key code 121")
    assert T.ui_key("a", ["hyper"]).startswith("error")
    assert T.ui_key("f13x").startswith("error")


def test_ui_type_newline_confirm_and_click_scaling(monkeypatch):
    assert T.ui_type_confirm({"text": "hi"}) is None and T.ui_type_confirm({"text": "hi\n"})
    got = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: got.append(cmd[2]) or "")
    monkeypatch.setattr(T, "_scale", 2.0)
    T.ui_click(100, 50)
    assert "{200, 100}" in got[0]


def test_runner_start_stop_and_crash(tmp_path):
    import sys
    from tango.runner import Runner

    r = Runner([sys.executable, "-c", "import time; print('hi', flush=True); time.sleep(60)"], str(tmp_path / "t.log"), str(tmp_path))
    assert r.start() and r.running and not r.start()  # second start is a no-op
    r.stop()
    assert not r.running and r.exit_code == -15
    assert "Tango starting" in (tmp_path / "t.log").read_text()

    bad = Runner([sys.executable, "-c", "import sys; sys.exit(3)"], str(tmp_path / "b.log"), str(tmp_path))
    bad.start()
    bad.proc.wait(5)
    assert not bad.running and bad.exit_code == 3
    bad.stop()


@pytest.mark.parametrize("heard,rest", [
    ("Hey Tango", ""),
    ("Hey Tango, open Teams.", "open Teams"),
    ("tango what time is it", "what time is it"),
    ("Okay, tengo open safari", "open safari"),   # mishearing
    ("Hey tan go, volume down", "volume down"),   # split word
    ("hello Tango!", ""),
])
def test_match_wake_accepts(heard, rest):
    from tango.voice import match_wake
    assert match_wake(heard) == rest


@pytest.mark.parametrize("heard", ["", "open Teams please", "what a nice day", "thank you for watching", "I love to tango"])
def test_match_wake_rejects(heard):
    from tango.voice import match_wake
    assert match_wake(heard) is None


def test_match_wake_custom_phrase():
    from tango.voice import match_wake
    assert match_wake("Hey computer, lights off", "computer") == "lights off"


def test_wait_for_wake_ignores_other_speech_then_returns_command(monkeypatch):
    import sys
    import numpy as np
    from tango.voice import Ears

    # frames: quiet, speech A, quiet, speech B, quiet...
    sched = [0.001] * 8 + [0.1] * 6 + [0.001] * 12 + [0.1] * 6 + [0.001] * 40
    st = {"i": 0}

    class Stream:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass

        def read(self, n):
            lv = sched[min(st["i"], len(sched) - 1)]
            st["i"] += 1
            return np.full((n, 1), lv, "float32"), False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=Stream))
    said = iter(["so anyway I told him no", "Hey Tango, open Teams"])
    e = Ears()
    monkeypatch.setattr(e, "transcribe", lambda audio: next(said))
    assert e.wait_for_wake("tango") == "open Teams"


def test_is_yes():
    assert is_yes("Yes, go ahead") and not is_yes("no thanks") and not is_yes("")


def test_run_missing_command():
    assert T.run(["definitely-not-a-cmd"]).startswith("error")
