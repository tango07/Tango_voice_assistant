"""Start Tango.app when you log in, using a per-user LaunchAgent (no admin rights needed)."""
from __future__ import annotations

import os
import plistlib

LABEL = "local.tango.assistant"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")


def is_enabled(plist: str = PLIST) -> bool:
    return os.path.exists(plist)


def enable(app_path: str, plist: str = PLIST) -> None:
    os.makedirs(os.path.dirname(plist), exist_ok=True)
    data = {"Label": LABEL, "ProgramArguments": ["/usr/bin/open", "-a", app_path], "RunAtLoad": True}
    with open(plist, "wb") as f:
        plistlib.dump(data, f)


def disable(plist: str = PLIST) -> None:
    try:
        os.remove(plist)
    except FileNotFoundError:
        pass
