"""Register Tango as a connector in AgentDesk.

    python -m tango.install_agentdesk            add / update the "tango" connector
    python -m tango.install_agentdesk --remove   take it out again
    python -m tango.install_agentdesk --print    show what would be written

AgentDesk reads ~/.agentdesk/mcp.json (same format as Claude Desktop). Other connectors in the
file are left alone and the old file is kept as mcp.json.bak. Restart AgentDesk afterwards.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def entry() -> dict:
    return {
        "command": sys.executable,  # the venv's python, so the `mcp` package is found
        "args": ["-m", "tango.mcp_server"],
        "env": {"PYTHONPATH": PROJECT_DIR},
    }


def install(path: str | None = None, remove: bool = False) -> str:
    path = path or os.path.expanduser("~/.agentdesk/mcp.json")
    cfg: dict = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            try:
                cfg = json.load(f)
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path} is not valid JSON ({e}); fix or move it first. Nothing was changed.")
        shutil.copy2(path, path + ".bak")
    servers = cfg.setdefault("mcpServers", {})
    if remove:
        if servers.pop("tango", None) is None:
            return "Tango was not installed in AgentDesk."
    else:
        servers["tango"] = entry()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)  # the file can hold tokens for other connectors
    os.replace(tmp, path)
    return ("Removed Tango from" if remove else "Installed Tango in") + f" {path}. Restart AgentDesk."


def main() -> None:
    ap = argparse.ArgumentParser(prog="tango.install_agentdesk")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--print", action="store_true", dest="show")
    args = ap.parse_args()
    if args.show:
        print(json.dumps({"mcpServers": {"tango": entry()}}, indent=2))
        return
    try:
        import mcp  # noqa: F401
    except ImportError:
        if not args.remove:
            raise SystemExit("The 'mcp' package is missing (it needs Python 3.10+). Run: bash setup.sh")
    print(install(remove=args.remove))


if __name__ == "__main__":
    main()
