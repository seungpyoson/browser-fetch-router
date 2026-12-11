from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any, Callable

from browser_fetch_router.session import (
    current_session_id,
    is_caller_session_id,
    new_session_id,
)

PAID_FALLBACK_SMOKE_URL = "https://raw.githubusercontent.com/octocat/Hello-World/master/README"
DEFAULT_ACCEPTANCE_TIMEOUT_SECONDS = 30
PAID_ACCEPTANCE_TIMEOUT_SECONDS = 90


def _run(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = DEFAULT_ACCEPTANCE_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    cmd = [sys.executable, "-m", "browser_fetch_router", *args]
    # Merge caller env into a fresh `os.environ` snapshot rather than
    # using `env or {**os.environ}`. The truthiness pattern silently
    # replaced the entire env when the caller passed even one override
    # — so passing `env={"BFR_AGENT": "test"}` would lose PATH /
    # PYTHONPATH / HOME and break the python -m launch on most boxes
    # (Gemini medium on commit f2a99d0). Merge semantics also remove
    # the Python-truthiness foot-gun: `env={}` is unambiguously
    # "inherit only" instead of also-falsy-and-falls-through.
    merged_env = {**os.environ, **(env or {})}
    proc = subprocess.run(
        cmd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=merged_env,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def assert_status(
    args: list[str],
    expected_status: str,
    *,
    env: dict[str, str],
    timeout: int = DEFAULT_ACCEPTANCE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    code, out, err = _run(args, env=env, timeout=timeout)
    try:
        payload = json.loads(out)
    except (ValueError, json.JSONDecodeError):
        return {"ok": False, "reason": "non_json_output", "stdout": out[:500], "stderr": err[:500]}
    actual = payload.get("status")
    return {
        "ok": actual == expected_status,
        "expected_status": expected_status,
        "actual_status": actual,
        "exit_code": code,
    }


def assert_exit(
    args: list[str],
    expected_exit: int,
    *,
    env: dict[str, str],
) -> dict[str, Any]:
    code, out, _err = _run(args, env=env)
    return {
        "ok": code == expected_exit,
        "expected_exit": expected_exit,
        "actual_exit": code,
        "stdout_preview": out[:200],
    }


CASES_LOCAL = [
    ("schema-emits-version", lambda env: assert_exit(["schema", "--json"], 0, env=env)),
    ("doctor-ok", lambda env: assert_exit(["doctor", "--json"], 0, env=env)),
    ("cleanup-empty", lambda env: assert_exit(["cleanup", "--all", "--json"], 0, env=env)),
    # SSRF: literal IPs, obfuscated IPs, scheme blocking.
    ("blocks-loopback", lambda env: assert_status(["read-web", "http://127.0.0.1/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-zero", lambda env: assert_status(["read-web", "http://0/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-zero-net", lambda env: assert_status(["read-web", "http://0.0.0.0/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-ipv6-loopback", lambda env: assert_status(["read-web", "http://[::1]/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-ipv4-mapped-ipv6", lambda env: assert_status(["read-web", "http://[::ffff:127.0.0.1]/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-ula-ipv6", lambda env: assert_status(["read-web", "http://[fc00::1]/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-aws-metadata", lambda env: assert_status(["read-web", "http://169.254.169.254/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-file-scheme", lambda env: assert_status(["read-web", "file:///etc/passwd", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-ftp-scheme", lambda env: assert_status(["read-web", "ftp://example.com/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-javascript-scheme", lambda env: assert_status(["read-web", "javascript:alert(1)", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-int-encoded-loopback", lambda env: assert_status(["read-web", "http://2130706433/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-octal-loopback", lambda env: assert_status(["read-web", "http://017700000001/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-non-default-port", lambda env: assert_status(["read-web", "http://example.com:22/", "--json"], "unsafe_url_blocked", env=env)),
    ("blocks-credentials", lambda env: assert_status(["read-web", "http://user:pass@example.com/", "--json"], "unsafe_url_blocked", env=env)),
]


def _acceptance_session_id() -> str:
    """The session id every child of this acceptance run uses.

    One run is one task, so it has one session id: the caller's
    BFR_SESSION_ID when set, otherwise one minted for this run. Paid
    children refuse an id they generate for themselves, so a run that let
    each child generate its own would fail its paid case. A malformed
    BFR_SESSION_ID raises InvalidSessionId; an id generated earlier in this
    process is not the caller's, so a new one is minted."""
    caller = current_session_id(optional=True)
    if caller is not None and is_caller_session_id(caller):
        return caller
    return new_session_id()


def run_acceptance(*, include_network: bool = False, include_paid: bool = False) -> dict[str, Any]:
    """Run the acceptance suite. Returns a structured summary including
    individual case verdicts and the session id every child ran under.
    Network and paid cases are SKIPPED unless explicitly requested via
    flags."""
    session_id = _acceptance_session_id()
    child_env = {"BFR_SESSION_ID": session_id}
    cases: list[tuple[str, Callable[[dict[str, str]], dict[str, Any]]]] = list(CASES_LOCAL)

    skipped: list[dict[str, Any]] = []
    if not include_network:
        skipped.append({
            "name": "example-read-network",
            "reason": "include_network not set",
        })
    else:
        cases.append((
            "example-read-network",
            lambda env: assert_status(["read-web", "https://example.com/", "--json"], "ok", env=env),
        ))
    if not include_paid:
        skipped.append({
            "name": "parallel-paid-extract",
            "reason": "include_paid not set",
        })
    else:
        cases.append((
            "parallel-paid-extract",
            lambda env: assert_status(
                [
                    "read-web",
                    PAID_FALLBACK_SMOKE_URL,
                    "--allow-paid",
                    "--json",
                    "--no-cache",
                ],
                "ok",
                env=env,
                timeout=PAID_ACCEPTANCE_TIMEOUT_SECONDS,
            ),
        ))

    started = time.time()
    results: list[dict[str, Any]] = []
    passed = 0
    failed = 0
    for name, fn in cases:
        case_started = time.time()
        try:
            outcome = fn(child_env)
            elapsed_ms = int((time.time() - case_started) * 1000)
            outcome["elapsed_ms"] = elapsed_ms
            outcome["name"] = name
            results.append(outcome)
            if outcome.get("ok"):
                passed += 1
            else:
                failed += 1
        except Exception as exc:
            results.append({
                "name": name,
                "ok": False,
                "reason": "case_raised",
                "exception": str(exc)[:300],
                "elapsed_ms": int((time.time() - case_started) * 1000),
            })
            failed += 1
    return {
        "session_id": session_id,
        "passed": passed,
        "failed": failed,
        "skipped": len(skipped),
        "skipped_cases": skipped,
        "cases": results,
        "elapsed_seconds": round(time.time() - started, 3),
    }
