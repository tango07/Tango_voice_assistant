"""Where the Anthropic API key lives when you use the Tango.app (the macOS Keychain, not a text file)."""
from __future__ import annotations

import subprocess
import sys

SERVICE = "tango-anthropic-key"
ACCOUNT = "tango"


def get_key() -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-w"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def set_key(key: str) -> None:
    # `security` has no way to read the secret from stdin, so it is briefly visible to this user's `ps`.
    subprocess.run(["security", "add-generic-password", "-a", ACCOUNT, "-s", SERVICE, "-w", key, "-U"],
                   check=True, capture_output=True, timeout=10)


def delete_key() -> None:
    subprocess.run(["security", "delete-generic-password", "-s", SERVICE], capture_output=True, timeout=10)


def looks_like_key(key: str) -> bool:
    return key.startswith("sk-") and len(key) > 20 and " " not in key


def verify_key(key: str, base_url: str | None = None, client=None) -> tuple[bool | None, str]:
    """(True, ok) if the key works, (False, why) if it was rejected, (None, why) if we could not tell (offline)."""
    if not looks_like_key(key):
        return False, "That doesn't look like an Anthropic API key (it should start with sk-ant-)."
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic(api_key=key, **({"base_url": base_url} if base_url else {}))
        client.models.list(limit=1)
        return True, "Key verified."
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status_code", None) or getattr(e, "status", None)
        if status in (401, 403):
            return False, "Anthropic rejected that key. Check it and try again."
        return None, f"Couldn't check the key right now ({type(e).__name__}); saved anyway."
