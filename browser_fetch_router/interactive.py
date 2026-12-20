from __future__ import annotations

import importlib
import os
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

from browser_fetch_router.cost import (
    CostControlsFailureReason,
    CostLedger,
    CostStoreUnavailable,
    cost_controls_failure_reason,
)
from browser_fetch_router.env_allowlist import provider_env
from browser_fetch_router.paths import state_dir
from browser_fetch_router.schema import envelope
from browser_fetch_router.session import current_session_id, is_caller_session_id

HOSTED_BROWSER_DEFAULT_COST_USD = 0.25
HOSTED_BROWSER_DEFAULT_DAILY_COST_USD = 5.0
HOSTED_BROWSER_DAILY_COST_CAP_ENV = "BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD"
# Hosted browsers share one budget. Other paid providers (read-web's
# Parallel fallback) keep their own rows out of these session/daily totals.
HOSTED_BROWSER_COST_POOL = frozenset({"browserbase", "browser-use-cloud"})
# What a CostLedger call raises when its store or cost.jsonl mirror fails.
# TimeoutError (a bounded mirror-lock wait) is an OSError.
_LEDGER_ERRORS = (CostStoreUnavailable, sqlite3.Error, OSError)

_PROVIDER_CAPABILITIES: tuple[dict[str, Any], ...] = (
    {
        "id": "cloud",
        "display_name": "Browser Use Cloud",
        "status": "live",
        "requires": ["BROWSER_USE_API_KEY"],
        "requires_hosted_opt_in": True,
        "cost_cap_flag": "--max-cost-usd",
    },
    {
        "id": "browserbase",
        "display_name": "Browserbase",
        "status": "live",
        "requires": ["BROWSERBASE_API_KEY"],
        "requires_hosted_opt_in": True,
        "cost_cap_flag": "--max-cost-usd",
    },
)


def provider_capabilities() -> list[dict[str, Any]]:
    return [dict(item) for item in _PROVIDER_CAPABILITIES]

# Regex catalogues per action tier.
TIER_C_PATTERNS = [
    re.compile(r"\b(buy|purchase|order|checkout|pay|transfer|wire|send\s+money)\b", re.IGNORECASE),
    re.compile(r"\b(delete|remove|destroy|cancel|terminate|drop|wipe)\b", re.IGNORECASE),
    re.compile(r"\b(login|log\s*in|signin|sign\s*in|signup|sign\s*up|register)\b", re.IGNORECASE),
    re.compile(r"\b(password|2fa|otp|mfa|verify|verification|recover|reset\s+password)\b", re.IGNORECASE),
    re.compile(r"\b(api\s*key|token|credential|secret|private\s+key)\b", re.IGNORECASE),
    re.compile(r"\b(account\s+settings|security\s+settings|billing|subscription)\b", re.IGNORECASE),
]

TIER_B_PATTERNS = [
    re.compile(r"\b(click|tap|press|select|choose|pick)\b", re.IGNORECASE),
    re.compile(r"\b(type|enter|fill|input|paste)\b", re.IGNORECASE),
    re.compile(r"\b(upload|attach|drag)\b", re.IGNORECASE),
]

TIER_A_PATTERNS = [
    re.compile(r"\b(read|view|show|display|screenshot|capture|find|search|look\s+up|extract)\b", re.IGNORECASE),
    re.compile(r"\b(navigate|go\s+to|visit|open\s+(?:page|https?://|www\.|site|website|url|link)|browse)\b", re.IGNORECASE),
]


def classify_action(task: str) -> str:
    """Return one of 'A', 'B', 'C'. Tier C wins over B wins over A.

    Unknown/ambiguous tasks default to C — fail-safe.
    """
    if not task or not task.strip():
        return "C"
    if any(p.search(task) for p in TIER_C_PATTERNS):
        return "C"
    if any(p.search(task) for p in TIER_B_PATTERNS):
        return "B"
    if any(p.search(task) for p in TIER_A_PATTERNS):
        return "A"
    return "C"


def require_action_confirmation(
    tier: str,
    *,
    stdin_is_tty: bool,
    confirmation: str | None,
) -> dict[str, Any]:
    """Block non-interactive Tier C without explicit --confirm-irreversible.

    Returns an envelope-shaped dict on block, or {"status": "ok"} when the
    caller may proceed. Tier A and B always proceed at this layer (provider-
    level approval policy still applies)."""
    if tier in {"A", "B"}:
        return {"status": "ok"}
    if confirmation:
        # Caller explicitly opted in to this irreversible action.
        return {"status": "ok"}
    if stdin_is_tty:
        # The CLI's interactive prompt would handle confirmation. We surface
        # the requirement so the caller knows; live prompting is provider-tier.
        return envelope(
            command="interactive-browser",
            status="approval_required",
            error={
                "code": "tier_c_requires_confirmation",
                "requires": ["--confirm-irreversible <action-id>"],
                "message": "Tier C action requires explicit confirmation",
            },
            approval={"required": True, "scope": None},
        )
    return envelope(
        command="interactive-browser",
        status="approval_required",
        error={
            "code": "tier_c_noninteractive",
            "requires": ["--confirm-irreversible <action-id>"],
            "message": "Tier C action attempted with no TTY; pass --confirm-irreversible to authorize",
        },
        approval={"required": True, "scope": None},
    )


# --------- Provider precondition checks -----------------------------------


def _local_browser_use_available() -> bool:
    """Check whether the `browser-use` distribution is installed.

    Uses `importlib.metadata.distribution` (read-only metadata lookup)
    rather than `importlib.import_module` (a code-execution primitive
    that executes the package's top-level body). The previous
    import-as-probe pattern was a confused-deputy primitive: an
    attacker who could drop a `browser_use.py` shim onto sys.path —
    via CWD when the CLI is launched from a writable directory, via
    PYTHONPATH, or via a malicious sibling package — got arbitrary
    code execution at probe time, BEFORE any sandbox / approval
    check (round-6 r6-06). Distribution-metadata lookup never reads
    or executes the package's source.

    The actual live launcher is still gated by
    `live_local_launch_pending` / `BFR_ENABLE_LIVE_BROWSER`; when that
    gate eventually opens, the import must happen inside the sandbox,
    not at availability probing.
    """
    try:
        from importlib.metadata import PackageNotFoundError, distribution
    except ImportError:
        return False
    try:
        distribution("browser-use")
        return True
    except PackageNotFoundError:
        return False


def _suggested_fallback() -> str | None:
    if "BROWSER_USE_API_KEY" in os.environ:
        return "browser-use-cloud"
    if "BROWSERBASE_API_KEY" in os.environ:
        return "browserbase"
    return None


def _default_provider() -> str:
    if "BROWSER_USE_API_KEY" in os.environ:
        return "cloud"
    if "BROWSERBASE_API_KEY" in os.environ:
        return "browserbase"
    return "cloud"


def _provider_unavailable(provider: str, tier: str, **evidence: Any) -> dict[str, Any]:
    return envelope(
        command="interactive-browser",
        status="tool_setup_failed",
        error={
            "code": "provider_unavailable",
            "message": "No configured interactive browser provider can launch in this install.",
        },
        evidence={"provider": provider, "tier": tier, **evidence},
    )


def _cost_cap_exceeded(
    *,
    provider: str,
    session_id: str,
    max_cost_usd: float,
    reason: str,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return envelope(
        command="interactive-browser",
        status="cost_cap_exceeded",
        provider=provider,
        error={
            "code": "cost_cap_exceeded",
            "message": "Hosted browser cost cap reached; paid calls are disabled for this session.",
        },
        evidence={
            "provider": provider,
            "session_id": session_id,
            "max_cost_usd": max_cost_usd,
            "reason": reason,
            **(evidence or {}),
        },
    )


def _hosted_cost_cap(value: float) -> float | None:
    if not isfinite(value) or value < 0:
        return None
    return float(value)


def _hosted_daily_cost_cap() -> float | None:
    raw = os.environ.get(HOSTED_BROWSER_DAILY_COST_CAP_ENV)
    if raw is None or raw == "":
        return HOSTED_BROWSER_DEFAULT_DAILY_COST_USD
    try:
        value = float(raw)
    except ValueError:
        return None
    return _hosted_cost_cap(value)


def _reserve_hosted_cost(
    ledger: CostLedger,
    session_id: str,
    provider: str,
    amount: float,
    *,
    request_cap: float,
    daily_cap: float,
) -> str | bool:
    # `--max-cost-usd` is the per-call/session guard. Daily spend must be
    # independent so a prior hosted call does not make every later fresh
    # session impossible for the rest of the day.
    return ledger.reserve(
        session_id,
        provider,
        amount,
        request_cap=request_cap,
        session_cap=request_cap,
        daily_cap=daily_cap,
        pool=HOSTED_BROWSER_COST_POOL,
    )


def _reported_cost(evidence: Any) -> Decimal | None:
    if not isinstance(evidence, dict):
        return None
    raw = evidence.get("total_cost_usd")
    if raw is None:
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value < 0:
        return None
    return value


def _provider_result_envelope(result: dict[str, Any]) -> dict[str, Any]:
    return envelope(
        command="interactive-browser",
        status=result.get("status", "provider_unavailable"),
        route="interactive-browser",
        provider=result.get("provider"),
        content_markdown=result.get("content_markdown"),
        evidence=result.get("evidence"),
        error=result.get("error"),
    )


def _disable_paid_session(
    ledger: CostLedger, session_id: str, reason: str
) -> CostControlsFailureReason | None:
    """Disable paid calls for the session: None once it is disabled,
    otherwise why the disable failed.

    `disable_session` commits its row and then mirrors to cost.jsonl, so
    an error can come after the session was in fact disabled. On error
    the outcome is read back rather than assumed either way."""
    try:
        ledger.disable_session(session_id, reason)
        return None
    except _LEDGER_ERRORS as exc:
        failure = cost_controls_failure_reason(exc)
    try:
        if ledger.is_paid_disabled(session_id):
            return None
    except _LEDGER_ERRORS:
        pass
    return failure


def _cost_record_failed(
    *,
    ledger: CostLedger,
    session_id: str,
    provider: str,
    cost_cap: float,
    operation: str,
    failure: dict[str, Any],
) -> dict[str, Any]:
    """The ledger could not record a paid call's outcome; stop paid calls.

    `failure` says why the record failed: `ledger_failure_reason` when the
    ledger raised, `reservation_missing` when `settle` found no row. The
    session is disabled so no later call in it relies on a ledger that may
    not hold this call's cost. If even that fails, the caller is told that
    cost controls are unavailable rather than that the session is
    disabled."""
    disable_failure = _disable_paid_session(ledger, session_id, "cost_record_failed")
    if disable_failure is None:
        return _cost_cap_exceeded(
            provider=provider,
            session_id=session_id,
            max_cost_usd=cost_cap,
            reason="cost_record_failed",
            evidence={"ledger_operation": operation, **failure},
        )
    return _hosted_cost_controls_unavailable(
        provider,
        session_id,
        disable_failure,
        after_paid_call={
            "cost_cap_reason": "cost_record_failed",
            "ledger_operation": operation,
            **failure,
        },
    )


def _release_or_error(
    *,
    ledger: CostLedger,
    reservation: str | bool,
    session_id: str,
    provider: str,
    cost_cap: float,
) -> dict[str, Any] | None:
    """Release a reservation after a hosted call, or return the envelope
    that stops the session when the release cannot be recorded."""
    try:
        ledger.release(reservation)
    except _LEDGER_ERRORS as exc:
        return _cost_record_failed(
            ledger=ledger,
            session_id=session_id,
            provider=provider,
            cost_cap=cost_cap,
            operation="release",
            failure={"ledger_failure_reason": cost_controls_failure_reason(exc)},
        )
    return None


def _record_reported_hosted_cost(
    *,
    ledger: CostLedger,
    reservation: str | bool,
    session_id: str,
    provider: str,
    reported_cost: Decimal,
    cost_cap: float,
    daily_cap: float,
) -> dict[str, Any] | None:
    # `settle` returns False when no row matches and raises when the
    # ledger or its cost.jsonl mirror fails. Both mean the call's cost is
    # not recorded as reported.
    try:
        settled = ledger.settle(reservation, float(reported_cost))
    except _LEDGER_ERRORS as exc:
        failure: dict[str, Any] = {
            "ledger_failure_reason": cost_controls_failure_reason(exc)
        }
    else:
        if settled:
            return None
        failure = {"reservation_missing": True}
    return _cost_record_failed(
        ledger=ledger,
        session_id=session_id,
        provider=provider,
        cost_cap=cost_cap,
        operation="settle",
        failure=failure,
    )


def _hosted_limits(max_cost_usd: float) -> tuple[float, float, dict[str, Any] | None]:
    cost_cap = _hosted_cost_cap(max_cost_usd)
    if cost_cap is None:
        return 0.0, 0.0, envelope(
            command="interactive-browser",
            status="usage_error",
            error={"code": "invalid_max_cost_usd", "value": max_cost_usd},
        )
    daily_cap = _hosted_daily_cost_cap()
    if daily_cap is None:
        return 0.0, 0.0, envelope(
            command="interactive-browser",
            status="usage_error",
            error={
                "code": "invalid_daily_cost_cap",
                "env": HOSTED_BROWSER_DAILY_COST_CAP_ENV,
            },
        )
    return cost_cap, daily_cap, None


def _hosted_cost_controls_unavailable(
    provider: str,
    session_id: str,
    reason: CostControlsFailureReason,
    *,
    after_paid_call: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`reason` says why the ledger failed. `after_paid_call` is None when
    it failed before dispatch. Otherwise it carries the evidence of a
    ledger failure after a hosted call was dispatched, and `reason` is why
    the session could not then be disabled."""
    if after_paid_call is None:
        message = "Hosted browser cost ledger is unavailable; no paid call was made."
        extra: dict[str, Any] = {}
    else:
        message = (
            "Hosted browser cost ledger failed after a paid call was dispatched; "
            "its cost may be unrecorded and paid calls could not be disabled for "
            "this session."
        )
        extra = {"paid_call_dispatched": True, "session_disabled": False, **after_paid_call}
    return envelope(
        command="interactive-browser",
        status="tool_setup_failed",
        provider=provider,
        error={
            "code": "hosted_cost_controls_unavailable",
            "message": message,
        },
        evidence={"provider": provider, "session_id": session_id, "reason": reason, **extra},
    )


def _hosted_session_id_or_error() -> str | dict[str, Any]:
    """The caller's BFR_SESSION_ID, or the usage-error envelope that stops
    the hosted call before the ledger is touched. Hosted spend is capped
    per session, so an id generated for this process (one per CLI call)
    is refused like a missing one."""
    session_id = current_session_id(optional=True)
    if session_id is not None and is_caller_session_id(session_id):
        return session_id
    return envelope(
        command="interactive-browser",
        status="usage_error",
        error={
            "code": "hosted_session_id_missing",
            "message": (
                "Hosted-browser spend is capped per session: set BFR_SESSION_ID "
                "to one id per task and reuse it for every call in that task"
            ),
            "env": "BFR_SESSION_ID",
        },
    )


def _reserve_hosted_or_error(
    *,
    provider: str,
    session_id: str,
    cost_cap: float,
    daily_cap: float,
) -> tuple[CostLedger, str] | dict[str, Any]:
    """Reserve the hosted call's cost: `(ledger, audit_id)`, or the
    envelope that stops the call.

    Fails closed: if the ledger cannot be opened or the reservation cannot
    be recorded (including a `cost.jsonl` mirror lock that is not freed in
    time), the reservation is rolled back and no provider is dispatched."""
    try:
        ledger = CostLedger(state_dir() / "cost.db")
        reservation = _reserve_hosted_cost(
            ledger,
            session_id,
            provider,
            cost_cap,
            request_cap=cost_cap,
            daily_cap=daily_cap,
        )
    except _LEDGER_ERRORS as exc:
        return _hosted_cost_controls_unavailable(
            provider, session_id, cost_controls_failure_reason(exc)
        )
    if isinstance(reservation, str):
        return ledger, reservation
    return _cost_cap_exceeded(
        provider=provider,
        session_id=session_id,
        max_cost_usd=cost_cap,
        reason="paid_session_disabled_or_cap_exceeded",
    )


def _finalize_hosted_result(
    *,
    ledger: CostLedger,
    reservation: str | bool,
    session_id: str,
    provider: str,
    result: dict[str, Any],
    cost_cap: float,
    daily_cap: float,
    release_unreported_success: bool,
) -> dict[str, Any]:
    reported_cost = _reported_cost(result.get("evidence"))
    if reported_cost is not None and reported_cost > Decimal(str(cost_cap)):
        overrun_evidence: dict[str, Any] = {
            "reported_total_cost_usd": str(reported_cost),
            "provider_evidence": result.get("evidence"),
        }
        # Disable before releasing: if the session cannot be disabled, the
        # reservation stays, so this call's spend still counts against the
        # session and daily caps.
        disable_failure = _disable_paid_session(ledger, session_id, "provider_overrun")
        if disable_failure is not None:
            return _hosted_cost_controls_unavailable(
                provider,
                session_id,
                disable_failure,
                after_paid_call={
                    "cost_cap_reason": "provider_reported_overrun",
                    **overrun_evidence,
                },
            )
        try:
            ledger.release(reservation)
        except _LEDGER_ERRORS as exc:
            # The session is already disabled. If release failed before COMMIT,
            # the reservation remains in SQLite; if it failed on the post-COMMIT
            # cost.jsonl mirror, the SQLite row was already deleted.
            overrun_evidence["reservation_release_failed"] = True
            overrun_evidence["ledger_failure_reason"] = cost_controls_failure_reason(exc)
        return _cost_cap_exceeded(
            provider=provider,
            session_id=session_id,
            max_cost_usd=cost_cap,
            reason="provider_reported_overrun",
            evidence=overrun_evidence,
        )
    if result.get("status") != "ok":
        return _finalize_hosted_failure(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider=provider,
            result=result,
            reported_cost=reported_cost,
            cost_cap=cost_cap,
            daily_cap=daily_cap,
        )
    if reported_cost is not None:
        cost_error = _record_reported_hosted_cost(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider=provider,
            reported_cost=reported_cost,
            cost_cap=cost_cap,
            daily_cap=daily_cap,
        )
        if cost_error:
            return cost_error
    elif release_unreported_success:
        release_error = _release_or_error(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider=provider,
            cost_cap=cost_cap,
        )
        if release_error:
            return release_error
    return _provider_result_envelope(result)


def _finalize_hosted_failure(
    *,
    ledger: CostLedger,
    reservation: str | bool,
    session_id: str,
    provider: str,
    result: dict[str, Any],
    reported_cost: Decimal | None,
    cost_cap: float,
    daily_cap: float,
) -> dict[str, Any]:
    if reported_cost is not None:
        cost_error = _record_reported_hosted_cost(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider=provider,
            reported_cost=reported_cost,
            cost_cap=cost_cap,
            daily_cap=daily_cap,
        )
        if cost_error:
            return cost_error
    else:
        release_error = _release_or_error(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider=provider,
            cost_cap=cost_cap,
        )
        if release_error:
            return release_error
    return _provider_result_envelope(result)


def _run_browserbase(
    *,
    task: str,
    max_steps: int,
    max_duration_sec: int,
    max_cost_usd: float,
) -> dict[str, Any]:
    env = provider_env({"BROWSERBASE_API_KEY"})
    api_key = env.get("BROWSERBASE_API_KEY")
    if not api_key:
        return envelope(
            command="interactive-browser",
            status="quota_or_key_missing",
            error={"code": "browserbase_credentials_missing"},
        )
    cost_cap, daily_cap, limit_error = _hosted_limits(max_cost_usd)
    if limit_error:
        return limit_error
    session_id = _hosted_session_id_or_error()
    if isinstance(session_id, dict):
        return session_id
    reserved = _reserve_hosted_or_error(
        provider="browserbase",
        session_id=session_id,
        cost_cap=cost_cap,
        daily_cap=daily_cap,
    )
    if isinstance(reserved, dict):
        return reserved
    ledger, reservation = reserved
    try:
        browserbase_stagehand = importlib.import_module(
            "browser_fetch_router.providers.browserbase_stagehand"
        )
        result = browserbase_stagehand.run_task(
            task=task,
            api_key=api_key,
            project_id=os.environ.get("BROWSERBASE_PROJECT_ID"),
            model_name="google/gemini-2.5-flash",
            max_steps=max_steps,
            max_duration_sec=max_duration_sec,
        )
    except Exception:
        release_error = _release_or_error(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider="browserbase",
            cost_cap=cost_cap,
        )
        if release_error:
            return release_error
        return _provider_result_envelope({
            "status": "provider_unavailable",
            "provider": "browserbase",
            "error": {"code": "browserbase_exception"},
            "evidence": {
                "provider": "browserbase",
                "session_id": session_id,
                "reason": "provider_exception",
            },
        })
    return _finalize_hosted_result(
        ledger=ledger,
        reservation=reservation,
        session_id=session_id,
        provider="browserbase",
        result=result,
        cost_cap=cost_cap,
        daily_cap=daily_cap,
        release_unreported_success=False,
    )


def _run_cloud(
    *,
    task: str,
    max_steps: int,
    max_duration_sec: int,
    max_cost_usd: float,
) -> dict[str, Any]:
    env = provider_env({"BROWSER_USE_API_KEY"})
    api_key = env.get("BROWSER_USE_API_KEY")
    if not api_key:
        return envelope(
            command="interactive-browser",
            status="quota_or_key_missing",
            error={"code": "browser_use_cloud_key_missing"},
        )
    cost_cap, daily_cap, limit_error = _hosted_limits(max_cost_usd)
    if limit_error:
        return limit_error
    session_id = _hosted_session_id_or_error()
    if isinstance(session_id, dict):
        return session_id
    reserved = _reserve_hosted_or_error(
        provider="browser-use-cloud",
        session_id=session_id,
        cost_cap=cost_cap,
        daily_cap=daily_cap,
    )
    if isinstance(reserved, dict):
        return reserved
    ledger, reservation = reserved
    try:
        from browser_fetch_router.providers import browser_use_cloud

        result = browser_use_cloud.run_task(
            task=task,
            api_key=api_key,
            max_steps=max_steps,
            max_duration_sec=max_duration_sec,
            max_cost_usd=cost_cap,
        )
    except Exception:
        release_error = _release_or_error(
            ledger=ledger,
            reservation=reservation,
            session_id=session_id,
            provider="browser-use-cloud",
            cost_cap=cost_cap,
        )
        if release_error:
            return release_error
        return _provider_result_envelope({
            "status": "provider_unavailable",
            "provider": "browser-use-cloud",
            "error": {"code": "browser_use_cloud_exception"},
            "evidence": {
                "provider": "browser-use-cloud",
                "session_id": session_id,
                "reason": "provider_exception",
            },
        })
    return _finalize_hosted_result(
        ledger=ledger,
        reservation=reservation,
        session_id=session_id,
        provider="browser-use-cloud",
        result=result,
        cost_cap=cost_cap,
        daily_cap=daily_cap,
        release_unreported_success=True,
    )


def run_interactive_browser(
    task: str,
    *,
    provider: str | None = None,
    allow_hosted_browser: bool = False,
    confirm_irreversible: str | None = None,
    max_steps: int = 10,
    max_duration_sec: int = 300,
    max_cost_usd: float = HOSTED_BROWSER_DEFAULT_COST_USD,
) -> dict[str, Any]:
    """Dispatch an interactive browser task.

    Daily-use provider choices are limited to implemented hosted providers.
    Local interactive mode is deliberately not advertised until it has a
    credential-safe end-to-end launch path.
    """
    tier = classify_action(task)
    confirm = require_action_confirmation(
        tier,
        stdin_is_tty=os.isatty(0) if hasattr(os, "isatty") else False,
        confirmation=confirm_irreversible,
    )
    if confirm.get("status") != "ok":
        return confirm

    # Provider selection.
    selected = provider or _default_provider()
    if selected == "local":
        return envelope(
            command="interactive-browser",
            status="usage_error",
            error={
                "code": "provider_not_advertised",
                "provider": "local",
                "message": "Local interactive mode is not a daily-use provider in this build.",
            },
        )

    if selected in {"browserbase", "cloud"} and not allow_hosted_browser:
        return envelope(
            command="interactive-browser",
            status="approval_required",
            error={
                "code": "hosted_browser_requires_opt_in",
                "message": "Pass --allow-hosted-browser to use a hosted provider",
            },
            approval={"required": True, "scope": f"hosted-browser:{selected}"},
        )

    if selected == "browserbase":
        return _run_browserbase(
            task=task,
            max_steps=max_steps,
            max_duration_sec=max_duration_sec,
            max_cost_usd=max_cost_usd,
        )

    if selected == "cloud":
        return _run_cloud(
            task=task,
            max_steps=max_steps,
            max_duration_sec=max_duration_sec,
            max_cost_usd=max_cost_usd,
        )

    return envelope(
        command="interactive-browser",
        status="usage_error",
        error={"code": "unknown_provider", "provider": selected},
    )
