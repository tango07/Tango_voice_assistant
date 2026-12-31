import asyncio
import json
import os
import sys

import pytest

pytest.importorskip("mcp")

from tango import install_agentdesk as I  # noqa: E402
from tango import mcp_server as S  # noqa: E402
from tango import tools as T  # noqa: E402


def call(name, args=None):
    return asyncio.run(S.mcp.call_tool(name, args or {}))


def text_of(res):
    items = res[0] if isinstance(res, tuple) else res
    return " ".join(getattr(c, "text", "") for c in items)


def test_tool_list_and_no_shell_tool():
    names = {t.name for t in asyncio.run(S.mcp.list_tools())}
    assert {"screenshot", "ui_click", "ui_type", "ui_key", "ui_send_return", "open_app", "set_timer"} <= names
    assert "run_shell" not in names  # AgentDesk has its own run_command with its own approvals


def test_return_key_only_via_its_own_tool(monkeypatch):
    sent = []
    monkeypatch.setattr(T, "run", lambda cmd, timeout=15: sent.append(cmd[2]) or "")
    for k in ("return", "Enter", " RETURN "):
        assert "ui_send_return" in text_of(call("ui_key", {"key": k}))
    assert "ui_send_return" in text_of(call("ui_type", {"text": "hi\nthere"}))
    assert not sent  # nothing reached AppleScript
    call("ui_send_return")
    assert sent and sent[0].endswith("key code 36")
    call("ui_key", {"key": "2", "modifiers": ["command"]})
    assert 'keystroke "2" using {command down}' in sent[-1]


def test_screenshot_returns_an_image(monkeypatch, tmp_path):
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    monkeypatch.setattr(T, "screenshot", lambda: {"image": str(img), "text": "Screenshot 100x50px."})
    res = call("screenshot")
    items = res[0] if isinstance(res, tuple) else res
    kinds = [c.type for c in items]
    assert "image" in kinds and "text" in kinds
    assert next(c for c in items if c.type == "image").mimeType == "image/jpeg"


def test_screenshot_failure_is_text(monkeypatch):
    monkeypatch.setattr(T, "screenshot", lambda: {"text": "error: nope"})
    assert "error: nope" in text_of(call("screenshot"))


def test_installer_merges_and_removes(tmp_path):
    f = tmp_path / ".agentdesk" / "mcp.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"mcpServers": {"other": {"command": "npx", "args": ["x"]}}, "keep": 1}))
    msg = I.install(str(f))
    cfg = json.loads(f.read_text())
    assert "Restart" in msg and cfg["keep"] == 1 and "other" in cfg["mcpServers"]
    t = cfg["mcpServers"]["tango"]
    assert t["command"] == sys.executable and t["args"] == ["-m", "tango.mcp_server"] and t["env"]["PYTHONPATH"] == I.PROJECT_DIR
    assert oct(os.stat(f).st_mode & 0o777) == "0o600" and (tmp_path / ".agentdesk" / "mcp.json.bak").exists()
    I.install(str(f))  # idempotent
    assert list(json.loads(f.read_text())["mcpServers"]).count("tango") == 1
    assert "Removed" in I.install(str(f), remove=True)
    assert "tango" not in json.loads(f.read_text())["mcpServers"] and "other" in json.loads(f.read_text())["mcpServers"]


def test_installer_refuses_broken_json(tmp_path):
    f = tmp_path / "mcp.json"
    f.write_text("{not json")
    with pytest.raises(SystemExit):
        I.install(str(f))
    assert f.read_text() == "{not json"
