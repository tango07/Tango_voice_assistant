"""Starts/stops the Tango listener as a background process (used by the menu-bar app)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.environ.get("TANGO_LOG_DIR", os.path.join(PROJECT_DIR, "logs"))
LOG_PATH = os.path.join(LOG_DIR, "listener.log")


STOP_FILE = os.path.join(LOG_DIR, "STOP")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_reason(parent_pid: str | None, stop_file: str = STOP_FILE, alive=_pid_alive) -> str | None:
    """Why the listener must exit now: its app is gone (orphan) or a STOP file was dropped; else None."""
    if os.path.exists(stop_file):
        return "a STOP file was found"
    if parent_pid:
        try:
            if not alive(int(parent_pid)):
                return "the Tango app that started it is gone"
        except ValueError:
            pass
    return None


class Runner:
    def __init__(self, argv: list[str] | None = None, log_path: str = LOG_PATH, cwd: str | None = None):
        self.argv = argv or [sys.executable, "-u", "-m", "tango", "--wake"]
        self.log_path = log_path
        self.cwd = cwd or PROJECT_DIR
        self.proc: subprocess.Popen | None = None
        self._log = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def exit_code(self) -> int | None:
        return None if self.proc is None else self.proc.poll()

    def start(self) -> bool:
        if self.running:
            return False
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        self._log = open(self.log_path, "a", buffering=1)
        self._log.write("\n--- Tango starting ---\n")
        try:
            os.remove(STOP_FILE)   # a leftover STOP file from an earlier emergency stop must not kill this run
        except OSError:
            pass
        # own session/process group so stop() also takes down `say` and other children;
        # TANGO_PARENT_PID lets the listener notice if this app disappears and exit instead of running on alone
        self.proc = subprocess.Popen(self.argv, stdout=self._log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     cwd=self.cwd, start_new_session=True,
                                     env={**os.environ, "TANGO_PARENT_PID": str(os.getpid())})
        return True

    def listener_state(self) -> str:
        """'off', 'loading' (starting up / loading the speech model) or 'listening'."""
        if not self.running:
            return "off"
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return "loading"
        run = text.rsplit("--- Tango starting ---", 1)[-1]
        return "listening" if "(listening for" in run else "loading"

    def stop(self, timeout: float = 5.0) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
            except ProcessLookupError:
                pass
        if self._log:
            self._log.close()
            self._log = None
