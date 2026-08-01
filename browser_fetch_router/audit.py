from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from browser_fetch_router.paths import (
    append_durable_line,
    ensure_private_dir,
    state_dir,
)

SENSITIVE_QUERY_KEYS = {
    "token",
    "signature",
    "sig",
    "key",
    "api_key",
    "auth",
    "code",
    "state",
    "session",
    "access_token",
    "refresh_token",
    "id_token",
}
# Secret-text redaction patterns — class-level enumeration of cloud
# provider, version control, and AI/ML credential formats whose plaintext
# must never reach `audit.jsonl`. The token-corpus that DRIVES this set
# lives in `tests/browser_fetch_router/test_round17_replication.py`
# (`MODERN_SECRET_TOKENS`) and the older `tests/.../test_audit.py`
# fixtures. The class-level invariant: every prefix in the corpus must
# be redacted by at least one pattern below. The Class-A round-17 fix
# expanded the set from the legacy {Bearer, sk-, xox, JWT, AKIA, ghp_,
# ghs_} list to cover modern token formats that all four external
# reviewers (GPT, DeepSeek, GLM, Kimi) flagged as missing.
SECRET_TEXT_PATTERNS = [
    re.compile(r"Bearer\s+\S+", re.IGNORECASE),
    # OpenAI-style API key (`sk-...`). The trailing `-` distinguishes
    # this from Stripe (`sk_live_...` / `sk_test_...`) which have an
    # underscore in position 3 and need their own pattern below.
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    # Conservative superset of accepted Jina Bearer credentials. The
    # validator requires at least 15 characters after `jina_`; redaction
    # intentionally has no upper bound and permits `=` anywhere so a
    # malformed or future credential shape cannot become a logging escape.
    re.compile(r"jina_[A-Za-z0-9._~+/\-=]{15,}"),
    re.compile(r"xox[bpars]-[A-Za-z0-9-]+"),
    re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    # GitHub: classic PAT (ghp_), server PAT (ghs_), OAuth (gho_), refresh
    # (ghr_), user-to-server (ghu_). Fixed-length 36-char body matches the
    # GitHub-published spec for non-fine-grained tokens.
    re.compile(r"gh[psoru]_[A-Za-z0-9]{36}"),
    # Stripe: live/test secret keys. Body charset is base62 + `_` per
    # Stripe's published format; minimum length 24 to avoid false
    # positives on words like `sk_REDACTED_TEST_FIXTURE`.
    re.compile(r"sk_(?:live|test)_[A-Za-z0-9_]{24,}"),
    # GitHub fine-grained PAT (released 2022). Distinct from the classic
    # ghp_ prefix; minimum body length 22 covers all observed real
    # tokens (real ones run ~80+ chars).
    re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
    # GitLab personal/project/group access tokens.
    re.compile(r"glpat-[A-Za-z0-9_\-]{20,}"),
    # Sendgrid API keys. Three dot-separated segments; per Sendgrid spec
    # segment 2 is 22 chars and segment 3 is 43 chars.
    re.compile(r"SG\.[A-Za-z0-9_\-]{22,}\.[A-Za-z0-9_\-]{43,}"),
    # Google API keys (Maps, Cloud, etc.). Body is fixed 35 chars.
    re.compile(r"AIza[A-Za-z0-9_\-]{35}"),
    # Twilio API key SID. Two prefix variants, each followed by 32 hex
    # chars. SK = API Key (most common); AC = Account SID (less
    # sensitive but still PII).
    re.compile(r"(?:SK|AC)[0-9a-fA-F]{32}"),
]

REDACTED = "[redacted]"
_MAX_DECODE_PASSES = 8

# Only these locally constructed machine codes may bypass Jina-shaped secret
# detection, and only at the envelope's exact ``error.code`` path. A generic
# nested field named ``code`` is provider/result data and must be scrubbed.
_TRUSTED_JINA_ERROR_CODES = frozenset({
    "jina_access_or_quota_denied",
    "jina_auth_failed",
    "jina_auth_required",
    "jina_blocked_signal",
    "jina_http_client_incompatible",
    "jina_http_client_internal_error",
    "jina_http_error",
    "jina_key_malformed",
    "jina_key_missing",
    "jina_limiter_unavailable",
    "jina_local_rate_limited",
    "jina_login_wall",
    "jina_low_quality",
    "jina_not_found",
    "jina_rate_limited",
    "jina_request_failed",
})


def _decoded_views(
    value: str,
    *,
    max_passes: int = _MAX_DECODE_PASSES,
) -> tuple[list[str], bool]:
    """Return bounded percent-decoded scan views without emitting them.

    The boolean is true when decoding could still progress after the work
    budget. Callers must fail closed by redacting the complete audited
    field in that case.
    """
    views = [value]
    current = value
    for _ in range(max_passes):
        decoded = unquote(current)
        if decoded == current:
            return views, False
        views.append(decoded)
        current = decoded
    return views, unquote(current) != current


def _redact_plaintext(value: str) -> str:
    redacted = value
    for pattern in SECRET_TEXT_PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def _secret_matches(value: str) -> list[str]:
    return [
        match.group(0)
        for pattern in SECRET_TEXT_PATTERNS
        for match in pattern.finditer(value)
    ]


def _multi_view_matches(value: str) -> tuple[list[str], bool]:
    views, exhausted = _decoded_views(value)
    return [
        match
        for view in views
        for match in _secret_matches(view)
    ], exhausted


def _sanitize_component(value: str) -> tuple[str, bool, bool]:
    """Sanitize one URL component.

    Returns ``(value, changed, decode_budget_exhausted)``. A match visible
    only after decoding redacts the complete component because decoded
    source offsets cannot be mapped safely back to its original bytes.
    """
    matches, exhausted = _multi_view_matches(value)
    if exhausted:
        return REDACTED, True, True
    if not matches:
        return value, False, False

    redacted = _redact_plaintext(value)
    if redacted == value:
        return REDACTED, True, False

    residual, residual_exhausted = _multi_view_matches(redacted)
    if residual or residual_exhausted:
        return REDACTED, True, residual_exhausted
    return redacted, True, False


def _component_views(value: str) -> list[str]:
    views, _ = _decoded_views(value)
    return views


def _match_belongs_to_component(match: str, components: list[str]) -> bool:
    return any(
        match in view
        for component in components
        for view in _component_views(component)
    )


def sanitize_audit_input(value: str) -> str:
    """Redact secrets from free-form text and every URL component.

    Percent-decoded representations are scan-only. If a match cannot be
    mapped safely to one original URL component, or decoding still changes
    after eight passes, the complete field is redacted.
    """
    whole_matches, whole_exhausted = _multi_view_matches(value)
    if whole_exhausted:
        return REDACTED

    try:
        parsed = urlsplit(value)
    except ValueError:
        # Invalid URL-shaped input is still audited. Preserve it only when
        # plaintext redaction is sufficient; encoded matches fail closed.
        redacted = _redact_plaintext(value)
        return redacted if not _multi_view_matches(redacted)[0] else REDACTED

    if not (parsed.scheme and parsed.netloc):
        redacted = _redact_plaintext(value)
        residual, exhausted = _multi_view_matches(redacted)
        return REDACTED if residual or exhausted else redacted

    # Netloc/userinfo is not a safely replaceable request component. Any
    # credential match there redacts the complete URL.
    netloc_matches, netloc_exhausted = _multi_view_matches(parsed.netloc)
    if netloc_matches or netloc_exhausted:
        return REDACTED

    components: list[str] = list(parsed.path.split("/"))
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    components.extend(item for pair in query_pairs for item in pair)

    fragment_pairs: list[tuple[str, str]] = []
    if parsed.fragment and "=" in parsed.fragment:
        fragment_pairs = parse_qsl(parsed.fragment, keep_blank_values=True)
        components.extend(item for pair in fragment_pairs for item in pair)
    elif parsed.fragment:
        components.append(parsed.fragment)

    # A whole-input match that spans structural delimiters cannot be mapped
    # safely to one raw component. Whole-URL redaction is deliberately
    # preferred over reconstructing secret-bearing source offsets.
    if any(
        not _match_belongs_to_component(match, components)
        for match in whole_matches
    ):
        return REDACTED

    path_parts: list[str] = []
    for part in parsed.path.split("/"):
        sanitized, _, exhausted = _sanitize_component(part)
        if exhausted:
            return REDACTED
        path_parts.append(sanitized)
    path = "/".join(path_parts)

    sanitized_query: list[tuple[str, str]] = []
    for key, item_value in query_pairs:
        safe_key, _, key_exhausted = _sanitize_component(key)
        safe_value, _, value_exhausted = _sanitize_component(item_value)
        if key_exhausted or value_exhausted:
            return REDACTED
        if key.lower() in SENSITIVE_QUERY_KEYS:
            safe_value = REDACTED
        sanitized_query.append((safe_key, safe_value))
    query = urlencode(sanitized_query)

    fragment = parsed.fragment
    if fragment_pairs:
        sanitized_fragment: list[tuple[str, str]] = []
        for key, item_value in fragment_pairs:
            safe_key, _, key_exhausted = _sanitize_component(key)
            safe_value, _, value_exhausted = _sanitize_component(item_value)
            if key_exhausted or value_exhausted:
                return REDACTED
            if key.lower() in SENSITIVE_QUERY_KEYS:
                safe_value = REDACTED
            sanitized_fragment.append((safe_key, safe_value))
        fragment = urlencode(sanitized_fragment)
    elif fragment:
        fragment, _, exhausted = _sanitize_component(fragment)
        if exhausted:
            return REDACTED

    candidate = urlunsplit(
        (parsed.scheme, parsed.netloc, path, query, fragment)
    )
    final_matches, final_exhausted = _multi_view_matches(candidate)
    if final_matches or final_exhausted:
        return REDACTED
    return candidate


def sanitize_output_payload(
    value: Any,
    *,
    field_name: str | None = None,
    _field_path: tuple[str, ...] = (),
) -> Any:
    """Redact credential-shaped strings before results reach caches or stdout.

    URL fields always receive component-aware query redaction. Other strings
    remain byte-for-byte unchanged unless the multi-view secret detector finds
    a match or exhausts its decode budget.
    """
    if isinstance(value, str):
        # Known, locally constructed top-level error codes are protocol
        # identifiers, not provider prose. No other ``code`` field gets this
        # exemption because evidence and future nested results are untrusted.
        if (
            _field_path == ("error", "code")
            and value in _TRUSTED_JINA_ERROR_CODES
        ):
            return value
        is_url_field = (
            field_name == "url"
            or bool(field_name and field_name.endswith("_url"))
        )
        matches, exhausted = _multi_view_matches(value)
        if is_url_field or matches or exhausted:
            return sanitize_audit_input(value)
        return value
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for key, item in value.items():
            safe_key = sanitize_output_payload(key)
            child_field = key.lower() if isinstance(key, str) else None
            sanitized[safe_key] = sanitize_output_payload(
                item,
                field_name=child_field,
                _field_path=(*_field_path, child_field or ""),
            )
        return sanitized
    if isinstance(value, list):
        return [
            sanitize_output_payload(
                item,
                _field_path=(*_field_path, "[]"),
            )
            for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            sanitize_output_payload(
                item,
                _field_path=(*_field_path, "[]"),
            )
            for item in value
        )
    return value


def append_audit(event: dict[str, object]) -> str:
    audit_id = str(uuid.uuid4())
    event = dict(event)
    event["audit_id"] = audit_id
    event["timestamp"] = datetime.now(UTC).isoformat()
    if isinstance(event.get("input_url_or_task"), str):
        event["input_url_or_task"] = sanitize_audit_input(str(event["input_url_or_task"]))
    ensure_private_dir(state_dir())
    path = state_dir() / "audit.jsonl"
    line = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
    # Routes through the package-wide append helper which enforces the
    # full append-log invariant set: atomic line append (flock +
    # write_all), crash-safe durability (fsync), 0o600 permission, and
    # graceful unlock-then-close ordering. Inlining these primitives
    # here previously omitted fsync — see persistence-contract
    # invariant C / r15-01.
    append_durable_line(path, line)
    return audit_id
