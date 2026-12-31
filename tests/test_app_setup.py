import os
import plistlib
import shutil
import stat
import subprocess
import types

import pytest

from tango import autostart, keystore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(tmp_path, deps_ok, version_ok, candidates=None):
    """Run `bootstrap.sh --check` in a copy of the project with a stub venv python."""
    shutil.copy(os.path.join(ROOT, "bootstrap.sh"), tmp_path / "bootstrap.sh")
    py = tmp_path / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text('#!/bin/bash\ncase "$2" in\n *sys.version_info*) exit %d;;\n *"import rumps"*) exit %d;;\nesac\nexit 0\n'
                  % (0 if version_ok else 1, 0 if deps_ok else 1))
    py.chmod(py.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ)
    if candidates is not None:
        env["TANGO_PY_CANDIDATES"] = candidates
    return subprocess.run(["bash", str(tmp_path / "bootstrap.sh"), "--check"], capture_output=True, text=True, env=env).stdout.strip()


def test_bootstrap_states(tmp_path):
    assert check(tmp_path, deps_ok=True, version_ok=True) == "ready"
    assert check(tmp_path, deps_ok=False, version_ok=True) == "setup"
    assert check(tmp_path, deps_ok=True, version_ok=False) == "rebuild"            # old Python 3.9 venv, newer Python available
    assert check(tmp_path, deps_ok=True, version_ok=False, candidates="/nonexistent") == "ready"  # nothing newer: keep what works
    assert check(tmp_path, deps_ok=False, version_ok=False, candidates="/nonexistent") == "nopython"


def test_bootstrap_without_a_venv_needs_setup(tmp_path):
    shutil.copy(os.path.join(ROOT, "bootstrap.sh"), tmp_path / "bootstrap.sh")
    out = subprocess.run(["bash", str(tmp_path / "bootstrap.sh"), "--check"], capture_output=True, text=True).stdout.strip()
    assert out == "setup"


def test_app_bundle_is_valid_and_executable():
    app = os.path.join(ROOT, "Tango.app", "Contents")
    info = plistlib.load(open(os.path.join(app, "Info.plist"), "rb"))
    assert info["CFBundleExecutable"] == "Tango" and "LSUIElement" not in info and "NSMicrophoneUsageDescription" in info
    launcher = os.path.join(app, "MacOS", "Tango")
    assert os.access(launcher, os.X_OK) and os.access(os.path.join(ROOT, "bootstrap.sh"), os.X_OK)
    subprocess.run(["bash", "-n", os.path.join(ROOT, "bootstrap.sh")], check=True)


def test_autostart_roundtrip(tmp_path):
    p = str(tmp_path / "LaunchAgents" / "x.plist")
    assert not autostart.is_enabled(p)
    autostart.enable("/Users/me/Desktop/AI Applications/project_tango/Tango.app", p)
    d = plistlib.load(open(p, "rb"))
    assert autostart.is_enabled(p) and d["RunAtLoad"] is True
    assert d["ProgramArguments"] == ["/usr/bin/open", "-a", "/Users/me/Desktop/AI Applications/project_tango/Tango.app"]
    autostart.disable(p)
    autostart.disable(p)  # already gone: no error
    assert not autostart.is_enabled(p)


class FakeErr(Exception):
    def __init__(self, status):
        self.status_code = status


class FakeClient:
    def __init__(self, err=None):
        self.err = err
        self.models = self

    def list(self, **kw):
        if self.err:
            raise self.err


def test_verify_key():
    good = "sk-ant-" + "a" * 30
    assert keystore.verify_key("hello")[0] is False                       # obviously not a key, no network call
    assert keystore.verify_key(good, client=FakeClient())[0] is True
    assert keystore.verify_key(good, client=FakeClient(FakeErr(401)))[0] is False
    ok, msg = keystore.verify_key(good, client=FakeClient(OSError("offline")))
    assert ok is None and "saved anyway" in msg                           # offline: don't block saving


def test_keystore_uses_keychain_cli(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="sk-ant-secret\n", stderr="")

    monkeypatch.setattr(keystore.sys, "platform", "darwin")
    monkeypatch.setattr(keystore.subprocess, "run", fake_run)
    assert keystore.get_key() == "sk-ant-secret"
    keystore.set_key("sk-ant-new")
    assert calls[-1][:3] == ["security", "add-generic-password", "-a"] and "-U" in calls[-1]
    monkeypatch.setattr(keystore.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=44, stdout="", stderr="not found"))
    assert keystore.get_key() is None
    monkeypatch.setattr(keystore.sys, "platform", "linux")
    assert keystore.get_key() is None


def test_config_prefers_keychain_then_env(monkeypatch):
    from tango import config
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    monkeypatch.setattr(config.keystore, "get_key", lambda: "sk-keychain")
    assert config.Config().api_key == "sk-keychain"
    monkeypatch.setattr(config.keystore, "get_key", lambda: None)
    assert config.Config().api_key == "sk-env"


def test_launcher_shows_splash_first_and_logs_in_project():
    launcher = open(os.path.join(ROOT, "Tango.app", "Contents", "MacOS", "Tango")).read()
    assert launcher.index("splash.js") < launcher.index("exec /bin/bash")   # window first, then the work
    assert "for i in {1..120}" in launcher                                  # waits for the Desktop-folder permission prompt
    assert "zshrc" not in launcher                                          # a slow .zshrc must not delay anything
    assert '"$HERE/logs"' in launcher and "exec /bin/bash" in launcher


def test_splash_is_valid_javascript():
    import shutil as sh
    if not sh.which("node"):
        pytest.skip("node not installed")
    subprocess.run(["node", "--check", os.path.join(ROOT, "splash.js")], check=True)


def test_bootstrap_writes_status_and_logs(tmp_path):
    shutil.copy(os.path.join(ROOT, "bootstrap.sh"), tmp_path / "bootstrap.sh")
    # nothing usable -> it must tell the splash to close, not leave it hanging
    env = dict(os.environ, TANGO_PY_CANDIDATES="/nonexistent", PATH="/usr/bin:/bin")
    subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], capture_output=True, text=True, env=dict(env, OSASCRIPT="x"), timeout=60)
    assert (tmp_path / "logs" / "status").read_text().strip() == "CLOSE"
    assert "Checking your setup" in (tmp_path / "logs" / "launch.log").read_text()


def test_log_paths_are_in_project():
    from tango import runner
    assert runner.LOG_PATH == os.path.join(runner.PROJECT_DIR, "logs", "listener.log")


def test_listener_state_from_log(tmp_path):
    import sys
    from tango.runner import Runner
    log = tmp_path / "l.log"
    r = Runner([sys.executable, "-c", "import time; time.sleep(30)"], str(log), str(tmp_path))
    assert r.listener_state() == "off"
    r.start()
    try:
        assert r.listener_state() == "loading"                      # log has only the start marker
        with open(log, "a") as f:
            f.write("Loading speech model...\n")
        assert r.listener_state() == "loading"
        with open(log, "a") as f:
            f.write("Tango: Online.\n(listening for 'Hey Tango'...)\n")
        assert r.listener_state() == "listening"
        r.stop()
        r.start()                                                    # a restart begins "loading" again, not stale "listening"
        assert r.listener_state() == "loading"
    finally:
        r.stop()


def test_warm_loads_model_once(monkeypatch):
    import sys
    from tango.voice import Ears
    made = []
    fake = types.SimpleNamespace(WhisperModel=lambda *a, **k: made.append(a) or object())
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    e = Ears("tiny.en")
    e.warm()
    e.warm()
    assert len(made) == 1


def test_window_is_harmless_without_pyobjc():
    from tango.window import TangoWindow
    w = TangoWindow({"toggle": lambda: None})
    w.show()
    w.update("x")          # none of these may raise, whether or not PyObjC exists


def test_livestatus_roundtrip_and_silence(tmp_path):
    from tango import livestatus
    now = [1000.0]
    p = str(tmp_path / "s.json")
    ls = livestatus.LiveStatus(p, min_interval=0.25, clock=lambda: now[0])
    ls.level(0.05)
    assert livestatus.read(p, clock=lambda: now[0])["silent_for"] == 0.0
    for t in range(1, 9):                       # eight seconds of digital silence
        now[0] += 1.0
        ls.level(0.0)
    d = livestatus.read(p, clock=lambda: now[0])
    assert d["silent_for"] >= 7 and d["level"] == 0.0
    ls.heard("tango what time is it")
    d = livestatus.read(p, clock=lambda: now[0])
    assert d["heard"] == "tango what time is it" and d["heard_at"] == now[0]
    now[0] += 60                                 # listener gone: stale status is ignored
    assert livestatus.read(p, clock=lambda: now[0]) == {}
    assert livestatus.read(str(tmp_path / "missing.json")) == {}


def test_livestatus_throttles_writes(tmp_path):
    from tango import livestatus
    now = [0.0]
    p = tmp_path / "s.json"
    ls = livestatus.LiveStatus(str(p), min_interval=0.25, clock=lambda: now[0])
    ls.level(0.1)
    first = p.read_text()
    now[0] += 0.05
    ls.level(0.9)                                # too soon: not written
    assert p.read_text() == first
    now[0] += 0.3
    ls.level(0.9)
    assert '"level": 0.9' in p.read_text()


def test_wait_for_wake_reports_levels_and_heard(monkeypatch, capsys):
    import sys
    import numpy as np
    from tango.voice import Ears
    sched = [0.001] * 8 + [0.1] * 6 + [0.001] * 12
    st = {"i": 0}

    class Stream:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass

        def read(self, n):
            lv = sched[min(st["i"], len(sched) - 1)]
            st["i"] += 1
            return np.full((n, 1), lv, "float32"), False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        InputStream=Stream, query_devices=lambda kind=None: {"name": "Fake Mic"}))
    e = Ears()
    monkeypatch.setattr(e, "transcribe", lambda a: "Tango, open Teams")
    levels, heard = [], []
    assert e.wait_for_wake("tango", on_level=levels.append, on_heard=heard.append) == "open Teams"
    assert heard == ["Tango, open Teams"] and max(levels) > 0.05 and len(levels) > 10
    out = capsys.readouterr().out
    assert "[mic] input device: Fake Mic" in out and "[wake] heard: 'Tango, open Teams'" in out


def test_wake_word_alone_and_with_hey():
    from tango.voice import match_wake
    assert match_wake("Tango") == "" and match_wake("Tango.") == "" and match_wake("Hey Tango") == ""
    assert match_wake("tango, open the calendar") == "open the calendar"


def test_micperm_reads_status_and_asks(monkeypatch):
    import sys
    from tango import micperm
    asked = []

    class Dev:
        status = 0

        @staticmethod
        def authorizationStatusForMediaType_(t):
            return Dev.status

        @staticmethod
        def requestAccessForMediaType_completionHandler_(t, handler):
            asked.append(t)
            handler(True)

    monkeypatch.setitem(sys.modules, "AVFoundation", types.SimpleNamespace(AVCaptureDevice=Dev, AVMediaTypeAudio="soun"))
    for code, name in [(0, "not_determined"), (1, "restricted"), (2, "denied"), (3, "authorized")]:
        Dev.status = code
        assert micperm.status() == name
    got = []
    assert micperm.request(got.append) is True and asked == ["soun"] and got == [True]


def test_micperm_without_pyobjc_is_harmless():
    from tango import micperm
    assert micperm.status() == "unknown" and micperm.request() is False


def test_mic_warnings_are_specific():
    from tango import micperm
    assert "input volume" in micperm.explain("authorized")
    assert "blocked" in micperm.explain("denied") and "Allow microphone" in micperm.explain("denied")
    assert "hasn't asked" in micperm.explain("not_determined")
    assert micperm.explain("unknown")


def _runtime_rig(tmp_path):
    """A fake project + fake Python install + stub plutil/codesign/open, to run bootstrap.sh's runtime logic on any OS."""
    shutil.copy(os.path.join(ROOT, "bootstrap.sh"), tmp_path / "bootstrap.sh")
    fakepy = tmp_path / "fakepy"
    (fakepy / "bin").mkdir(parents=True)
    (fakepy / "Resources" / "Python.app" / "Contents" / "MacOS").mkdir(parents=True)
    (fakepy / "Resources" / "Python.app" / "Contents" / "Info.plist").write_text("plist")
    (fakepy / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python").write_text("binary")
    vbin = tmp_path / ".venv" / "bin"
    vbin.mkdir(parents=True)
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(f"home = {fakepy}/bin\nversion = 3.12.7\n")
    py = vbin / "python"
    py.write_text('#!/bin/bash\ncase "$2" in\n *getsitepackages*) echo /fake/site-packages;;\n *sys.version_info*) exit 0;;\n *sys.version*) echo 3.12.7;;\n *) exit 0;;\nesac\n')
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    calls = tmp_path / "calls.txt"
    for name, body in {
        "plutil": 'echo "plutil $*" >> "$CALLS"',
        "codesign": 'echo "codesign $*" >> "$CALLS"',
        "open": 'echo "open $*" >> "$CALLS"; echo DONE > "$TANGO_LOG_DIR/status"',
        "pkill": "exit 0",
    }.items():
        f = stubs / name
        f.write_text("#!/bin/bash\n" + body + "\n")
        f.chmod(0o755)
    env = dict(os.environ, CALLS=str(calls), TANGO_LOG_DIR=str(tmp_path / "logs"), TANGO_PLUTIL=str(stubs / "plutil"),
               TANGO_CODESIGN=str(stubs / "codesign"), TANGO_OPEN=str(stubs / "open"), TANGO_PKILL=str(stubs / "pkill"),
               TANGO_APP="/x/Tango.app", HOME=str(tmp_path))
    for f in (py,):
        f.chmod(0o755)
    return env, calls


def test_bootstrap_builds_signed_runtime_and_launches_it_through_macos(tmp_path):
    env, calls = _runtime_rig(tmp_path)
    r = subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    log = calls.read_text()
    app = tmp_path / "runtime" / "TangoRuntime.app"
    assert (app / "Contents" / "MacOS" / "Python").exists()                       # a copy of Python.app
    assert "local.tango.runtime" in log and "NSMicrophoneUsageDescription" in log and "-string Tango" in log
    assert "PYTHONHOME" in log and "/fake/site-packages" in log and "TANGO_STATUS_FILE" in log
    assert "codesign --force --deep --sign -" in log and str(app) in log
    assert f"open -a {app} --args -u -m tango.menubar" in log                     # launched via macOS, not exec'd


def test_runtime_is_reused_until_python_changes(tmp_path):
    env, calls = _runtime_rig(tmp_path)
    subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], env=env, timeout=60, capture_output=True)
    first = calls.read_text().count("codesign")
    subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], env=env, timeout=60, capture_output=True)
    assert calls.read_text().count("codesign") == first                           # no rebuild second time
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(f"home = {tmp_path}/fakepy2/bin\n")
    (tmp_path / "fakepy2" / "Resources").mkdir(parents=True)
    shutil.copytree(tmp_path / "fakepy" / "Resources" / "Python.app", tmp_path / "fakepy2" / "Resources" / "Python.app")
    subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], env=env, timeout=60, capture_output=True)
    assert calls.read_text().count("codesign") == first + 1                       # python moved: rebuilt


def test_bootstrap_falls_back_when_runtime_cannot_be_built(tmp_path):
    env, calls = _runtime_rig(tmp_path)
    shutil.rmtree(tmp_path / "fakepy" / "Resources")                              # no Python.app to copy
    log_before = (tmp_path / "logs" / "launch.log")
    subprocess.run(["bash", str(tmp_path / "bootstrap.sh")], env=dict(env), timeout=60, capture_output=True)
    assert "runtime build failed" in (tmp_path / "logs" / "launch.log").read_text()
    assert "open -a" not in (calls.read_text() if calls.exists() else "")


def test_menubar_logs_to_file_when_started_as_app(tmp_path, monkeypatch):
    src = open(os.path.join(ROOT, "tango", "menubar.py")).read()
    assert "TANGO_LOG_TO_FILE" in src and "Tango.log" in src


def test_model_cached_detection(tmp_path, monkeypatch):
    from tango.voice import model_cached
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    assert not model_cached("base.en")
    snaps = tmp_path / "hub" / "models--Systran--faster-whisper-base.en" / "snapshots"
    snaps.mkdir(parents=True)
    assert not model_cached("base.en")                      # folder exists but nothing downloaded in it yet
    (snaps / "abc123").mkdir()
    assert model_cached("base.en") and not model_cached("small.en")
    assert model_cached(str(tmp_path))                      # a local folder path counts too


def test_loading_wording():
    from tango import livestatus
    assert "Downloading" in livestatus.loading_text({"model_cached": False})[0]
    assert "already on this Mac" in livestatus.loading_text({"model_cached": True})[1]
    assert livestatus.loading_text({})[0] == "Starting up…"


def test_barge_modes(monkeypatch):
    from tango.config import Config
    monkeypatch.delenv("TANGO_BARGE", raising=False)
    assert Config().barge == "wake" and Config().barge_in is True      # say "Tango"/"stop" to interrupt: safe on speakers
    for val, mode in (("0", "off"), ("off", "off"), ("1", "free"), ("free", "free"), ("wake", "wake")):
        monkeypatch.setenv("TANGO_BARGE", val)
        assert Config().barge == mode
    assert Config().barge_in is True
    monkeypatch.setenv("TANGO_BARGE", "0")
    assert Config().barge_in is False


def test_stop_tango_app_exists_and_kills_everything():
    launcher = os.path.join(ROOT, "Stop Tango.app", "Contents", "MacOS", "StopTango")
    assert os.access(launcher, os.X_OK)
    body = open(launcher).read()
    for pat in ("-x say", "tango.menubar", "tango --wake", "TangoRuntime.app"):
        assert pat in body
    plistlib.load(open(os.path.join(ROOT, "Stop Tango.app", "Contents", "Info.plist"), "rb"))


def test_listener_exits_when_orphaned_or_stopped(tmp_path):
    from tango.runner import stop_reason
    stop = str(tmp_path / "STOP")
    assert stop_reason(None, stop) is None                                  # started from a terminal: no parent to watch
    assert stop_reason("123", stop, alive=lambda pid: True) is None         # parent still there
    assert "gone" in stop_reason("123", stop, alive=lambda pid: False)      # parent died: exit
    assert stop_reason("not-a-pid", stop, alive=lambda pid: False) is None  # garbage never kills it
    open(stop, "w").close()
    assert "STOP" in stop_reason("123", stop, alive=lambda pid: True)       # emergency stop file


def test_runner_passes_parent_pid_and_clears_stale_stop(tmp_path, monkeypatch):
    import sys
    from tango import runner
    stop = tmp_path / "STOP"
    stop.write_text("")
    monkeypatch.setattr(runner, "STOP_FILE", str(stop))
    out = tmp_path / "env.txt"
    r = runner.Runner([sys.executable, "-c", f"import os;open({str(out)!r},'w').write(os.environ.get('TANGO_PARENT_PID',''))"],
                      str(tmp_path / "l.log"), str(tmp_path))
    r.start()
    r.proc.wait(10)
    assert out.read_text() == str(os.getpid()) and not stop.exists()
