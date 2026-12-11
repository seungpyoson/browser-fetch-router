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
    override this one.

    BFR_SESSION_ID starts unset in every test. A CLI call without it writes
    a generated id into os.environ, and paid paths refuse generated ids, so
    a leaked one would make results depend on test order. setenv records
    the caller's value for undo before delenv removes it, so teardown
    restores it even after such a write. Tests that need an id set one."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    for name in (*KNOWN_PROVIDER_KEYS, *AGENT_HOME_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BFR_SESSION_ID", "isolated")
    monkeypatch.delenv("BFR_SESSION_ID")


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


class _PlainFloatSum:
    """SQLite's SUM before 3.43: REAL values added in order in binary
    floating point. 3.43 switched to Kahan-Babuska-Neumaier summation."""

    def __init__(self):
        self.total = None

    def step(self, value):
        if isinstance(value, (int, float)):
            self.total = (0.0 if self.total is None else self.total) + value

    def finalize(self):
        return self.total


@pytest.fixture
def emulate_plain_float_sum(monkeypatch):
    """Call to make every cost.db connection cost.py opens use SQLite's SUM
    from before 3.43, so cap tests do not depend on the local SQLite.
    Under it, 49 rows of 0.001 sum to 0.04900000000000004."""
    from browser_fetch_router import cost

    def apply():
        real_connect = cost._connect

        @contextmanager
        def connect(path, **kwargs):
            with real_connect(path, **kwargs) as conn:
                conn.create_aggregate("SUM", 1, _PlainFloatSum)
                yield conn

        monkeypatch.setattr(cost, "_connect", connect)

    return apply
