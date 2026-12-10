"""Shared test fixtures for browser_fetch_router tests."""
import signal
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

# Project root is two directories up from this conftest.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_fetch_router.env_allowlist import KNOWN_PROVIDER_KEYS  # noqa: E402

# Agent home overrides read by install_agent; when set they would point
# installs at the real agent directories instead of the per-test HOME.
AGENT_HOME_VARS = ("CODEX_HOME", "GEMINI_HOME", "KIMI_HOME", "OPENCODE_HOME", "PI_HOME")


@pytest.fixture(autouse=True)
def _isolate_user_state(tmp_path_factory, monkeypatch):
    """Keep every test away from the real user's state and credentials.

    State, cache and config paths all derive from HOME, so a per-test HOME
    stops a test that forgets its own isolation from writing to the real
    cost ledger, token buckets, cache or audit log. Real provider keys are
    removed so no test can make a real paid call; a test that needs a key
    sets a fake one itself. Agent home overrides are removed so installs
    resolve under the per-test HOME. Tests that set HOME themselves still
    override this one."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    for name in (*KNOWN_PROVIDER_KEYS, *AGENT_HOME_VARS):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fail_if_blocked():
    """Context manager that fails the test if its body blocks too long.

    For tests that hold a lock and expect a bounded wait: if the bound
    regresses, the blocked call would otherwise hang the whole run. SIGALRM
    interrupts the blocking syscall and the handler's AssertionError
    propagates out of it (PEP 475). It refuses to run inside another
    SIGALRM timer (nesting, or pytest-timeout's signal method) rather than
    silently replacing and then clearing that timer."""

    @contextmanager
    def guard(seconds: int = 5):
        # signal.alarm takes whole seconds; bool is an int but never meant.
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise ValueError(
                f"fail_if_blocked needs a positive whole number of seconds, got {seconds!r}"
            )
        if signal.getitimer(signal.ITIMER_REAL)[0] > 0:
            raise RuntimeError("fail_if_blocked cannot run inside another SIGALRM timer")

        def _blocked(_signum, _frame):
            raise AssertionError(f"call blocked for more than {seconds}s")

        previous = signal.signal(signal.SIGALRM, _blocked)
        try:
            signal.alarm(seconds)
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    return guard
