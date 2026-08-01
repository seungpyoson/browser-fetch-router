from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from browser_fetch_router.env_allowlist import validate_provider_credential
from browser_fetch_router.http_client import SafeHttpClient
from browser_fetch_router.quality import assess_quality
from browser_fetch_router.url_safety import SafetyError

JINA_API_KEY_ENV = "JINA_API_KEY"


def reader_url(url: str) -> str:
    return f"https://r.jina.ai/{url}"


def prepare_authenticated_client(
    http_client: object | None = None,
) -> tuple[object, Callable[..., Any]] | None:
    """Return a client and its bound authenticated call, or ``None``.

    This check has no network side effects and intentionally needs no
    credential. Routing calls it before consuming authenticated burst capacity;
    direct adapter calls reuse it so both entry points enforce the same client
    contract.
    """
    client = http_client or SafeHttpClient()
    try:
        call = client.get_text
        inspect.signature(call).bind(
            "https://r.jina.ai/https://example.invalid/",
            max_bytes=10_000_000,
            extra_headers={},
        )
    except (AttributeError, TypeError, ValueError):
        return None
    return client, call


def fetch(
    url: str,
    ctx: dict[str, Any],
    *,
    credential: str | None = None,
    http_client: object | None = None,
    _authenticated_get_text: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    client = http_client or SafeHttpClient()
    target = reader_url(url)
    allow_auth = bool(ctx.get("allow_jina_auth", False))

    try:
        if not allow_auth:
            response = client.get_text(target, max_bytes=10_000_000)
        else:
            if credential is None:
                return _result(
                    "quota_or_key_missing",
                    url=target,
                    error={
                        "code": "jina_key_missing",
                        "message": (
                            "JINA_API_KEY is required for explicit Jina authentication"
                        ),
                    },
                )
            if not validate_provider_credential(JINA_API_KEY_ENV, credential):
                return _result(
                    "quota_or_key_missing",
                    url=target,
                    error={
                        "code": "jina_key_malformed",
                        "message": "JINA_API_KEY is malformed",
                    },
                )
            call = _authenticated_get_text
            if call is None:
                prepared_client = prepare_authenticated_client(client)
                if prepared_client is None:
                    return _result(
                        "tool_setup_failed",
                        url=target,
                        error={
                            "code": "jina_http_client_incompatible",
                            "message": (
                                "Configured HTTP client cannot make authenticated "
                                "Jina requests"
                            ),
                        },
                    )
                client, call = prepared_client
            headers = {"Authorization": f"Bearer {credential}"}
            try:
                response = call(
                    target,
                    max_bytes=10_000_000,
                    extra_headers=headers,
                )
            except TypeError:
                return _result(
                    "internal_error",
                    url=target,
                    error={
                        "code": "jina_http_client_internal_error",
                        "message": "HTTP client failed during a Jina request",
                    },
                )
    except SafetyError:
        raise
    except Exception:
        return _result(
            "provider_unavailable",
            url=target,
            error={
                "code": "jina_request_failed",
                "message": "Jina Reader request failed",
            },
        )
    if response.status_code == 401 and not allow_auth:
        return _result(
            "auth_required",
            url=target,
            error={
                "code": "jina_auth_required",
                "http_status": 401,
                "message": "Jina Reader requires explicit authenticated access",
                "retry_flag": "--allow-jina-auth",
            },
        )
    if response.status_code == 401:
        return _result(
            "quota_or_key_missing",
            url=target,
            error={
                "code": "jina_auth_failed",
                "http_status": 401,
                "message": "Jina Reader rejected the configured credential",
            },
        )
    if response.status_code == 403:
        return _result(
            "quota_or_key_missing",
            url=target,
            error={
                "code": "jina_access_or_quota_denied",
                "http_status": 403,
                "message": "Jina Reader denied access or account quota",
            },
        )
    if response.status_code == 429:
        return _result(
            "rate_limited",
            url=target,
            error={"code": "jina_rate_limited", "http_status": 429},
        )
    if response.status_code == 404:
        return _result("private_or_deleted", url=target, error={"code": "jina_not_found"})
    if response.status_code >= 400:
        return _result(
            "provider_unavailable",
            url=target,
            error={
                "code": "jina_http_error",
                "http_status": response.status_code,
            },
        )
    text = response.text
    quality = assess_quality(text, text)  # Jina returns markdown; raw_html≈text.
    blocked = quality.get("blocked_signals") or []
    if "captcha_required" in blocked or "js_challenge" in blocked:
        return _result(
            "blocked_needs_browser",
            url=target,
            error={"code": "jina_blocked_signal", "signals": blocked},
        )
    if "login_wall" in blocked:
        return _result(
            "auth_required",
            url=target,
            error={"code": "jina_login_wall"},
        )
    if not quality.get("passes_quality_gate"):
        return _result(
            "insufficient_content",
            url=target,
            error={"code": "jina_low_quality", "quality": quality},
        )
    title = _extract_first_line(text) if text else None
    return _result("ok", url=target, title=title, content_markdown=text, quality=quality)


def _extract_first_line(text: str) -> str | None:
    for line in text.splitlines():
        line = line.strip("# \t")
        if line:
            return line[:200]
    return None


def _result(status: str, *, url: str, title: str | None = None, content_markdown: str | None = None, error: dict[str, Any] | None = None, quality: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        "status": status,
        "title": title,
        "content_markdown": content_markdown,
        "provider": "jina-reader",
        "route": "jina-reader",
        "evidence": {"provider_url": url},
        "error": error,
    }
    if quality is not None:
        out["evidence"]["quality"] = quality
    return out
