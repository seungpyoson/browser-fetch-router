import math
import signal

import pytest


@pytest.mark.parametrize("seconds", [0, -1, 0.5, math.nan, True, "1"])
def test_fail_if_blocked_rejects_bad_seconds_before_installing_handler(
    fail_if_blocked,
    seconds,
):
    before = signal.getsignal(signal.SIGALRM)

    with pytest.raises(ValueError, match="positive whole number"):
        with fail_if_blocked(seconds):
            pytest.fail("body must not run")

    assert signal.getsignal(signal.SIGALRM) is before
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_fail_if_blocked_refuses_to_replace_a_running_timer(fail_if_blocked):
    with fail_if_blocked(5):
        handler = signal.getsignal(signal.SIGALRM)
        with pytest.raises(RuntimeError, match="another SIGALRM timer"):
            with fail_if_blocked(1):
                pytest.fail("body must not run")
        # The outer guard's handler and timer are untouched.
        assert signal.getsignal(signal.SIGALRM) is handler
        assert signal.getitimer(signal.ITIMER_REAL)[0] > 0


def test_fail_if_blocked_restores_handler_and_clears_timer(fail_if_blocked):
    before = signal.getsignal(signal.SIGALRM)

    with fail_if_blocked(5):
        assert signal.getsignal(signal.SIGALRM) is not before
        assert signal.getitimer(signal.ITIMER_REAL)[0] > 0

    assert signal.getsignal(signal.SIGALRM) is before
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
