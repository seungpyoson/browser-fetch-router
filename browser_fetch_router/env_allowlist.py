from __future__ import annotations

import os
import re
from typing import Literal

ProviderCredentialState = Literal["missing", "malformed", "configured"]

# Provider keys we may expose downstream when explicitly required.
KNOWN_PROVIDER_KEYS = frozenset({
    "PARALLEL_API_KEY",
    "JINA_API_KEY",
    "BROWSERBASE_API_KEY",
    "BROWSER_USE_API_KEY",
})

# Agent-context credentials that must NEVER leak to provider adapters or
# spawned subprocesses. Even if the host shell exports them, the CLI strips
# them before invoking providers/browsers.
BLOCKED_AGENT_KEYS = frozenset({
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "CODEX_API_KEY",
    "KIMI_API_KEY",
    "OPENROUTER_API_KEY",
    "MISTRAL_API_KEY",
    "GROQ_API_KEY",
    "TOGETHER_API_KEY",
    "REPLICATE_API_TOKEN",
    "HUGGINGFACE_TOKEN",
    "CO_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GCP_SERVICE_ACCOUNT",
})

SAFE_BASE_ENV_KEYS = frozenset({
    "HOME",
    "PATH",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USER",
    "LOGNAME",
    "TZ",
    "BFR_SESSION_ID",
    "BFR_AGENT",
})


# Track which env-vars we've already warned about in THIS process so a
# provider that calls `provider_credential` repeatedly (retry loops, fall-
# back checks, doctor probes) doesn't flood stderr with duplicate
# warnings. Cleared per-process — a fresh CLI invocation always warns
# once on first encounter, which is the desired forensic + operator
# signal.
_WARNED_MALFORMED_CREDS: set[str] = set()

_BEARER_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")


def _valid_jina_api_key(value: str) -> bool:
    # Jina's current error prose mentions a 65-character shape, but that is
    # not treated as a durable client-side contract.
    return (
        20 <= len(value) <= 256
        and value.startswith("jina_")
        and _BEARER_TOKEN_RE.fullmatch(value) is not None
    )


_PROVIDER_CREDENTIAL_VALIDATORS = {
    "JINA_API_KEY": _valid_jina_api_key,
}


def validate_provider_credential(env_var: str, value: str) -> bool:
    if not value or not value.isascii() or not value.isprintable():
        return False
    validator = _PROVIDER_CREDENTIAL_VALIDATORS.get(env_var)
    return validator(value) if validator is not None else True


def _provider_credential_value_and_state(
    env_var: str,
) -> tuple[str | None, ProviderCredentialState]:
    if env_var not in os.environ:
        return None, "missing"
    value = os.environ[env_var]
    if not validate_provider_credential(env_var, value):
        return None, "malformed"
    return value, "configured"


def provider_credential_state(env_var: str) -> ProviderCredentialState:
    """Report whether a provider credential is absent, malformed, or usable.

    This check is side-effect free so diagnostics can report local
    configuration without emitting warnings or exposing the credential.
    """
    _value, state = _provider_credential_value_and_state(env_var)
    return state


def provider_credential(env_var: str) -> str | None:
    """Read a provider credential, treating empty or malformed values as missing.

    An empty credential, or one containing non-ASCII or non-printable bytes
    (typo, copy-paste artifact, leftover BOM, etc.), cannot be safely placed
    in an HTTP `Authorization` header. Validating at the read boundary avoids
    misclassifying credential configuration as an unsafe URL.

    Warnings are deduplicated per-process via `_WARNED_MALFORMED_CREDS`
    so a provider that calls this function multiple times in a single
    invocation (retry, doctor probe, fallback) only surfaces the warning
    once.
    """
    value, state = _provider_credential_value_and_state(env_var)
    if state == "missing":
        return None
    if state == "malformed":
        if env_var not in _WARNED_MALFORMED_CREDS:
            import sys

            sys.stderr.write(
                f"[bfr] warning: {env_var} is empty or malformed; "
                "treating as unset\n"
            )
            _WARNED_MALFORMED_CREDS.add(env_var)
        return None
    return value


def provider_env(required_keys: set[str]) -> dict[str, str]:
    """Build a minimal env dict for a provider adapter or subprocess.

    Only base keys plus the explicit `required_keys` (intersected with the
    known provider key allowlist) are included. All agent-context credentials
    are dropped even if the caller asks for them — provider code must never
    see another agent's auth material.
    """
    env = {k: v for k, v in os.environ.items() if k in SAFE_BASE_ENV_KEYS}
    for key in required_keys:
        if key in BLOCKED_AGENT_KEYS:
            continue
        if key in KNOWN_PROVIDER_KEYS and key in os.environ:
            env[key] = os.environ[key]
    return env
