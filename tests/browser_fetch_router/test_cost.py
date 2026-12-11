import decimal
import multiprocessing
import sqlite3
import stat
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from browser_fetch_router.cost import CostLedger


def _hold_sentinel(path: str, ready, release) -> None:
    from browser_fetch_router.paths import SentinelLock

    with SentinelLock(Path(path)):
        ready.set()
        release.wait(timeout=5.0)


def _construct_cost_store(path: str, kind: str, results) -> None:
    from browser_fetch_router.cost import CostLedger, TokenBucket

    try:
        if kind == "ledger":
            CostLedger(Path(path))
        else:
            TokenBucket(
                Path(path),
                "jina-reader-auth",
                capacity=20,
                refill_seconds=60,
            )
    except Exception as exc:  # pragma: no cover - asserted in parent process
        results.put((type(exc).__name__, str(exc)))
    else:
        results.put(None)


def _consume_shared_bucket(path: str, ready, start, results) -> None:
    from browser_fetch_router.cost import TokenBucket

    bucket = TokenBucket(
        Path(path),
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    ready.put(True)
    start.wait(timeout=5.0)
    try:
        results.put(bucket.consume(now=100.0))
    except Exception as exc:  # pragma: no cover - asserted in parent process
        results.put((type(exc).__name__, str(exc)))


def test_cost_cap_blocks_second_charge(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    assert ledger.reserve(
        "session-1",
        "parallel",
        0.04,
        request_cap=0.05,
        session_cap=0.05,
        daily_cap=1.00,
    )
    assert not ledger.reserve(
        "session-1",
        "parallel",
        0.02,
        request_cap=0.05,
        session_cap=0.05,
        daily_cap=1.00,
    )


def test_request_cap_blocks_oversized_charge(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    assert not ledger.reserve(
        "s1", "parallel", 0.10, request_cap=0.05, session_cap=1.00, daily_cap=10.00
    )


def test_daily_cap_blocks_across_sessions(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    assert ledger.reserve(
        "s1", "parallel", 0.04, request_cap=0.05, session_cap=0.05, daily_cap=0.05
    )
    # New session, but daily cap exhausted.
    assert not ledger.reserve(
        "s2", "parallel", 0.02, request_cap=0.05, session_cap=0.05, daily_cap=0.05
    )


def test_release_rolls_back_reservation(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    handle = ledger.reserve(
        "s1", "parallel", 0.04, request_cap=0.05, session_cap=0.05, daily_cap=1.00
    )
    assert handle is not False
    ledger.release(handle)
    # After release, room exists again.
    assert ledger.reserve(
        "s1", "parallel", 0.04, request_cap=0.05, session_cap=0.05, daily_cap=1.00
    )


def test_session_cap_lockout_persists(tmp_path):
    """Once a session blows the session cap, subsequent reservations are
    locked out via paid_disabled_sessions even if a release would free room."""
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    # First reservation fills near the cap.
    assert ledger.reserve(
        "s1", "parallel", 0.04, request_cap=0.05, session_cap=0.05, daily_cap=10.0
    )
    # Second reservation tries to exceed cap → blocked AND session marked.
    assert not ledger.reserve(
        "s1", "parallel", 0.04, request_cap=0.05, session_cap=0.05, daily_cap=10.0
    )
    assert ledger.is_paid_disabled("s1")
    # Even a tiny later charge is now blocked for this session.
    assert not ledger.reserve(
        "s1", "parallel", 0.001, request_cap=0.05, session_cap=10.0, daily_cap=10.0
    )


def test_disable_session_blocks_future_reservations(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")

    ledger.disable_session("s1", "provider_overrun")

    assert ledger.is_paid_disabled("s1")
    assert not ledger.reserve(
        "s1", "browser-use-cloud", 0.01, request_cap=0.25, session_cap=1.0, daily_cap=10.0
    )


HOSTED_POOL = frozenset({"browserbase", "browser-use-cloud"})
PARALLEL_POOL = frozenset({"parallel"})


def test_pooled_reservation_ignores_other_pool_rows(tmp_path):
    """Rows outside the pool count toward neither the session nor the daily total."""
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    assert ledger.reserve(
        "s1",
        "parallel",
        0.5,
        request_cap=0.5,
        session_cap=0.5,
        daily_cap=0.5,
        pool=PARALLEL_POOL,
        session_lockout=False,
    )

    # Same session and day: hosted totals are still zero, so a full-cap
    # hosted reservation fits.
    assert ledger.reserve(
        "s1",
        "browser-use-cloud",
        0.25,
        request_cap=0.25,
        session_cap=0.25,
        daily_cap=0.25,
        pool=HOSTED_POOL,
    )
    assert not ledger.is_paid_disabled("s1")

    # An unpooled reservation still counts every row (0.75 total).
    assert not ledger.reserve(
        "s2", "parallel", 0.01, request_cap=0.01, session_cap=1.0, daily_cap=0.75
    )


def test_pooled_reservation_counts_rows_inside_the_pool(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    assert ledger.reserve(
        "s1",
        "browserbase",
        0.25,
        request_cap=0.25,
        session_cap=0.5,
        daily_cap=10.0,
        pool=HOSTED_POOL,
    )
    assert not ledger.reserve(
        "s1",
        "browser-use-cloud",
        0.25,
        request_cap=0.25,
        session_cap=0.25,
        daily_cap=10.0,
        pool=HOSTED_POOL,
    )
    assert ledger.is_paid_disabled("s1")


def test_reserve_rejects_provider_outside_pool(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    with pytest.raises(ValueError, match="not in pool"):
        ledger.reserve(
            "s1",
            "parallel",
            0.001,
            request_cap=0.001,
            session_cap=0.05,
            daily_cap=0.5,
            pool=HOSTED_POOL,
        )
    assert ledger.session_total("s1") == 0


def test_session_cap_without_lockout_refuses_but_does_not_disable(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    kwargs = dict(
        request_cap=0.25,
        session_cap=0.5,
        daily_cap=10.0,
        pool=PARALLEL_POOL,
        session_lockout=False,
    )
    assert ledger.reserve("s1", "parallel", 0.25, **kwargs)
    assert ledger.reserve("s1", "parallel", 0.25, **kwargs)
    assert not ledger.reserve("s1", "parallel", 0.25, **kwargs)

    assert not ledger.is_paid_disabled("s1")
    # Hosted reservations in the same session are not locked out.
    assert ledger.reserve(
        "s1",
        "browserbase",
        0.25,
        request_cap=0.25,
        session_cap=0.25,
        daily_cap=10.0,
        pool=HOSTED_POOL,
    )


def test_reservation_without_lockout_ignores_existing_lockout(tmp_path):
    ledger = CostLedger(tmp_path / "cost.sqlite3")
    ledger.disable_session("s1", "provider_overrun")

    assert ledger.reserve(
        "s1",
        "parallel",
        0.001,
        request_cap=0.001,
        session_cap=0.05,
        daily_cap=0.5,
        pool=PARALLEL_POOL,
        session_lockout=False,
    )
    # The lockout itself is untouched for lockout-honouring callers.
    assert ledger.is_paid_disabled("s1")
    assert not ledger.reserve(
        "s1",
        "browserbase",
        0.01,
        request_cap=0.25,
        session_cap=1.0,
        daily_cap=10.0,
        pool=HOSTED_POOL,
    )


# --- Task 12: token bucket + circuit breaker -------------------------------


def test_token_bucket_is_shared_across_instances(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    a = TokenBucket(tmp_path / "rate.sqlite3", "reddit-json", capacity=1, refill_seconds=2)
    b = TokenBucket(tmp_path / "rate.sqlite3", "reddit-json", capacity=1, refill_seconds=2)
    # Drain the shared bucket via a; b sees zero.
    assert a.consume(now=100.0)
    assert not b.consume(now=100.0)


def test_token_bucket_refills_with_time(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    bucket = TokenBucket(tmp_path / "rate.sqlite3", "fxtwitter", capacity=1, refill_seconds=1)
    assert bucket.consume(now=100.0)
    assert not bucket.consume(now=100.5)
    # After full refill window, a token is available.
    assert bucket.consume(now=101.5)


def test_circuit_breaker_opens_after_failures(tmp_path):
    from browser_fetch_router.cost import CircuitBreaker

    cb = CircuitBreaker(tmp_path / "rate.sqlite3", "s1", "parallel")
    assert not cb.is_open()
    cb.record_failure()
    cb.record_failure()
    assert not cb.is_open()
    cb.record_failure()  # third failure → open
    assert cb.is_open()


def test_circuit_breaker_clears_on_success(tmp_path):
    from browser_fetch_router.cost import CircuitBreaker

    cb = CircuitBreaker(tmp_path / "rate.sqlite3", "s1", "parallel")
    cb.record_failure()
    cb.record_failure()
    cb.record_success()
    cb.record_failure()
    cb.record_failure()
    # Only 2 failures since last success → still closed.
    assert not cb.is_open()


def test_circuit_breaker_is_session_scoped(tmp_path):
    from browser_fetch_router.cost import CircuitBreaker

    cb1 = CircuitBreaker(tmp_path / "rate.sqlite3", "s1", "parallel")
    cb2 = CircuitBreaker(tmp_path / "rate.sqlite3", "s2", "parallel")
    cb1.record_failure()
    cb1.record_failure()
    cb1.record_failure()
    assert cb1.is_open()
    assert not cb2.is_open()


# --- External-review (Gemini #2): _connect closes connections deterministically


def test_connect_is_contextmanager_and_closes_after_with_block(tmp_path):
    """Regression for Gemini #2. `with sqlite3.connect(...) as conn:` does
    NOT close the connection — sqlite3's __exit__ only commits/rollbacks.
    Across many invocations that leaks file descriptors. The fix wraps
    `_connect` in @contextmanager so __exit__ forces close()."""
    import sqlite3

    import pytest

    from browser_fetch_router import cost

    db = tmp_path / "ledger.sqlite3"
    cm = cost._connect(db)
    assert hasattr(cm, "__enter__")
    assert hasattr(cm, "__exit__")
    with cm as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
        held = conn
    # After exit, the connection must be closed — using it raises.
    with pytest.raises(sqlite3.ProgrammingError):
        held.execute("SELECT 1")


def test_many_ledger_operations_do_not_accumulate_state(tmp_path):
    """Light proof that the contextmanager pattern works across repeated
    open/close cycles. Doesn't measure FDs directly (would be flaky on CI)
    — exercises reserve/release/session_total many times to confirm none
    of them leave stale state behind."""
    ledger = CostLedger(tmp_path / "ledger.sqlite3")
    for i in range(50):
        h = ledger.reserve(
            f"sess-{i}", "parallel", 0.001,
            request_cap=0.05, session_cap=0.05, daily_cap=10.0,
        )
        assert h
        ledger.release(h)
        assert ledger.session_total(f"sess-{i}") == 0.0


def test_sentinel_lock_supports_bounded_acquisition(tmp_path):
    from browser_fetch_router.paths import SentinelLock

    context = multiprocessing.get_context("fork")
    ready = context.Event()
    release = context.Event()
    lock_path = tmp_path / "held.lock"
    process = context.Process(
        target=_hold_sentinel,
        args=(str(lock_path), ready, release),
    )
    process.start()
    assert ready.wait(timeout=2.0)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="sentinel_lock_timeout"):
            with SentinelLock(lock_path, timeout_seconds=0.2):
                pass
        assert time.monotonic() - started < 1.0
    finally:
        release.set()
        process.join(timeout=2.0)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2.0)


def test_sentinel_lock_keeps_existing_blocking_context_contract(tmp_path):
    from browser_fetch_router.paths import SentinelLock

    lock_path = tmp_path / "blocking.lock"
    with SentinelLock(lock_path):
        assert lock_path.exists()


def test_cost_store_initializer_deadline_includes_held_sentinel(tmp_path):
    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    lock_path = db_path.with_name(f".{db_path.name}.init.lock")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    release = context.Event()
    process = context.Process(
        target=_hold_sentinel,
        args=(str(lock_path), ready, release),
    )
    process.start()
    assert ready.wait(timeout=2.0)
    try:
        started = time.monotonic()
        with pytest.raises(
            cost.CostStoreUnavailable,
            match="cost_store_unavailable",
        ):
            cost._initialize_cost_store(db_path, timeout_seconds=0.2)
        assert time.monotonic() - started < 1.0
    finally:
        release.set()
        process.join(timeout=2.0)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2.0)


def test_mixed_cost_store_cold_start_is_cross_process_safe(tmp_path):
    db_path = tmp_path / "private" / "cost.db"
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    processes = [
        context.Process(
            target=_construct_cost_store,
            args=(str(db_path), "ledger" if index % 2 == 0 else "bucket", results),
        )
        for index in range(16)
    ]

    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=10.0)

    assert all(not process.is_alive() for process in processes)
    assert [results.get(timeout=1.0) for _ in processes] == [None] * len(processes)
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {"costs", "token_buckets"} <= tables


@pytest.mark.parametrize("storage_shape", ["corrupt_file", "directory"])
def test_cost_store_initialization_uses_static_unavailable_error(
    tmp_path,
    storage_shape,
):
    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    if storage_shape == "corrupt_file":
        db_path.write_bytes(b"not a sqlite database")
    else:
        db_path.mkdir()

    started = time.monotonic()
    with pytest.raises(
        cost.CostStoreUnavailable,
        match=r"\Acost_store_unavailable\Z",
    ) as caught:
        cost.TokenBucket(
            db_path,
            "jina-reader-auth",
            capacity=20,
            refill_seconds=60,
        )
    assert time.monotonic() - started < 10.5
    assert caught.value.reason == "ledger_unavailable"


def test_cost_store_initializer_fails_if_combined_stages_exceed_deadline(
    monkeypatch,
    tmp_path,
):
    from browser_fetch_router import cost

    ticks = iter((0.0, 0.02, 0.04, 0.06, 0.08, 0.10))
    monkeypatch.setattr(cost.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(cost, "ensure_private_dir", lambda _path: None)

    class ImmediateLock:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    @contextmanager
    def immediate_connection(*_args, **_kwargs):
        yield object()

    monkeypatch.setattr(cost, "SentinelLock", ImmediateLock)
    monkeypatch.setattr(cost, "_connect", immediate_connection)
    monkeypatch.setattr(cost, "_ensure_schema", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cost.os, "chmod", lambda *_args, **_kwargs: None)

    with pytest.raises(cost.CostStoreUnavailable, match="cost_store_unavailable"):
        cost._initialize_cost_store(
            tmp_path / "cost.db",
            timeout_seconds=0.05,
        )


@pytest.mark.parametrize("operation", ["consume", "retry_after_seconds"])
def test_token_bucket_storage_failures_use_static_unavailable_error(
    tmp_path,
    operation,
):
    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    bucket = cost.TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    db_path.write_bytes(b"not a sqlite database")

    with pytest.raises(
        cost.CostStoreUnavailable,
        match=r"\Acost_store_unavailable\Z",
    ) as caught:
        getattr(bucket, operation)(now=100.0)
    assert caught.value.reason == "ledger_unavailable"


@pytest.mark.parametrize("operation", ["consume", "retry_after_seconds"])
@pytest.mark.parametrize(
    ("column", "bad_value"),
    [
        ("tokens", "not-a-number"),
        ("tokens", None),
        ("tokens", float("nan")),
        ("tokens", float("inf")),
        ("tokens", float("-inf")),
        ("tokens", -0.01),
        ("tokens", 20.01),
        ("updated_at", "not-a-number"),
        ("updated_at", None),
        ("updated_at", float("nan")),
        ("updated_at", float("inf")),
        ("updated_at", float("-inf")),
    ],
)
def test_token_bucket_rejects_invalid_logical_rows(
    tmp_path,
    operation,
    column,
    bad_value,
):
    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE token_buckets(provider TEXT PRIMARY KEY, tokens, updated_at)"
        )
        values = {
            "provider": "jina-reader-auth",
            "tokens": 0.0,
            "updated_at": 100.0,
        }
        values[column] = bad_value
        connection.execute(
            "INSERT INTO token_buckets(provider, tokens, updated_at) VALUES (?, ?, ?)",
            (values["provider"], values["tokens"], values["updated_at"]),
        )

    bucket = cost.TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )

    with pytest.raises(
        cost.CostStoreUnavailable,
        match=r"\Acost_store_unavailable\Z",
    ) as caught:
        getattr(bucket, operation)(now=100.0)
    assert caught.value.reason == "ledger_unavailable"


def test_jina_auth_bucket_shares_state_and_refills_continuously(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    db_path = tmp_path / "cost.db"
    first = TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    second = TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )

    assert [first.consume(now=100.0) for _ in range(20)] == [True] * 20
    assert not second.consume(now=100.0)
    assert second.retry_after_seconds(now=100.0) == pytest.approx(3.0)
    assert second.consume(now=103.0)


def test_jina_auth_bucket_spend_is_atomic_across_processes(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    db_path = tmp_path / "cost.db"
    TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    context = multiprocessing.get_context("fork")
    ready = context.Queue()
    start = context.Event()
    results = context.Queue()
    processes = [
        context.Process(
            target=_consume_shared_bucket,
            args=(str(db_path), ready, start, results),
        )
        for _ in range(32)
    ]

    for process in processes:
        process.start()
    for _ in processes:
        assert ready.get(timeout=5.0) is True
    start.set()
    for process in processes:
        process.join(timeout=10.0)

    assert all(not process.is_alive() for process in processes)
    outcomes = [results.get(timeout=1.0) for _ in processes]
    assert all(isinstance(outcome, bool) for outcome in outcomes)
    assert outcomes.count(True) == 20
    assert outcomes.count(False) == 12


def test_jina_auth_bucket_clamps_backward_and_forward_clock_changes(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    bucket = TokenBucket(
        tmp_path / "cost.db",
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    assert [bucket.consume(now=100.0) for _ in range(20)] == [True] * 20

    assert not bucket.consume(now=90.0)
    retry_after = bucket.retry_after_seconds(now=90.0)
    assert retry_after == pytest.approx(13.0)
    assert bucket.consume(now=90.0 + retry_after)

    assert [bucket.consume(now=10_000.0) for _ in range(20)] == [True] * 20
    assert not bucket.consume(now=10_000.0)

    # A correction back to the prior epoch cannot freeze the limiter until the
    # erroneous future timestamp arrives again. Recovery is fail-closed for at
    # most one refill window plus the next-token delay.
    assert not bucket.consume(now=103.0)
    corrected_retry = bucket.retry_after_seconds(now=103.0)
    assert corrected_retry == pytest.approx(63.0)
    assert bucket.consume(now=103.0 + corrected_retry)


# --- reserve_metered: rate token and ledger row in one transaction ----------


def _metered_store(tmp_path, *, capacity=10):
    from browser_fetch_router.cost import TokenBucket

    db_path = tmp_path / "cost.db"
    ledger = CostLedger(db_path)
    bucket = TokenBucket(db_path, "parallel", capacity=capacity, refill_seconds=60)
    return db_path, ledger, bucket


def _rows(db_path):
    from contextlib import closing

    with closing(sqlite3.connect(db_path)) as conn:
        costs = conn.execute(
            "SELECT session_id, provider, estimated_cost_usd FROM costs"
        ).fetchall()
        bucket = conn.execute(
            "SELECT tokens, updated_at FROM token_buckets WHERE provider = 'parallel'"
        ).fetchone()
    return costs, bucket


def _reserve_metered(ledger, bucket, session_id="s1", **overrides):
    kwargs = {
        "bucket": bucket,
        "request_cap": 0.001,
        "session_cap": 0.05,
        "daily_cap": 0.50,
        "pool": frozenset({"parallel"}),
        "session_lockout": False,
        "now": 100.0,
    }
    kwargs.update(overrides)
    return ledger.reserve_metered(session_id, "parallel", 0.001, **kwargs)


def test_reserve_metered_takes_token_and_writes_row(tmp_path):
    db_path, ledger, bucket = _metered_store(tmp_path)

    outcome = _reserve_metered(ledger, bucket)

    assert outcome.status == "reserved"
    assert isinstance(outcome.audit_id, str) and outcome.audit_id
    assert outcome.retry_after_seconds is None
    assert _rows(db_path) == ([("s1", "parallel", 0.001)], (9.0, 100.0))


def test_reserve_metered_rate_limited_writes_no_row(tmp_path):
    db_path, ledger, bucket = _metered_store(tmp_path, capacity=1)
    assert _reserve_metered(ledger, bucket).status == "reserved"

    outcome = _reserve_metered(ledger, bucket)

    assert outcome.status == "rate_limited"
    assert outcome.audit_id is None
    # One token short at 1 token per 60 seconds.
    assert outcome.retry_after_seconds == 60.0
    assert _rows(db_path) == ([("s1", "parallel", 0.001)], (0.0, 100.0))


def test_reserve_metered_rate_limit_keeps_clock_correction(tmp_path):
    db_path, ledger, bucket = _metered_store(tmp_path)
    # The clock ran fast: a burst drains the bucket at a future time.
    for _ in range(10):
        assert _reserve_metered(ledger, bucket, now=10_000.0).status == "reserved"
    assert _reserve_metered(ledger, bucket, now=10_000.0).status == "rate_limited"

    # After the clock is corrected, the refusal clamps the stored timestamp
    # to one refill window ahead and saves that clamp.
    refused = _reserve_metered(ledger, bucket, now=103.0)
    assert refused.status == "rate_limited"
    assert refused.retry_after_seconds == pytest.approx(66.0)
    assert _rows(db_path)[1] == (0.0, 163.0)

    # The returned delay is actionable: the retry succeeds.
    retried = _reserve_metered(
        ledger,
        bucket,
        now=103.0 + refused.retry_after_seconds,
    )
    assert retried.status == "reserved"
    assert len(_rows(db_path)[0]) == 11


@pytest.mark.parametrize(
    "overrides",
    [
        {"session_cap": 0.0},
        {"session_cap": 0.0, "session_lockout": True},
        {"daily_cap": 0.0},
        {"request_cap": 0.0},
    ],
    ids=["session-cap", "session-cap-lockout", "daily-cap", "request-cap"],
)
def test_reserve_metered_cap_refusal_spends_no_token(tmp_path, overrides):
    db_path, ledger, bucket = _metered_store(tmp_path)
    assert bucket.consume(now=100.0)
    assert _rows(db_path) == ([], (9.0, 100.0))

    outcome = _reserve_metered(ledger, bucket, **overrides)

    assert outcome.status == "cost_cap_exceeded"
    assert outcome.audit_id is None
    assert _rows(db_path) == ([], (9.0, 100.0))


def test_reserve_metered_rejects_bucket_in_another_store(tmp_path):
    from browser_fetch_router.cost import TokenBucket

    ledger = CostLedger(tmp_path / "ledger.db")
    bucket = TokenBucket(
        tmp_path / "other.db",
        "parallel",
        capacity=10,
        refill_seconds=60,
    )

    with pytest.raises(ValueError, match="is not this ledger's store"):
        _reserve_metered(ledger, bucket)


@pytest.mark.parametrize("metered", [True, False], ids=["reserve_metered", "reserve"])
def test_mirror_failure_rolls_back_reservation(tmp_path, metered):
    db_path, ledger, bucket = _metered_store(tmp_path)
    assert bucket.consume(now=100.0)
    # A directory where the audit mirror belongs makes the durable append
    # fail with a real OSError after the row is inserted.
    ledger.mirror_path.mkdir()

    with pytest.raises(OSError):
        if metered:
            _reserve_metered(ledger, bucket)
        else:
            ledger.reserve(
                "s1",
                "parallel",
                0.001,
                request_cap=0.001,
                session_cap=0.05,
                daily_cap=0.50,
            )

    assert _rows(db_path) == ([], (9.0, 100.0))


def test_mirror_lock_wait_is_bounded_while_cost_db_is_locked(
    tmp_path,
    monkeypatch,
    fail_if_blocked,
):
    import fcntl
    import os

    import browser_fetch_router.cost as cost

    db_path, ledger, bucket = _metered_store(tmp_path)
    assert bucket.consume(now=100.0)
    ledger.mirror_path.write_bytes(b"")
    monkeypatch.setattr(cost, "MIRROR_LOCK_TIMEOUT_SECONDS", 0.05)
    # Another writer holds the cost.jsonl flock. flock conflicts between
    # separate open file descriptions, so a second fd here stands in for it.
    holder = os.open(ledger.mirror_path, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        started = time.monotonic()
        with fail_if_blocked(), pytest.raises(TimeoutError):
            _reserve_metered(ledger, bucket)
        # Bounded by the mirror timeout, far below sqlite's busy timeout.
        assert time.monotonic() - started < 1.0
        # Rolled back: no row, no token spent, no mirror line.
        assert _rows(db_path) == ([], (9.0, 100.0))
        assert ledger.mirror_path.read_bytes() == b""
        # The cost.db write lock was released: another writer gets through.
        assert bucket.consume(now=100.0)
    finally:
        os.close(holder)

    assert _reserve_metered(ledger, bucket).status == "reserved"
    assert _rows(db_path) == ([("s1", "parallel", 0.001)], (7.0, 100.0))


def _real_busy_error(tmp_path) -> sqlite3.OperationalError:
    db_path = tmp_path / "busy.db"
    holder = sqlite3.connect(db_path, isolation_level=None)
    waiter = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            waiter.execute("BEGIN IMMEDIATE")
        return caught.value
    finally:
        holder.execute("ROLLBACK")
        holder.close()
        waiter.close()


def test_cost_controls_failure_reason_names_each_cause(tmp_path):
    from browser_fetch_router.cost import (
        CostStoreUnavailable,
        cost_controls_failure_reason,
    )
    from browser_fetch_router.paths import AppendLockTimeout

    # CostStoreUnavailable carries its own reason.
    assert (
        cost_controls_failure_reason(CostStoreUnavailable("ledger_unavailable"))
        == "ledger_unavailable"
    )
    assert cost_controls_failure_reason(CostStoreUnavailable("ledger_busy")) == "ledger_busy"
    assert cost_controls_failure_reason(_real_busy_error(tmp_path)) == "ledger_busy"
    # A sqlite error that is not BUSY or LOCKED needs repair, not a retry.
    assert (
        cost_controls_failure_reason(sqlite3.DatabaseError("file is not a database"))
        == "ledger_unavailable"
    )
    assert cost_controls_failure_reason(AppendLockTimeout()) == "mirror_lock_timeout"
    # Only the mirror lock's own exception type is a lock timeout; the
    # message of any other OSError (which may hold a path) is not read,
    # even when it matches.
    assert (
        cost_controls_failure_reason(TimeoutError("append_lock_timeout"))
        == "mirror_io_error"
    )
    assert cost_controls_failure_reason(TimeoutError("other")) == "mirror_io_error"
    assert (
        cost_controls_failure_reason(IsADirectoryError(21, "Is a directory", "/x/cost.jsonl"))
        == "mirror_io_error"
    )


def test_cost_controls_failure_reason_rejects_unknown_causes():
    from browser_fetch_router.cost import cost_controls_failure_reason

    with pytest.raises(TypeError, match="ValueError"):
        cost_controls_failure_reason(ValueError("bad cap"))


# --- Clock reads happen under the cost.db write lock -------------------------

_BEFORE_MIDNIGHT = datetime(2027, 1, 15, 23, 59, 59, 900_000, tzinfo=UTC).timestamp()
_AFTER_MIDNIGHT = datetime(2027, 1, 16, 0, 0, 0, 100_000, tzinfo=UTC).timestamp()


class _WallClock:
    """Stands in for the `time` module inside cost.py: wall-clock reads
    return `now`; everything else (monotonic deadlines, sleep) is real."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


class _LockCrossesMidnight:
    """A cost.db connection whose BEGIN IMMEDIATE returns after midnight:
    the wait for the write lock crossed into the next UTC day."""

    def __init__(self, conn, clock):
        self._conn = conn
        self._clock = clock

    def execute(self, sql, *params):
        cursor = self._conn.execute(sql, *params)
        if sql == "BEGIN IMMEDIATE":
            self._clock.now = _AFTER_MIDNIGHT
        return cursor

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _set_cost_wall_clock(monkeypatch, now):
    """Make cost.py's wall clock, both `time.time()` and `datetime.now`,
    read the returned clock's `now`."""
    from browser_fetch_router import cost

    clock = _WallClock(now)

    class ClockDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.now, tz)

    monkeypatch.setattr(cost, "time", clock)
    monkeypatch.setattr(cost, "datetime", ClockDatetime)
    return clock


def _cross_midnight_on_lock(monkeypatch):
    """Make cost.py's wall clock read 23:59:59.9 UTC until a cost.db write
    lock is taken and 00:00:00.1 the next day from then on. Construct
    stores before calling this."""
    from browser_fetch_router import cost

    clock = _set_cost_wall_clock(monkeypatch, _BEFORE_MIDNIGHT)
    real_connect = cost._connect

    @contextmanager
    def connect(path, **kwargs):
        with real_connect(path, **kwargs) as conn:
            yield _LockCrossesMidnight(conn, clock)

    monkeypatch.setattr(cost, "_connect", connect)


def _seed_cost_row(db_path, *, session_id, day, amount):
    from contextlib import closing

    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO costs(audit_id, session_id, day, provider, estimated_cost_usd, created_at) "
            "VALUES (?, ?, ?, 'parallel', ?, ?)",
            (f"seed-{session_id}-{day}", session_id, day, amount, f"{day}T12:00:00+00:00"),
        )


@pytest.mark.parametrize("metered", [True, False], ids=["reserve_metered", "reserve"])
@pytest.mark.parametrize(
    ("full_day", "expected"),
    [("2027-01-15", "reserved"), ("2027-01-16", "cost_cap_exceeded")],
    ids=["previous-day-full", "new-day-full"],
)
def test_reservation_checks_and_charges_the_day_the_lock_is_taken(
    tmp_path,
    monkeypatch,
    metered,
    full_day,
    expected,
):
    """Finding: the UTC day was read before BEGIN IMMEDIATE. A lock wait
    across midnight then checked and charged the previous day's budget."""
    import json
    from contextlib import closing

    db_path, ledger, bucket = _metered_store(tmp_path)
    # Another session already spent the whole daily cap on `full_day`.
    _seed_cost_row(db_path, session_id="other", day=full_day, amount=0.001)
    _cross_midnight_on_lock(monkeypatch)

    caps = {"request_cap": 0.001, "session_cap": 0.05, "daily_cap": 0.001}
    if metered:
        outcome = _reserve_metered(ledger, bucket, "s1", now=None, **caps).status
    else:
        reserved = ledger.reserve("s1", "parallel", 0.001, **caps)
        outcome = "reserved" if reserved else "cost_cap_exceeded"

    assert outcome == expected
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT day, created_at FROM costs WHERE session_id = 's1'"
        ).fetchall()
        bucket_row = conn.execute(
            "SELECT updated_at FROM token_buckets WHERE provider = 'parallel'"
        ).fetchone()
    if expected == "reserved":
        assert rows == [("2027-01-16", "2027-01-16T00:00:00.100000+00:00")]
        mirrored = json.loads(ledger.mirror_path.read_text().splitlines()[-1])
        assert (mirrored["day"], mirrored["ts"]) == (
            "2027-01-16",
            "2027-01-16T00:00:00.100000+00:00",
        )
        if metered:
            assert bucket_row == (_AFTER_MIDNIGHT,)
    else:
        assert rows == []


@pytest.mark.parametrize("operation", ["consume", "retry_after_seconds"])
def test_token_bucket_reads_the_clock_after_taking_the_lock(
    tmp_path,
    monkeypatch,
    operation,
):
    from contextlib import closing

    from browser_fetch_router.cost import TokenBucket

    db_path = tmp_path / "cost.db"
    bucket = TokenBucket(db_path, "parallel", capacity=10, refill_seconds=60)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO token_buckets(provider, tokens, updated_at) VALUES ('parallel', 0.0, ?)",
            (_BEFORE_MIDNIGHT,),
        )
    _cross_midnight_on_lock(monkeypatch)

    result = getattr(bucket, operation)()

    # The 0.2 s spent waiting for the lock refills 0.2 * 10 / 60 tokens,
    # leaving 29/30 of a token (5.8 s) to wait for.
    if operation == "consume":
        assert result is False
    else:
        assert result == pytest.approx(5.8)
    with closing(sqlite3.connect(db_path)) as conn:
        tokens, updated_at = conn.execute(
            "SELECT tokens, updated_at FROM token_buckets WHERE provider = 'parallel'"
        ).fetchone()
    assert updated_at == _AFTER_MIDNIGHT
    assert tokens == pytest.approx(0.2 * 10 / 60)


def test_circuit_breaker_opens_from_the_time_the_lock_is_taken(tmp_path, monkeypatch):
    from contextlib import closing

    from browser_fetch_router.cost import CIRCUIT_BREAKER_OPEN_SECONDS, CircuitBreaker

    db_path = tmp_path / "cost.db"
    breaker = CircuitBreaker(db_path, "s1", "parallel")
    # Two failures already recorded; the next one opens the breaker.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO circuit_breakers(session_id, provider, consecutive_failures, opened_until) "
            "VALUES ('s1', 'parallel', 2, NULL)"
        )
    _cross_midnight_on_lock(monkeypatch)

    assert breaker.record_failure() is True
    with closing(sqlite3.connect(db_path)) as conn:
        (opened_until,) = conn.execute(
            "SELECT opened_until FROM circuit_breakers WHERE session_id = 's1'"
        ).fetchone()
    assert opened_until == _AFTER_MIDNIGHT + CIRCUIT_BREAKER_OPEN_SECONDS


# --- Ledger amounts are validated when caps read them ------------------------

_LEDGER_DAY = "2027-01-16"


def _ledger_with_amount(tmp_path, monkeypatch, *, session_id, day, provider, amount):
    """A metered store whose costs table holds one row with `amount`.

    The table is created first without NOT NULL, as an older or damaged
    store could be, so NULL can be stored too. cost.py's clock reads
    `_LEDGER_DAY`."""
    from contextlib import closing

    db_path = tmp_path / "cost.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "CREATE TABLE costs (audit_id TEXT PRIMARY KEY, session_id TEXT, day TEXT, "
            "provider TEXT, estimated_cost_usd REAL, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO costs VALUES ('bad-row', ?, ?, ?, ?, '2027-01-16T00:00:00+00:00')",
            (session_id, day, provider, amount),
        )
    db_path, ledger, bucket = _metered_store(tmp_path)
    assert bucket.consume(now=100.0)
    _set_cost_wall_clock(monkeypatch, _AFTER_MIDNIGHT)
    return db_path, ledger, bucket


@pytest.mark.parametrize("metered", [True, False], ids=["reserve_metered", "reserve"])
@pytest.mark.parametrize("scope", ["session", "day"])
@pytest.mark.parametrize(
    "bad_amount",
    ["not-a-number", None, b"\x00", -0.001, float("inf")],
    ids=["text", "null", "blob", "negative", "infinite"],
)
def test_unreadable_amount_in_cap_scope_fails_closed(
    tmp_path,
    monkeypatch,
    metered,
    scope,
    bad_amount,
):
    """Finding: SUM counted a text amount as zero, so an unreadable row
    freed budget. Any row the session or daily cap reads must be a finite,
    non-negative number, or no reservation is made."""
    from browser_fetch_router import cost

    db_path, ledger, bucket = _ledger_with_amount(
        tmp_path,
        monkeypatch,
        # The session scope is this session on any day; the day scope is
        # any session today.
        session_id="s1" if scope == "session" else "other",
        day="2020-01-01" if scope == "session" else _LEDGER_DAY,
        provider="parallel",
        amount=bad_amount,
    )
    before = _rows(db_path)

    with pytest.raises(cost.CostStoreUnavailable):
        if metered:
            _reserve_metered(ledger, bucket, "s1")
        else:
            ledger.reserve(
                "s1",
                "parallel",
                0.001,
                request_cap=0.001,
                session_cap=0.05,
                daily_cap=0.50,
            )

    # Nothing written: no row, no token, no lockout, no mirror line.
    assert _rows(db_path) == before
    assert not ledger.is_paid_disabled("s1")
    assert not ledger.mirror_path.exists()
    with pytest.raises(cost.CostStoreUnavailable):
        if scope == "session":
            ledger.session_total("s1")
        else:
            ledger.daily_total(_LEDGER_DAY)


@pytest.mark.parametrize(
    ("session_id", "day", "provider"),
    [("s1", _LEDGER_DAY, "browser-use-cloud"), ("other", "2020-01-01", "parallel")],
    ids=["other-pool", "other-session-and-day"],
)
def test_unreadable_amount_outside_cap_scope_is_not_read(
    tmp_path,
    monkeypatch,
    session_id,
    day,
    provider,
):
    db_path, ledger, bucket = _ledger_with_amount(
        tmp_path,
        monkeypatch,
        session_id=session_id,
        day=day,
        provider=provider,
        amount="not-a-number",
    )

    assert _reserve_metered(ledger, bucket, "s1").status == "reserved"


def test_plain_float_sum_emulation_drifts(tmp_path, emulate_plain_float_sum):
    """Guards the emulation the cap-count tests rely on: under it, 49 rows
    of 0.001 sum above 0.049."""
    from contextlib import closing

    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    CostLedger(db_path)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO costs VALUES (?, 's1', '2027-01-16', 'parallel', 0.001, 't')",
            [(f"row-{index}",) for index in range(49)],
        )
    emulate_plain_float_sum()

    with cost._connect(db_path) as conn:
        assert conn.execute("SELECT SUM(estimated_cost_usd) FROM costs").fetchone() == (
            0.04900000000000004,
        )


@pytest.mark.parametrize("sqlite_sum", ["native", "plain_float"])
@pytest.mark.parametrize(
    ("scope", "cap_rows"),
    [("session", 50), ("day", 500)],
)
def test_cap_counts_are_exact_for_any_sqlite_sum(
    tmp_path,
    monkeypatch,
    emulate_plain_float_sum,
    sqlite_sum,
    scope,
    cap_rows,
):
    """Parallel's real caps, $0.05 a session and $0.50 a day at $0.001 a
    call, are exactly 50 and 500 calls, even where SQLite's SUM drifts
    above the true total."""
    from contextlib import closing

    from browser_fetch_router.read_web import (
        PARALLEL_COST_POOL,
        PARALLEL_DAILY_COST_CAP_USD,
        PARALLEL_EXTRACT_COST_USD,
        PARALLEL_SESSION_COST_CAP_USD,
    )

    assert (
        PARALLEL_EXTRACT_COST_USD,
        PARALLEL_SESSION_COST_CAP_USD,
        PARALLEL_DAILY_COST_CAP_USD,
    ) == (0.001, 0.05, 0.50)
    db_path = tmp_path / "cost.db"
    ledger = CostLedger(db_path)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO costs VALUES (?, ?, ?, 'parallel', 0.001, 't')",
            [
                (f"row-{index}", "s1" if scope == "session" else f"other-{index}", _LEDGER_DAY)
                for index in range(cap_rows - 1)
            ],
        )
    _set_cost_wall_clock(monkeypatch, _AFTER_MIDNIGHT)
    if sqlite_sum == "plain_float":
        emulate_plain_float_sum()

    def reserve(session_id):
        return ledger.reserve(
            session_id,
            "parallel",
            PARALLEL_EXTRACT_COST_USD,
            request_cap=PARALLEL_EXTRACT_COST_USD,
            session_cap=PARALLEL_SESSION_COST_CAP_USD,
            daily_cap=PARALLEL_DAILY_COST_CAP_USD,
            pool=PARALLEL_COST_POOL,
            session_lockout=False,
        )

    last_session = "s1" if scope == "session" else "last"
    assert reserve(last_session)
    assert reserve(last_session) is False
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM costs").fetchone() == (cap_rows,)


def _parallel_ledger_with_rows(tmp_path, monkeypatch, *, scope, rows):
    """A ledger holding `rows` Parallel rows of $0.001 today, in session s1
    (scope "session") or one other session each (scope "day"), and a
    `reserve(session_id)` that applies Parallel's real caps."""
    from contextlib import closing

    from browser_fetch_router.read_web import (
        PARALLEL_COST_POOL,
        PARALLEL_DAILY_COST_CAP_USD,
        PARALLEL_EXTRACT_COST_USD,
        PARALLEL_SESSION_COST_CAP_USD,
    )

    db_path = tmp_path / "cost.db"
    ledger = CostLedger(db_path)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO costs VALUES (?, ?, ?, 'parallel', 0.001, 't')",
            [
                (f"row-{index}", "s1" if scope == "session" else f"other-{index}", _LEDGER_DAY)
                for index in range(rows)
            ],
        )
    _set_cost_wall_clock(monkeypatch, _AFTER_MIDNIGHT)

    def reserve(session_id):
        return ledger.reserve(
            session_id,
            "parallel",
            PARALLEL_EXTRACT_COST_USD,
            request_cap=PARALLEL_EXTRACT_COST_USD,
            session_cap=PARALLEL_SESSION_COST_CAP_USD,
            daily_cap=PARALLEL_DAILY_COST_CAP_USD,
            pool=PARALLEL_COST_POOL,
            session_lockout=False,
        )

    return db_path, ledger, reserve


@pytest.mark.parametrize(
    "caller_context",
    [
        {"prec": 2},
        {"prec": 2, "rounding": decimal.ROUND_CEILING},
        {"prec": 1, "rounding": decimal.ROUND_FLOOR},
    ],
    ids=["prec2", "prec2-round-ceiling", "prec1-round-floor"],
)
@pytest.mark.parametrize(
    ("scope", "cap_rows"),
    [("session", 50), ("day", 500)],
)
def test_cap_counts_hold_under_any_caller_decimal_context(
    tmp_path,
    monkeypatch,
    caller_context,
    scope,
    cap_rows,
):
    """Finding: the ledger summed in the calling thread's decimal context.
    Under `localcontext(prec=2)` 500 rows of $0.001 summed to $0.10 and a
    501st call was admitted; rounding up refuses calls under the cap and
    rounding down admits calls over it. The caps are exactly 50 and 500
    calls in any caller context, and the caller's context is left as it
    was."""
    from contextlib import closing

    db_path, _ledger, reserve = _parallel_ledger_with_rows(
        tmp_path, monkeypatch, scope=scope, rows=cap_rows - 1
    )
    last_session = "s1" if scope == "session" else "last"

    with decimal.localcontext(**caller_context) as caller:
        assert reserve(last_session)
        assert reserve(last_session) is False
        assert caller.prec == caller_context["prec"]
        assert caller.rounding == caller_context.get("rounding", decimal.ROUND_HALF_EVEN)
        assert not caller.flags[decimal.Inexact]
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM costs").fetchone() == (cap_rows,)


def test_a_ledger_total_that_would_lose_a_digit_fails_closed(tmp_path, monkeypatch):
    """Inexact is trapped: a total the ledger context cannot hold exactly
    refuses the reservation instead of being rounded. Real amounts never
    need that many digits (see `_LEDGER_DECIMAL_CONTEXT`), so a two-digit
    ledger context stands in: the first 100 rows sum to $0.10, and the
    101st needs a third digit."""
    from browser_fetch_router import cost

    narrow = cost._LEDGER_DECIMAL_CONTEXT.copy()
    narrow.prec = 2
    monkeypatch.setattr(cost, "_LEDGER_DECIMAL_CONTEXT", narrow)
    db_path, ledger, reserve = _parallel_ledger_with_rows(
        tmp_path, monkeypatch, scope="day", rows=101
    )
    before = _rows(db_path)

    with pytest.raises(cost.CostStoreUnavailable) as raised:
        reserve("last")

    assert raised.value.reason == "ledger_unavailable"
    assert _rows(db_path) == before
    assert not ledger.mirror_path.exists()
    with pytest.raises(cost.CostStoreUnavailable):
        ledger.daily_total(_LEDGER_DAY)


# --- Lock contention is retryable, not a repair -------------------------------


@pytest.mark.parametrize("held", ["init_lock", "database"])
def test_contention_while_initializing_is_retryable(tmp_path, held):
    """Finding: initialization folded lock timeouts into the repair reason
    (ledger_unavailable). Another process holding the init sentinel or
    cost.db past the deadline leaves a healthy store: retry later."""
    from contextlib import ExitStack, closing

    from browser_fetch_router import cost
    from browser_fetch_router.paths import SentinelLock

    db_path = tmp_path / "cost.db"
    with ExitStack() as stack:
        if held == "init_lock":
            stack.enter_context(SentinelLock(db_path.with_name(f".{db_path.name}.init.lock")))
        else:
            # A rollback-journal writer holding an exclusive lock: switching
            # the store to WAL needs that lock.
            holder = stack.enter_context(
                closing(sqlite3.connect(db_path, isolation_level=None))
            )
            holder.execute("BEGIN EXCLUSIVE")
            stack.callback(holder.execute, "ROLLBACK")
        started = time.monotonic()
        with pytest.raises(cost.CostStoreUnavailable) as caught:
            cost._initialize_cost_store(db_path, timeout_seconds=0.2)
        assert time.monotonic() - started < 2.0

    assert caught.value.reason == "ledger_busy"
    assert cost.cost_controls_failure_reason(caught.value) == "ledger_busy"
    # Once the lock is free the same store initializes.
    cost._initialize_cost_store(db_path, timeout_seconds=2.0)


@pytest.mark.parametrize("operation", ["consume", "retry_after_seconds"])
def test_token_bucket_busy_store_is_retryable(tmp_path, monkeypatch, operation):
    from contextlib import closing

    from browser_fetch_router import cost

    db_path = tmp_path / "cost.db"
    bucket = cost.TokenBucket(db_path, "jina-reader-auth", capacity=20, refill_seconds=60)
    real_connect = cost._connect

    def short_busy_connect(path, *, timeout_seconds=0.05, deadline_monotonic=None):
        return real_connect(
            path,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

    monkeypatch.setattr(cost, "_connect", short_busy_connect)
    with closing(sqlite3.connect(db_path, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(cost.CostStoreUnavailable) as caught:
                getattr(bucket, operation)(now=100.0)
        finally:
            holder.execute("ROLLBACK")

    assert caught.value.reason == "ledger_busy"
