import os

import pytest


@pytest.fixture(autouse=True)
def _no_user_settings(monkeypatch, tmp_path):
    """Tests must not pick up the owner's tango_settings.json."""
    monkeypatch.setenv("TANGO_SETTINGS", str(tmp_path / "no_settings.json"))
