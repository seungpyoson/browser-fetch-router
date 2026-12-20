from __future__ import annotations

import copy
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from browser_fetch_router.audit import sanitize_output_payload
from browser_fetch_router.cache import CacheStore, InflightLock, ROUTE_TTLS, cache_key
from browser_fetch_router.cost import (
    PROVIDER_BUCKETS,
    CostLedger,
    CostStoreUnavailable,
    TokenBucket,
    cost_controls_failure_reason,
)
from browser_fetch_router.env_allowlist import (
    provider_credential,
    provider_credential_state,
)
from browser_fetch_router.http_client import SideEffectPolicy
from browser_fetch_router.paths import (
    cache_dir,
    is_storage_permission_oserror,
    state_dir,
)
from browser_fetch_router.providers import fxtwitter as _fxtwitter
from browser_fetch_router.providers import jina as _jina
from browser_fetch_router.providers import parallel as _parallel
from browser_fetch_router.providers import reddit as _reddit
from browser_fetch_router.schema import envelope
from browser_fetch_router.session import is_caller_session_id
from browser_fetch_router.url_safety import normalize_and_validate_url

X_HOSTS = {"x.com", "twitter.com", "www.x.com", "www.twitter.com", "mobile.twitter.com", "m.twitter.com"}
REDDIT_HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "np.reddit.com"}

JINA_ANONYMOUS_CACHE_NAMESPACE = "jina-reader:anonymous:v2"
JINA_AUTHENTICATED_CACHE_NAMESPACE = "jina-reader:authenticated:v2"
JINA_PARALLEL_CACHE_NAMESPACE = "jina-reader:parallel-fallback:v2"

# Parallel Extract is listed at $1 per 1,000 URLs (Extract row of
# https://docs.parallel.ai/getting-started/pricing, checked 2026-12-11; not
# checked against a bill). Each fallback call sends one URL, so the ledger
# records each call at this price, and the caps below are in effect 50
# calls per session and 500 per UTC day, per state directory.
PARALLEL_EXTRACT_COST_USD = 0.001
PARALLEL_SESSION_COST_CAP_USD = 0.05
PARALLEL_DAILY_COST_CAP_USD = 0.50
# Parallel has its own budget: hosted-browser spend does not count toward
# it, Parallel never locks a session out of hosted browsers, and a session
# that hosted browsers locked out can still make Parallel calls.
PARALLEL_COST_POOL = frozenset({"parallel"})

# Module-level fetch functions so tests can monkeypatch them.
fetch_fxtwitter = _fxtwitter.fetch
fetch_reddit = _reddit.fetch
fetch_jina = _jina.fetch
fetch_parallel = _parallel.fetch


def classify_route(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host in X_HOSTS:
        return "fxtwitter"
    if host in REDDIT_HOSTS:
        return "reddit-json"
    return "jina-reader"


def read_web(
    url: str,
    *,
    allow_jina_auth: bool = False,
    allow_paid: bool = False,
    no_cache: bool = False,
    strict_side_effects: bool = False,
    allow_side_effects: bool = False,
    max_chars: int = 50_000,
    session_id: str | None = None,
    invoking_agent: str | None = None,
    http_client: object | None = None,
    http_client_factory: Callable[[str], object] | None = None,
) -> dict[str, Any]:
    """Route a URL to its provider, apply quality + truncation, cache, audit.

    Any UnsafeUrl raised anywhere in this orchestration is converted to an
    `unsafe_url_blocked` envelope (exit code 4). Safety errors must not
    escape as `internal_error`.
    """
    # SafetyError propagates from this function. The CLI dispatch layer
    # (`cli._safe_dispatch`) catches all exceptions and converts them into
    # structured envelopes. Local try/except is reserved for cases that need
    # a richer envelope than the dispatcher produces.
    normalized = normalize_and_validate_url(url)
    route = classify_route(normalized)
    side_effect_policy = SideEffectPolicy(
        strict=strict_side_effects, allow=allow_side_effects
    )
    ctx: dict[str, Any] = {
        "session_id": session_id,
        "invoking_agent": invoking_agent,
        "allow_jina_auth": allow_jina_auth,
        "allow_paid": allow_paid,
        "side_effect_policy": side_effect_policy,
    }

    cache_root = cache_dir() / "web"
    cache: CacheStore | None = None
    if not no_cache:
        try:
            cache = CacheStore(cache_root)
        except OSError as exc:
            if is_storage_permission_oserror(exc, cache_root):
                sys.stderr.write(
                    f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                    f"{type(exc).__name__}\n"
                )
                cache = None
            else:
                raise
    if route == "jina-reader":
        mode_namespace = (
            JINA_AUTHENTICATED_CACHE_NAMESPACE
            if allow_jina_auth
            else JINA_ANONYMOUS_CACHE_NAMESPACE
        )
        mode_key = cache_key(mode_namespace, normalized)
        shared_key = cache_key(JINA_PARALLEL_CACHE_NAMESPACE, normalized)
        lookup_keys = (mode_key, shared_key)
    else:
        mode_key = cache_key(route, normalized)
        shared_key = None
        lookup_keys = (mode_key,)

    if cache is not None:
        try:
            cached = _read_first_cached(cache, lookup_keys)
        except OSError as exc:
            if is_storage_permission_oserror(exc, cache_root):
                sys.stderr.write(
                    f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                    f"{type(exc).__name__}\n"
                )
                cache = None
                cached = None
            else:
                raise
        if cached is not None:
            return _finalize(
                cached,
                normalized,
                route,
                max_chars,
                cached_hit=True,
                session_id=session_id,
                invoking_agent=invoking_agent,
            )

    lock = None
    if cache is not None:
        try:
            lock = InflightLock(cache_root, mode_key)
        except OSError as exc:
            if is_storage_permission_oserror(exc, cache_root):
                sys.stderr.write(
                    f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                    f"{type(exc).__name__}\n"
                )
                lock = None
                cache = None
            else:
                raise
    try:
        if lock is not None:
            try:
                lock.acquire(timeout_seconds=5.0)
            except OSError as exc:
                if is_storage_permission_oserror(exc, cache_root):
                    sys.stderr.write(
                        f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                        f"{type(exc).__name__}\n"
                    )
                    lock.release()
                    lock = None
                    cache = None
                else:
                    raise
            if lock is not None and cache is not None:
                try:
                    cached = _read_first_cached(cache, lookup_keys)
                except OSError as exc:
                    if is_storage_permission_oserror(exc, cache_root):
                        sys.stderr.write(
                            f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                            f"{type(exc).__name__}\n"
                        )
                        cache = None
                        cached = None
                    else:
                        raise
                if cached is not None:
                    return _finalize(
                        cached,
                        normalized,
                        route,
                        max_chars,
                        cached_hit=True,
                        session_id=session_id,
                        invoking_agent=invoking_agent,
                    )

        credential: str | None = None
        primary_client: object | None = None
        jina_authenticated_get_text: Callable[..., Any] | None = None
        if route == "jina-reader" and allow_jina_auth:
            credential_state = provider_credential_state("JINA_API_KEY")
            if credential_state != "configured":
                result = _jina_local_result(
                    "quota_or_key_missing",
                    code=(
                        "jina_key_missing"
                        if credential_state == "missing"
                        else "jina_key_malformed"
                    ),
                    message=(
                        "JINA_API_KEY is required for explicit Jina authentication"
                        if credential_state == "missing"
                        else "JINA_API_KEY is malformed"
                    ),
                )
            else:
                credential = provider_credential("JINA_API_KEY")
                if credential is None:
                    result = _jina_local_result(
                        "quota_or_key_missing",
                        code="jina_key_malformed",
                        message="JINA_API_KEY is malformed",
                    )
                else:
                    primary_client = _resolve_provider_client(
                        route,
                        primary_route=route,
                        http_client=http_client,
                        http_client_factory=http_client_factory,
                    )
                    prepared_client = _jina.prepare_authenticated_client(
                        primary_client
                    )
                    if prepared_client is None:
                        result = _jina_local_result(
                            "tool_setup_failed",
                            code="jina_http_client_incompatible",
                            message=(
                                "Configured HTTP client cannot make "
                                "authenticated Jina requests"
                            ),
                        )
                    else:
                        (
                            primary_client,
                            jina_authenticated_get_text,
                        ) = prepared_client
                        result = _consume_jina_bucket()
        else:
            result = None

        if result is None:
            if primary_client is None:
                primary_client = _resolve_provider_client(
                    route,
                    primary_route=route,
                    http_client=http_client,
                    http_client_factory=http_client_factory,
                )
            primary = _dispatch_primary(
                route,
                normalized,
                ctx,
                credential=credential,
                http_client=primary_client,
                jina_authenticated_get_text=jina_authenticated_get_text,
            )
            result, already_shaped, fallback_cached = _maybe_paid_fallback(
                primary,
                normalized,
                route,
                ctx,
                primary_client=primary_client,
                http_client=http_client,
                http_client_factory=http_client_factory,
                cache=cache,
                cache_root=cache_root,
                shared_key=shared_key,
            )
        else:
            already_shaped = False
            fallback_cached = False

        payload = (
            result
            if already_shaped
            else _shape_envelope(result, normalized, route)
        )
        if fallback_cached:
            return _finalize(
                payload,
                normalized,
                route,
                max_chars,
                cached_hit=True,
                session_id=session_id,
                invoking_agent=invoking_agent,
            )
        if cache is not None and payload.get("status") == "ok":
            if payload.get("provider") != "parallel":
                _write_cache(cache, mode_key, payload, route=route)
        return _finalize(
            payload,
            normalized,
            route,
            max_chars,
            cached_hit=False,
            session_id=session_id,
            invoking_agent=invoking_agent,
        )
    finally:
        if lock is not None:
            lock.release()


def _read_first_cached(
    cache: CacheStore,
    keys: tuple[str, ...],
) -> dict[str, Any] | None:
    for key in keys:
        cached = cache.read(key)
        if cached is not None:
            return cached
    return None


def _write_cache(
    cache: CacheStore,
    key: str,
    payload: dict[str, Any],
    *,
    route: str,
) -> None:
    provider_used = payload.get("provider")
    ttl = ROUTE_TTLS.get(provider_used, ROUTE_TTLS.get(route, 300))
    try:
        cache.write(key, payload, ttl_seconds=ttl)
    except OSError as exc:
        sys.stderr.write(
            f"[bfr] warning: cache_write_failed route={route} key={key[:8]}…: "
            f"{type(exc).__name__}: {exc}\n"
        )


def _resolve_provider_client(
    provider_id: str,
    *,
    primary_route: str,
    http_client: object | None,
    http_client_factory: Callable[[str], object] | None,
) -> object | None:
    if http_client_factory is not None:
        return http_client_factory(provider_id)
    if provider_id == primary_route:
        return http_client
    return None


def _consume_jina_bucket() -> dict[str, Any] | None:
    bucket_config = PROVIDER_BUCKETS["jina-reader-auth"]
    try:
        bucket = TokenBucket(
            state_dir() / "cost.db",
            "jina-reader-auth",
            capacity=int(bucket_config["capacity"]),
            refill_seconds=float(bucket_config["refill_seconds"]),
        )
        if bucket.consume():
            return None
        retry_after = bucket.retry_after_seconds()
    except CostStoreUnavailable:
        return _jina_local_result(
            "tool_setup_failed",
            code="jina_limiter_unavailable",
            message="Authenticated Jina rate limiter is unavailable",
        )
    return _jina_local_result(
        "rate_limited",
        code="jina_local_rate_limited",
        message="Authenticated Jina request is locally rate limited",
        retry_after_seconds=retry_after,
    )


def _jina_local_result(
    status: str,
    *,
    code: str,
    message: str,
    retry_after_seconds: float | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if retry_after_seconds is not None:
        error["retry_after_seconds"] = retry_after_seconds
    return {
        "status": status,
        "provider": "jina-reader",
        "route": "jina-reader",
        "evidence": {},
        "error": error,
    }


def _dispatch_primary(
    route: str,
    url: str,
    ctx: dict[str, Any],
    *,
    credential: str | None,
    http_client: object | None,
    jina_authenticated_get_text: Callable[..., Any] | None,
) -> dict[str, Any]:
    if route == "fxtwitter":
        return fetch_fxtwitter(url, ctx, http_client=http_client)
    if route == "reddit-json":
        return fetch_reddit(url, ctx, http_client=http_client)
    kwargs: dict[str, Any] = {
        "credential": credential,
        "http_client": http_client,
    }
    if jina_authenticated_get_text is not None:
        kwargs["_authenticated_get_text"] = jina_authenticated_get_text
    return fetch_jina(url, ctx, **kwargs)


def _maybe_paid_fallback(
    primary: dict[str, Any],
    url: str,
    route: str,
    ctx: dict[str, Any],
    *,
    primary_client: object | None,
    http_client: object | None,
    http_client_factory: Callable[[str], object] | None,
    cache: CacheStore | None,
    cache_root: Path,
    shared_key: str | None,
) -> tuple[dict[str, Any], bool, bool]:
    """For generic web (jina-reader): if primary fails quality (insufficient_content)
    Parallel can be tried with --allow-paid. blocked_needs_browser/auth_required/
    captcha route to interactive-browser instead. Reddit/X never fall back to
    Parallel in v1."""
    if route != "jina-reader":
        return primary, False, False
    status = primary.get("status")
    # Only "insufficient_content" is a candidate for paid extraction. Browser-
    # required statuses route to interactive-browser, not Parallel.
    if status != "insufficient_content":
        return primary, False, False
    if not ctx.get("allow_paid"):
        return (
            {
                **primary,
                "status": "quota_or_key_missing",
                "error": {
                    "code": "paid_fallback_not_allowed",
                    "message": "Jina returned low-quality content. Pass --allow-paid to try Parallel.",
                    "primary_status": status,
                },
            },
            False,
            False,
        )

    def dispatch_parallel() -> dict[str, Any]:
        parallel_client = _resolve_provider_client(
            "parallel",
            primary_route=route,
            http_client=http_client,
            http_client_factory=http_client_factory,
        )
        if primary_client is not None and parallel_client is primary_client:
            return _jina_local_result(
                "tool_setup_failed",
                code="provider_client_isolation_failed",
                message="Jina and Parallel require distinct HTTP clients",
            )
        return _capped_parallel_fetch(url, ctx, http_client=parallel_client)

    if cache is None or shared_key is None:
        return dispatch_parallel(), False, False

    try:
        shared_lock = InflightLock(cache_root, shared_key)
    except OSError as exc:
        if is_storage_permission_oserror(exc, cache_root):
            sys.stderr.write(
                f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                f"{type(exc).__name__}\n"
            )
            return dispatch_parallel(), False, False
        raise
    try:
        try:
            lock_acquired = shared_lock.acquire(timeout_seconds=5.0)
            cached = cache.read(shared_key)
        except OSError as exc:
            if is_storage_permission_oserror(exc, cache_root):
                sys.stderr.write(
                    f"[bfr] warning: cache_disabled_permission_denied path={cache_root}: "
                    f"{type(exc).__name__}\n"
                )
                return dispatch_parallel(), False, False
            raise
        if cached is not None:
            return cached, True, True
        if not lock_acquired:
            # Best-effort timeout policy: proceed without claiming exactly-once
            # paid dispatch. A later cache write still reduces future repeats.
            pass
        result = dispatch_parallel()
        if result.get("status") != "ok":
            return result, False, False
        payload = _shape_envelope(result, url, route)
        _write_cache(cache, shared_key, payload, route=route)
        return payload, True, False
    finally:
        shared_lock.release()


def _capped_parallel_fetch(
    url: str,
    ctx: dict[str, Any],
    *,
    http_client: object | None,
) -> dict[str, Any]:
    """Make one paid Parallel call only after the shared rate bucket and the
    cost ledger both allow it. Fails closed: if either control cannot be
    checked, no paid call is made. The caller's session id is required
    and checked first, then the key; the token and ledger row are taken in
    one transaction, so a refused attempt spends neither."""
    session_id = ctx.get("session_id")
    if not is_caller_session_id(session_id):
        # Missing, or generated for this process because BFR_SESSION_ID is
        # unset: the per-session cap would start over on every CLI call.
        return _parallel_local_result(
            "usage_error",
            code="parallel_session_id_missing",
            message=(
                "Parallel spend is capped per session: set BFR_SESSION_ID to "
                "one id per task and reuse it for every call in that task"
            ),
            env="BFR_SESSION_ID",
        )
    api_key = _parallel.require_key()
    if api_key is None:
        return _parallel.key_missing_result(url)
    bucket_config = PROVIDER_BUCKETS["parallel"]
    cost_db = state_dir() / "cost.db"
    try:
        bucket = TokenBucket(
            cost_db,
            "parallel",
            capacity=int(bucket_config["capacity"]),
            refill_seconds=float(bucket_config["refill_seconds"]),
        )
        reservation = CostLedger(cost_db).reserve_metered(
            session_id,
            "parallel",
            PARALLEL_EXTRACT_COST_USD,
            bucket=bucket,
            request_cap=PARALLEL_EXTRACT_COST_USD,
            session_cap=PARALLEL_SESSION_COST_CAP_USD,
            daily_cap=PARALLEL_DAILY_COST_CAP_USD,
            pool=PARALLEL_COST_POOL,
            session_lockout=False,
        )
    except (CostStoreUnavailable, sqlite3.Error, OSError) as exc:
        return _parallel_local_result(
            "tool_setup_failed",
            code="parallel_cost_controls_unavailable",
            message="Parallel rate limiter or cost ledger is unavailable; no paid call was made",
            reason=cost_controls_failure_reason(exc),
        )
    if reservation.status == "rate_limited":
        return _parallel_local_result(
            "rate_limited",
            code="parallel_local_rate_limited",
            message="Parallel Extract is locally rate limited; no paid call was made",
            retry_after_seconds=reservation.retry_after_seconds,
        )
    if reservation.status != "reserved":
        return _parallel_local_result(
            "cost_cap_exceeded",
            code="parallel_cost_cap_exceeded",
            message="Parallel Extract cost cap reached; no paid call was made",
            session_cap_usd=PARALLEL_SESSION_COST_CAP_USD,
            daily_cap_usd=PARALLEL_DAILY_COST_CAP_USD,
        )
    # Every dispatched call keeps its ledger row, including failures and
    # exceptions: whether Parallel bills a failed request is not known, so
    # the ledger records the attempt. The key validated above is the one
    # sent, so the environment is not read a second time.
    return fetch_parallel(url, ctx, http_client=http_client, api_key=api_key)


def _parallel_local_result(
    status: str,
    *,
    code: str,
    message: str,
    **error_fields: Any,
) -> dict[str, Any]:
    return {
        "status": status,
        "provider": "parallel",
        "route": "parallel",
        "evidence": {},
        "error": {"code": code, "message": message, **error_fields},
    }


def _shape_envelope(result: dict[str, Any], url: str, route: str) -> dict[str, Any]:
    payload = envelope(
        command="read-web",
        status=result.get("status", "internal_error"),
        url=url,
        route=route,
        provider=result.get("provider"),
        title=result.get("title"),
        content_markdown=result.get("content_markdown"),
        evidence=result.get("evidence"),
        quality=(result.get("evidence") or {}).get("quality"),
        error=result.get("error"),
    )
    return sanitize_output_payload(payload)


def _finalize(
    payload: dict[str, Any],
    url: str,
    route: str,
    max_chars: int,
    *,
    cached_hit: bool,
    session_id: str | None,
    invoking_agent: str | None,
) -> dict[str, Any]:
    """Decorate a shaped envelope with per-call session/cached/audit fields
    and apply truncation. Deep-copies the input so the caller's payload
    (especially a cached envelope shared with subsequent reads) is never
    mutated."""
    payload = copy.deepcopy(payload)
    if payload.get("evidence") is None:
        payload["evidence"] = {}
    payload["evidence"]["cached"] = cached_hit
    payload["evidence"]["session_id"] = session_id
    payload["evidence"]["invoking_agent"] = invoking_agent
    content = payload.get("content_markdown")
    if isinstance(content, str) and max_chars > 0 and len(content) > max_chars:
        original = len(content)
        payload["content_markdown"] = content[:max_chars] + f"\n\n[TRUNCATED after {max_chars} chars]"
        payload["evidence"]["truncated"] = True
        payload["evidence"]["original_chars"] = original
    else:
        payload["evidence"]["truncated"] = False
    error_code = (payload.get("error") or {}).get("code")
    if error_code == "jina_auth_required":
        payload["next_path"] = "read-web"
    elif payload.get("status") in {
        "blocked_needs_browser",
        "captcha_required",
        "auth_required",
    }:
        payload["next_path"] = "interactive-browser"
    # Audit emission moved to cli._emit dispatcher (single source of truth).
    # The dispatcher reads route + cached + session_id + invoking_agent
    # from the returned envelope's `route` field and `evidence` block, so
    # no per-handler audit call is needed.
    return payload
