"""Shared test fixtures for browser_fetch_router tests."""
import sys
from pathlib import Path

import pytest

# Project root is two directories up from this conftest.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_fetch_router.env_allowlist import KNOWN_PROVIDER_KEYS  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_user_state(tmp_path_factory, monkeypatch):
    """Keep every test away from the real user's state and credentials.

    State, cache and config paths all derive from HOME, so a per-test HOME
    stops a test that forgets its own isolation from writing to the real
    cost ledger, token buckets, cache or audit log. Real provider keys are
    removed so no test can make a real paid call; a test that needs a key
    sets a fake one itself. Tests that set HOME themselves still override
    this one."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    for name in KNOWN_PROVIDER_KEYS:
        monkeypatch.delenv(name, raising=False)
