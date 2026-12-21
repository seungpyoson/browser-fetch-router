from __future__ import annotations

import decimal
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Iterator, Literal

from browser_fetch_router.paths import (
    AppendLockTimeout,
    SentinelLock,
    append_durable_line,
    ensure_private_dir,
)

# Provider-level token bucket defaults. A bucket holds `capacity` tokens and
# refills continuously at capacity/refill_seconds tokens per second, so a full
# bucket allows a burst of `capacity` calls before the steady rate applies.
# Buckets are PROCESS-SHARED — every CLI invocation pulls from the same
# table — but circuit breakers are SESSION-SCOPED.
PROVIDER_BUCKETS: dict[str, dict[str, float]] = {
    "fxtwitter": {"capacity": 30, "refill_seconds": 60},
    "reddit-json": {"capacity": 1, "refill_seconds": 2},
    "jina-reader-auth": {"capacity": 20, "refill_seconds": 60},
    "parallel": {"capacity": 10, "refill_seconds": 60},
}

CIRCUIT_BREAKER_THRESHOLD = 3
CIRCUIT_BREAKER_OPEN_SECONDS = 300
COST_STORE_INIT_TIMEOUT_SECONDS = 10.0
# Longest wait for the cost.jsonl flock while the cost.db write lock is held.
MIRROR_LOCK_TIMEOUT_SECONDS = 2.0

_COST_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS costs (
        audit_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        day TEXT NOT NULL,
        provider TEXT NOT NULL,
        estimated_cost_usd REAL NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS costs_session ON costs(session_id)",
    "CREATE INDEX IF NOT EXISTS costs_day ON costs(day)",
    """
    CREATE TABLE IF NOT EXISTS token_buckets (
        provider TEXT PRIMARY KEY,
        tokens REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS circuit_breakers (
        session_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        consecutive_failures INTEGER NOT NULL,
        opened_until REAL,
        PRIMARY KEY (session_id, provider)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS paid_disabled_sessions (
        session_id TEXT PRIMARY KEY,
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)


# Why a paid call's cost controls could not be checked. The first two are
# transient (another writer holds a lock: retry later); the last two need
# the local state repaired.
CostControlsFailureReason = Literal[
    "mirror_lock_timeout",
    "ledger_busy",
    "mirror_io_error",
    "ledger_unavailable",
]
# The subset that describes cost.db itself.
CostStoreFailureReason = Literal["ledger_busy", "ledger_unavailable"]


class CostStoreUnavailable(RuntimeError):
    """cost.db could not be opened, read or written. `reason` is required
    and says whether a retry can help: "ledger_busy" when another process
    held a lock (the init sentinel or the database) past the deadline,
    "ledger_unavailable" when the store needs repair. The message stays
    fixed and never holds a path."""

    def __init__(self, reason: CostStoreFailureReason) -> None:
        super().__init__("cost_store_unavailable")
        self.reason: CostStoreFailureReason = reason


def _sqlite_failure_reason(exc: sqlite3.Error) -> CostStoreFailureReason:
    return "ledger_busy" if _is_retryable_sqlite_error(exc) else "ledger_unavailable"


def cost_controls_failure_reason(exc: BaseException) -> CostControlsFailureReason:
    """Name why opening the cost store or recording a reservation failed.

    Takes what `CostLedger` / `TokenBucket` construction and
    `CostLedger.reserve` / `reserve_metered` raise when the store is
    unusable: `CostStoreUnavailable` (which carries its reason),
    `sqlite3.Error` or `OSError`. Construction wraps its own errors in
    `CostStoreUnavailable`, so an `OSError` here comes from the
    `cost.jsonl` mirror: `AppendLockTimeout` when another writer held its
    lock, any other OSError when it could not be written. Any other
    exception has no reason and raises TypeError. Only the exception type,
    its `reason` and the sqlite error code are read; the message, which
    may hold paths, is not."""
    if isinstance(exc, CostStoreUnavailable):
        return exc.reason
    if isinstance(exc, sqlite3.Error):
        return _sqlite_failure_reason(exc)
    if isinstance(exc, AppendLockTimeout):
        return "mirror_lock_timeout"
    if isinstance(exc, OSError):
        return "mirror_io_error"
    raise TypeError(
        f"no cost-controls failure reason for {type(exc).__name__}"
    ) from exc


@dataclass(frozen=True)
class MeteredReservation:
    """Outcome of `CostLedger.reserve_metered`. `audit_id` is set only when
    `status` is "reserved"; `retry_after_seconds` only when "rate_limited"."""

    status: Literal["reserved", "cost_cap_exceeded", "rate_limited"]
    audit_id: str | None = None
    retry_after_seconds: float | None = None


def _validated_bucket_state(
    row: tuple[object, object],
    *,
    capacity: float,
) -> tuple[float, float]:
    try:
        tokens = float(row[0])
        updated_at = float(row[1])
    except (TypeError, ValueError, OverflowError):
        raise CostStoreUnavailable("ledger_unavailable") from None
    if (
        not math.isfinite(tokens)
        or not math.isfinite(updated_at)
        or tokens < 0.0
        or tokens > capacity
    ):
        raise CostStoreUnavailable("ledger_unavailable")
    return tokens, updated_at


# Ledger sums and cap comparisons run in this context, never in the calling
# thread's: a caller's `localcontext(prec=2)` rounded 500 rows of $0.001 to
# $0.10 and admitted a 501st call, and a changed rounding mode moves totals
# either way. Every field is set here; none is copied from
# `decimal.DefaultContext`, which a program can change.
#
# Each amount is `Decimal(repr(float))`: at most 17 significant digits, the
# first no higher than 10**308 and the last no lower than 10**-340. A sum of
# fewer than 10**50 such amounts therefore needs fewer than 700 digits, so
# at this precision every total of finite amounts is exact. Inexact is
# trapped all the same: a total that would lose a digit raises instead of
# being rounded, and the reservation fails closed (see `_ledger_decimal`).
_LEDGER_DECIMAL_CONTEXT = decimal.Context(
    prec=700,
    rounding=decimal.ROUND_HALF_EVEN,
    Emin=-999_999,
    Emax=999_999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[
        decimal.Inexact,
        decimal.InvalidOperation,
        decimal.DivisionByZero,
        decimal.Overflow,
    ],
)


@contextmanager
def _ledger_decimal() -> Iterator[None]:
    """Run the enclosed ledger arithmetic and comparisons in a copy of
    `_LEDGER_DECIMAL_CONTEXT`. A trapped signal means a total cannot be
    computed exactly, so spend cannot be read: CostStoreUnavailable
    ("ledger_unavailable"), and no paid call is made."""
    try:
        with localcontext(_LEDGER_DECIMAL_CONTEXT):
            yield
    except decimal.DecimalException:
        raise CostStoreUnavailable("ledger_unavailable") from None


def _exact_usd(value: float) -> Decimal:
    """`value` as the decimal it prints as: 0.001 is exactly Decimal("0.001").

    Cap checks add and compare these, never binary floats, so the counts
    the caps imply hold exactly: fifty $0.001 rows are exactly $0.05. A
    float sum can drift either way (49 x 0.001 is 0.04900000000000004
    under plain addition, which SQLite's SUM used before 3.43). The
    conversion from the string is exact in any context; the additions and
    comparisons run under `_ledger_decimal`."""
    return Decimal(repr(value))


def _spent_usd(
    conn: sqlite3.Connection,
    where: str,
    params: tuple[object, ...],
) -> Decimal:
    """Exact total of the cost rows matching `where` (a fixed SQL
    fragment; values go in `params`).

    Fails closed. The REAL column accepts text, and SUM counts text and
    NULL as zero, so one unreadable row would silently free budget. Any
    row whose amount is not a finite, non-negative number (NULL, text,
    blob, infinite or negative) means spend cannot be read, and raises
    CostStoreUnavailable: the ledger needs repair before more paid calls.
    The sum runs under `_ledger_decimal`, whatever the caller's decimal
    context."""
    total = Decimal(0)
    rows = conn.execute(
        f"SELECT estimated_cost_usd FROM costs WHERE {where}",
        params,
    )
    with _ledger_decimal():
        for (value,) in rows:
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or value < 0
            ):
                raise CostStoreUnavailable("ledger_unavailable")
            total += _exact_usd(value)
    return total


def _remaining_seconds(
    deadline_monotonic: float | None,
    fallback_seconds: float,
) -> float:
    if deadline_monotonic is None:
        return max(0.001, fallback_seconds)
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("cost_store_init_timeout")
    return remaining


def _set_busy_timeout(
    conn: sqlite3.Connection,
    *,
    deadline_monotonic: float | None,
    fallback_seconds: float,
) -> None:
    remaining = _remaining_seconds(deadline_monotonic, fallback_seconds)
    conn.execute(f"PRAGMA busy_timeout={max(1, int(remaining * 1000))}")


@contextmanager
def _connect(
    path: Path,
    *,
    timeout_seconds: float = COST_STORE_INIT_TIMEOUT_SECONDS,
    deadline_monotonic: float | None = None,
) -> Iterator[sqlite3.Connection]:
    """Yield a sqlite3 connection that is GUARANTEED to close on context exit.

    Using bare `with sqlite3.connect(...) as conn:` is a common bug — Python's
    sqlite3 `__exit__` only commits/rollbacks the transaction; it does NOT
    close the connection. Across many invocations that leaks file descriptors
    until garbage collection. This contextmanager closes explicitly.

    Callers manage their own transactions via explicit `BEGIN IMMEDIATE` /
    `COMMIT` SQL since `isolation_level=None` is set.
    """
    timeout_seconds = _remaining_seconds(deadline_monotonic, timeout_seconds)
    conn = sqlite3.connect(
        path,
        timeout=timeout_seconds,
        isolation_level=None,
    )
    try:
        for statement in (
            "PRAGMA journal_mode=WAL",
            "PRAGMA synchronous=NORMAL",
        ):
            _set_busy_timeout(
                conn,
                deadline_monotonic=deadline_monotonic,
                fallback_seconds=timeout_seconds,
            )
            conn.execute(statement)
            _remaining_seconds(deadline_monotonic, timeout_seconds)
        yield conn
    finally:
        conn.close()


def _ensure_schema(
    conn: sqlite3.Connection,
    *,
    timeout_seconds: float = COST_STORE_INIT_TIMEOUT_SECONDS,
    deadline_monotonic: float | None = None,
) -> None:
    for statement in _COST_SCHEMA_STATEMENTS:
        _set_busy_timeout(
            conn,
            deadline_monotonic=deadline_monotonic,
            fallback_seconds=timeout_seconds,
        )
        conn.execute(statement)
        _remaining_seconds(deadline_monotonic, timeout_seconds)


def _is_retryable_sqlite_error(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if not isinstance(code, int):
        return False
    return (code & 0xFF) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


def _initialize_cost_store(
    path: Path,
    *,
    timeout_seconds: float = COST_STORE_INIT_TIMEOUT_SECONDS,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    try:
        ensure_private_dir(path.parent)
        _remaining_seconds(deadline, timeout_seconds)
        sentinel = path.with_name(f".{path.name}.init.lock")
        with SentinelLock(sentinel, deadline_monotonic=deadline):
            while True:
                remaining = _remaining_seconds(deadline, timeout_seconds)
                try:
                    with _connect(
                        path,
                        timeout_seconds=remaining,
                        deadline_monotonic=deadline,
                    ) as conn:
                        _ensure_schema(
                            conn,
                            timeout_seconds=remaining,
                            deadline_monotonic=deadline,
                        )
                    _remaining_seconds(deadline, timeout_seconds)
                    os.chmod(path, 0o600)
                    _remaining_seconds(deadline, timeout_seconds)
                    return
                except sqlite3.Error as exc:
                    remaining = deadline - time.monotonic()
                    if _is_retryable_sqlite_error(exc) and remaining > 0:
                        time.sleep(min(0.05, remaining))
                        continue
                    raise
    except TimeoutError:
        # The deadline passed while another process held the init
        # sentinel or cost.db (TimeoutError is an OSError, so this comes
        # first): the store is healthy, retry later.
        raise CostStoreUnavailable("ledger_busy") from None
    except sqlite3.Error as exc:
        raise CostStoreUnavailable(_sqlite_failure_reason(exc)) from None
    except OSError:
        raise CostStoreUnavailable("ledger_unavailable") from None


class CostLedger:
    """SQLite-backed ledger with reservation rollback, token buckets, circuit
    breakers, and paid-session lockouts. WAL mode + BEGIN IMMEDIATE makes the
    cap-checking + insert atomic across processes."""

    def __init__(self, path: Path, *, mirror_path: Path | None = None) -> None:
        self.path = Path(path)
        self.mirror_path = Path(mirror_path) if mirror_path else self.path.parent / "cost.jsonl"
        _initialize_cost_store(self.path)

    # --------- Reservations -------------------------------------------------

    def reserve(
        self,
        session_id: str,
        provider: str,
        amount: float,
        *,
        request_cap: float,
        session_cap: float,
        daily_cap: float,
        pool: frozenset[str] | None = None,
        session_lockout: bool = True,
    ) -> str | bool:
        """Atomically check caps + insert a reservation. Returns the audit_id
        on success or False if any cap would be exceeded. Caller MUST call
        release(audit_id) on provider failure.

        `pool` names the providers whose rows count toward the session and
        daily totals; None counts every row. With `session_lockout=False`
        the reservation neither honours nor writes paid_disabled_sessions:
        a session-cap breach is refused like a daily-cap breach. Callers
        with their own budget use both so they cannot exhaust, or be
        locked out by, another provider's budget."""
        outcome = self._reserve(
            session_id,
            provider,
            amount,
            request_cap=request_cap,
            session_cap=session_cap,
            daily_cap=daily_cap,
            pool=pool,
            session_lockout=session_lockout,
            bucket=None,
            now=None,
        )
        return outcome.audit_id if outcome.audit_id is not None else False

    def reserve_metered(
        self,
        session_id: str,
        provider: str,
        amount: float,
        *,
        bucket: TokenBucket,
        request_cap: float,
        session_cap: float,
        daily_cap: float,
        pool: frozenset[str] | None = None,
        session_lockout: bool = True,
        now: float | None = None,
    ) -> MeteredReservation:
        """`reserve` plus one token from `bucket`, in the same transaction.

        The caps are checked first, then the token is taken. A refused
        attempt neither spends a token nor writes a cost row. A cap
        refusal rolls the transaction back; a rate-limit refusal commits
        only the bucket's refill state (including a clock-correction
        clamp), as `TokenBucket.consume` does. `bucket` must live in this
        ledger's database. `now` replaces the wall clock for the bucket
        only; without it the bucket uses the same in-lock clock read as
        the caps."""
        if bucket.path.resolve() != self.path.resolve():
            raise ValueError(
                f"bucket store {bucket.path} is not this ledger's store {self.path}"
            )
        return self._reserve(
            session_id,
            provider,
            amount,
            request_cap=request_cap,
            session_cap=session_cap,
            daily_cap=daily_cap,
            pool=pool,
            session_lockout=session_lockout,
            bucket=bucket,
            now=now,
        )

    def _reserve(
        self,
        session_id: str,
        provider: str,
        amount: float,
        *,
        request_cap: float,
        session_cap: float,
        daily_cap: float,
        pool: frozenset[str] | None,
        session_lockout: bool,
        bucket: TokenBucket | None,
        now: float | None,
    ) -> MeteredReservation:
        refused = MeteredReservation("cost_cap_exceeded")
        if pool is not None and provider not in pool:
            raise ValueError(f"provider {provider!r} is not in pool {sorted(pool)!r}")
        # Class-E: guard non-finite caps as operator config bugs and
        # non-finite amounts as caller-supplied data corruption. NaN
        # comparisons (`nan < 0`, `nan > x`) all return False — without
        # this guard a NaN amount silently bypassed both `< 0` and
        # `> request_cap`, then propagated into SQLite where SUM treats
        # NaN as 0 in some contexts. Operator-config bugs (NaN/Inf cap)
        # raise ValueError so the misconfig surfaces immediately;
        # caller-data bugs (NaN/Inf amount) return False quietly so the
        # CLI emits a normal `cost_cap_exceeded` envelope rather than
        # crashing the agent.
        for label, value in (
            ("request_cap", request_cap),
            ("session_cap", session_cap),
            ("daily_cap", daily_cap),
        ):
            if not math.isfinite(value):
                raise ValueError(f"{label} must be finite, got {value!r}")
            if value < 0:
                raise ValueError(f"{label} must be non-negative, got {value!r}")
        if not math.isfinite(amount) or amount < 0 or amount > request_cap:
            return refused
        # Pre-check OUTSIDE the transaction for fast-path rejection. The
        # authoritative check happens inside `BEGIN IMMEDIATE` below — a
        # process that hits the cap between this pre-check and our own
        # transaction would otherwise let us insert a cost row for an
        # already-disabled session (Greptile #1 on commit 7ffd4c8).
        if session_lockout and self.is_paid_disabled(session_id):
            return refused
        audit_id = str(uuid.uuid4())
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # The clock is read once, only now that the write lock is
                # held. The UTC day the caps check and the row charges, the
                # row and mirror timestamps, and the bucket refill all use
                # this instant. A read taken before BEGIN IMMEDIATE could
                # name the previous day if the lock wait crossed midnight,
                # and that day's budget would be checked and charged.
                wall_now = time.time()
                moment = datetime.fromtimestamp(wall_now, UTC)
                today = moment.date().isoformat()
                stamp = moment.isoformat()
                # In-transaction recheck of paid_disabled. Reading the
                # paid_disabled_sessions table inside BEGIN IMMEDIATE
                # guarantees we observe any commit by another process that
                # raced our pre-check. Without this recheck the
                # session_total query sees only committed `costs` rows —
                # which never include the racing process's failed-and-
                # rejected reservation — so a small `amount` can still pass
                # the session_cap test even though the session is already
                # paid-disabled.
                already_disabled = session_lockout and conn.execute(
                    "SELECT 1 FROM paid_disabled_sessions WHERE session_id = ? LIMIT 1",
                    (session_id,),
                ).fetchone() is not None
                if already_disabled:
                    conn.execute("ROLLBACK")
                    return refused
                pool_filter = ""
                pool_params: tuple[str, ...] = ()
                if pool is not None:
                    ordered_pool = tuple(sorted(pool))
                    placeholders = ", ".join("?" for _ in ordered_pool)
                    pool_filter = f" AND provider IN ({placeholders})"
                    pool_params = ordered_pool
                session_total = _spent_usd(
                    conn,
                    "session_id = ?" + pool_filter,
                    (session_id, *pool_params),
                )
                daily_total = _spent_usd(
                    conn,
                    "day = ?" + pool_filter,
                    (today, *pool_params),
                )
                with _ledger_decimal():
                    charge = _exact_usd(amount)
                    over_session_cap = (
                        session_total + charge > _exact_usd(session_cap)
                    )
                    over_daily_cap = daily_total + charge > _exact_usd(daily_cap)
                if over_session_cap and not session_lockout:
                    conn.execute("ROLLBACK")
                    return refused
                if over_session_cap:
                    # Mark session as paid-disabled so subsequent attempts short-circuit.
                    conn.execute(
                        "INSERT OR REPLACE INTO paid_disabled_sessions(session_id, reason, created_at) VALUES (?, ?, ?)",
                        (session_id, "session_cap_exceeded", stamp),
                    )
                    conn.execute("COMMIT")
                    return refused
                if over_daily_cap:
                    conn.execute("ROLLBACK")
                    return refused
                if bucket is not None:
                    taken, retry_after = bucket._take_in_transaction(
                        conn,
                        now if now is not None else wall_now,
                    )
                    if not taken:
                        # Nothing else has been written in this
                        # transaction, and no token was debited. COMMIT
                        # keeps the bucket's refilled and clock-clamped
                        # state, as `TokenBucket.consume` does on refusal;
                        # a ROLLBACK would discard the clamp and leave the
                        # bucket stuck behind a bad future timestamp.
                        conn.execute("COMMIT")
                        return MeteredReservation(
                            "rate_limited",
                            retry_after_seconds=retry_after,
                        )
                conn.execute(
                    "INSERT INTO costs(audit_id, session_id, day, provider, estimated_cost_usd, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (audit_id, session_id, today, provider, amount, stamp),
                )
                # Mirror before COMMIT: if the audit line cannot be written,
                # the rollback below drops the row (and any token taken), so
                # the ledger never keeps a charge for a call the caller will
                # not make. A COMMIT failure after the line is written leaves
                # a mirror entry with no row, which overstates spend rather
                # than hiding it. The cost.db write lock is held here, so the
                # mirror flock wait is bounded and its open never blocks
                # (see `_mirror`).
                self._mirror(
                    {
                        "event": "reserve",
                        "audit_id": audit_id,
                        "session_id": session_id,
                        "provider": provider,
                        "amount_usd": amount,
                        "day": today,
                        "ts": stamp,
                    },
                    lock_timeout_seconds=MIRROR_LOCK_TIMEOUT_SECONDS,
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return MeteredReservation("reserved", audit_id=audit_id)

    def release(self, handle: str | int | None) -> bool:
        if not handle:
            return False
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM costs WHERE audit_id = ?", (str(handle),))
            conn.execute("COMMIT")
            if cur.rowcount > 0:
                self._mirror(
                    {
                        "event": "release",
                        "audit_id": str(handle),
                        "ts": datetime.now(UTC).isoformat(),
                    },
                    lock_timeout_seconds=MIRROR_LOCK_TIMEOUT_SECONDS,
                )
                return True
            return False

    def settle(self, handle: str | int | None, amount: float) -> bool:
        if not handle or not math.isfinite(amount) or amount < 0:
            return False
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "UPDATE costs SET estimated_cost_usd = ? WHERE audit_id = ?",
                (amount, str(handle)),
            )
            conn.execute("COMMIT")
            if cur.rowcount > 0:
                self._mirror(
                    {
                        "event": "settle",
                        "audit_id": str(handle),
                        "amount_usd": amount,
                        "ts": datetime.now(UTC).isoformat(),
                    },
                    lock_timeout_seconds=MIRROR_LOCK_TIMEOUT_SECONDS,
                )
                return True
            return False

    def session_total(self, session_id: str) -> float:
        with _connect(self.path) as conn:
            return float(_spent_usd(conn, "session_id = ?", (session_id,)))

    def daily_total(self, day: str | None = None) -> float:
        day = day or datetime.now(UTC).date().isoformat()
        with _connect(self.path) as conn:
            return float(_spent_usd(conn, "day = ?", (day,)))

    # --------- Paid-disabled sessions ---------------------------------------

    def disable_session(self, session_id: str, reason: str) -> None:
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR REPLACE INTO paid_disabled_sessions(session_id, reason, created_at) VALUES (?, ?, ?)",
                (session_id, reason, datetime.now(UTC).isoformat()),
            )
            conn.execute("COMMIT")
        self._mirror(
            {
                "event": "paid_disabled",
                "session_id": session_id,
                "reason": reason,
                "ts": datetime.now(UTC).isoformat(),
            },
            lock_timeout_seconds=MIRROR_LOCK_TIMEOUT_SECONDS,
        )

    def is_paid_disabled(self, session_id: str) -> bool:
        with _connect(self.path) as conn:
            return conn.execute(
                "SELECT 1 FROM paid_disabled_sessions WHERE session_id = ? LIMIT 1",
                (session_id,),
            ).fetchone() is not None

    # --------- Audit mirror -------------------------------------------------

    def _mirror(
        self,
        event: dict[str, Any],
        *,
        lock_timeout_seconds: float | None = None,
    ) -> None:
        # Routes through the package-wide append helper which enforces the
        # full append-log invariant set: atomic line append, crash-safe
        # durability (fsync), 0o600 permission. Inlining these primitives
        # here previously omitted fsync — see persistence-contract
        # invariant C / r15-01.
        #
        # Lock order: the cost.db write lock (BEGIN IMMEDIATE) first, then
        # the cost.jsonl flock; never the reverse. `_reserve` mirrors while
        # it holds the cost.db write lock, so it passes
        # MIRROR_LOCK_TIMEOUT_SECONDS: a stuck cost.jsonl writer then fails
        # that reservation (AppendLockTimeout, rolled back) instead of holding
        # every other cost.db writer behind it. The open itself never
        # blocks: `append_durable_line` refuses a FIFO or any other
        # non-regular file at once (OSError, rolled back). `release`,
        # `settle` and `disable_session` mirror after COMMIT (holding no
        # cost.db lock) and also pass MIRROR_LOCK_TIMEOUT_SECONDS so a stuck
        # cost.jsonl writer fails closed with AppendLockTimeout instead of
        # hanging post-dispatch calls indefinitely.
        line = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
        append_durable_line(
            self.mirror_path,
            line,
            lock_timeout_seconds=lock_timeout_seconds,
        )


class TokenBucket:
    """Cross-process token bucket. Each call to `consume()` refills tokens
    based on elapsed wall-clock time, then atomically decrements one token if
    available."""

    def __init__(self, path: Path, provider: str, *, capacity: int, refill_seconds: float) -> None:
        # Fail loud at construction on misconfigured rate parameters.
        # `refill_seconds <= 0` would cause a ZeroDivisionError or
        # nonsensical refill in `consume()` and `retry_after_seconds()`
        # (Gemini #2 on commit 7ffd4c8). `capacity <= 0` would mean
        # the bucket can never serve a request, also not what any caller
        # actually wants. Both failures are operator config bugs that
        # should surface immediately, not silently mid-request.
        if capacity <= 0:
            raise ValueError(f"TokenBucket capacity must be > 0, got {capacity}")
        if refill_seconds <= 0:
            raise ValueError(
                f"TokenBucket refill_seconds must be > 0, got {refill_seconds}"
            )
        self.path = Path(path)
        self.provider = provider
        self.capacity = float(capacity)
        self.refill_seconds = float(refill_seconds)
        _initialize_cost_store(self.path)

    def consume(self, *, now: float | None = None) -> bool:
        try:
            with _connect(self.path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                # Read the clock only once the write lock is held, so the
                # refill covers any time spent waiting for it.
                taken, _retry_after = self._take_in_transaction(
                    conn,
                    now if now is not None else time.time(),
                )
                # Persist the refilled state even on refusal so future
                # callers see the new floor.
                conn.execute("COMMIT")
                return taken
        except sqlite3.Error as exc:
            raise CostStoreUnavailable(_sqlite_failure_reason(exc)) from None
        except OSError:
            raise CostStoreUnavailable("ledger_unavailable") from None

    def retry_after_seconds(self, *, now: float | None = None) -> float:
        try:
            with _connect(self.path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                # As in `consume`: the clock is read under the write lock.
                clock = now if now is not None else time.time()
                row = self._read_row(conn)
                if row is None:
                    conn.execute("COMMIT")
                    return 0.0
                tokens, effective_now = self._refilled(row, clock)
                # Normalize a corrected future timestamp here too, so this
                # method's retry delay is actionable even when it is the first
                # bucket operation after the correction.
                self._store(conn, tokens, effective_now)
                conn.execute("COMMIT")
        except sqlite3.Error as exc:
            raise CostStoreUnavailable(_sqlite_failure_reason(exc)) from None
        except OSError:
            raise CostStoreUnavailable("ledger_unavailable") from None
        return self._retry_after(tokens, effective_now, clock)

    def _take_in_transaction(
        self,
        conn: sqlite3.Connection,
        now: float,
    ) -> tuple[bool, float]:
        """Refill, then take one token if available, inside the caller's
        open transaction. Returns (taken, retry_after_seconds); the caller
        decides whether to COMMIT or ROLLBACK."""
        tokens, effective_now = self._refilled(self._read_row(conn), now)
        taken = tokens >= 1.0
        if taken:
            tokens -= 1.0
        self._store(conn, tokens, effective_now)
        if taken:
            return True, 0.0
        return False, self._retry_after(tokens, effective_now, now)

    def _read_row(self, conn: sqlite3.Connection) -> tuple[object, object] | None:
        return conn.execute(
            "SELECT tokens, updated_at FROM token_buckets WHERE provider = ?",
            (self.provider,),
        ).fetchone()

    def _refilled(
        self,
        row: tuple[object, object] | None,
        now: float,
    ) -> tuple[float, float]:
        if row is None:
            return self.capacity, now
        tokens, updated_at = _validated_bucket_state(row, capacity=self.capacity)
        elapsed = max(0.0, now - updated_at)
        # Keep ordinary backward corrections from refilling, but do
        # not preserve a bad future timestamp beyond one refill
        # window after the wall clock is corrected.
        effective_now = min(
            max(now, updated_at),
            now + self.refill_seconds,
        )
        tokens = min(
            self.capacity,
            tokens + elapsed * self.capacity / self.refill_seconds,
        )
        return tokens, effective_now

    def _store(
        self,
        conn: sqlite3.Connection,
        tokens: float,
        updated_at: float,
    ) -> None:
        conn.execute(
            "INSERT INTO token_buckets(provider, tokens, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(provider) DO UPDATE SET tokens=excluded.tokens, updated_at=excluded.updated_at",
            (self.provider, tokens, updated_at),
        )

    def _retry_after(self, tokens: float, effective_now: float, now: float) -> float:
        if tokens >= 1.0:
            return 0.0
        clock_catchup = max(0.0, effective_now - now)
        deficit = 1.0 - tokens
        return clock_catchup + deficit * self.refill_seconds / self.capacity


class CircuitBreaker:
    """Session-scoped circuit breaker. Opens after CIRCUIT_BREAKER_THRESHOLD
    consecutive failures and stays open for CIRCUIT_BREAKER_OPEN_SECONDS."""

    def __init__(self, path: Path, session_id: str, provider: str) -> None:
        self.path = Path(path)
        self.session_id = session_id
        self.provider = provider
        _initialize_cost_store(self.path)

    def is_open(self, *, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        with _connect(self.path) as conn:
            row = conn.execute(
                "SELECT consecutive_failures, opened_until FROM circuit_breakers WHERE session_id = ? AND provider = ?",
                (self.session_id, self.provider),
            ).fetchone()
        if not row:
            return False
        opened_until = row[1]
        return bool(opened_until and opened_until > now)

    def record_failure(self, *, now: float | None = None) -> bool:
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            # The open window starts when the write lock is held, not
            # before the wait for it.
            if now is None:
                now = time.time()
            row = conn.execute(
                "SELECT consecutive_failures FROM circuit_breakers WHERE session_id = ? AND provider = ?",
                (self.session_id, self.provider),
            ).fetchone()
            failures = (row[0] if row else 0) + 1
            opened_until = (now + CIRCUIT_BREAKER_OPEN_SECONDS) if failures >= CIRCUIT_BREAKER_THRESHOLD else None
            conn.execute(
                "INSERT INTO circuit_breakers(session_id, provider, consecutive_failures, opened_until) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id, provider) DO UPDATE SET consecutive_failures=excluded.consecutive_failures, opened_until=excluded.opened_until",
                (self.session_id, self.provider, failures, opened_until),
            )
            conn.execute("COMMIT")
            return opened_until is not None

    def record_success(self) -> None:
        with _connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM circuit_breakers WHERE session_id = ? AND provider = ?",
                (self.session_id, self.provider),
            )
            conn.execute("COMMIT")
