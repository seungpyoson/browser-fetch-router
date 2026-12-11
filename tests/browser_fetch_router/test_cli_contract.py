import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from browser_fetch_router.cli import normalize_argv

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SYNTHETIC_JINA_KEY = "jina_" + "A" * 24


def subprocess_env():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def run_cli(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "browser_fetch_router", *args],
        env=env or subprocess_env(),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def write_fake_global_bfr(
    tmp_path,
    schema_payload,
    *,
    doctor_status="ok",
    package_root=None,
    read_web_help=None,
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / "browser-fetch-router"
    read_web = schema_payload["output_schema"]["commandFlags"].get(
        "read-web",
        {},
    )
    properties = read_web.get("properties", {})
    if read_web_help is None:
        read_web_help = "browser-fetch-router read-web URL"
        if "--allow-jina-auth" in properties:
            read_web_help += " --allow-jina-auth"
    package_root = package_root or str(tmp_path / "site-packages")
    script = f"""#!/usr/bin/env python3
import json
import sys

schema_payload = {json.dumps(schema_payload)!r}
doctor_status = {doctor_status!r}
package_root = {str(package_root)!r}
read_web_help = {read_web_help!r}

args = sys.argv[1:]
if args == ["--help"]:
    print("browser-fetch-router read-web read-user-tabs interactive-browser doctor cleanup schema install-agent")
    raise SystemExit(0)
if args == ["read-web", "--help"]:
    print(read_web_help)
    raise SystemExit(0)
if args == ["schema", "--json"]:
    print(schema_payload)
    raise SystemExit(0)
if args == ["doctor", "--json"]:
    print(json.dumps({{
        "schema_version": "browser-fetch-router.v1",
        "command": "doctor",
        "status": doctor_status,
        "url": None,
        "route": None,
        "provider": None,
        "title": None,
        "content_markdown": None,
        "artifacts": [],
        "quality": None,
        "evidence": {{
            "paths": {{}},
            "installation": {{"package_root": package_root}},
        }},
        "approval": {{"required": False, "scope": None}},
        "next_path": None,
        "error": None if doctor_status == "ok" else {{"code": "fake_doctor_failed"}},
    }}))
    raise SystemExit(0 if doctor_status == "ok" else 3)
print("unexpected args: " + " ".join(args), file=sys.stderr)
raise SystemExit(64)
"""
    exe.write_text(script)
    exe.chmod(0o755)
    return exe


def test_help_works_from_any_cwd(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "browser_fetch_router", "--help"],
        cwd=tmp_path,
        env=subprocess_env(),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert result.returncode == 0
    assert "browser-fetch-router" in result.stdout


def test_schema_json_emits_schema_version():
    result = run_cli("schema", "--json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "browser-fetch-router.v1"
    assert payload["output_schema"]["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_read_web_help_and_schema_document_public_and_paid_paths():
    from browser_fetch_router.schema import schema_payload

    result = run_cli("read-web", "--help")

    assert result.returncode == 0
    assert "public web" in result.stdout
    assert "Parallel" in result.stdout
    assert "--allow-paid" in result.stdout
    assert "--allow-jina-auth" in result.stdout
    read_web_schema = schema_payload()["output_schema"]["commandFlags"]["read-web"]
    assert "public web" in read_web_schema["description"]
    assert "Parallel" in read_web_schema["properties"]["--allow-paid"]["description"]
    assert (
        read_web_schema["properties"]["--allow-jina-auth"]["default"] is False
    )
    assert (
        "free or prepaid"
        in read_web_schema["properties"]["--allow-jina-auth"]["description"]
    )
    assert (
        "Parallel"
        in read_web_schema["properties"]["--allow-paid"]["description"]
    )


def test_read_user_tabs_help_and_schema_include_cdp_setup_guidance():
    from browser_fetch_router.schema import schema_payload

    result = run_cli("read-user-tabs", "list", "--help")

    assert result.returncode == 0
    assert "127.0.0.1:9222" in result.stdout
    assert "--remote-debugging-port=9222" in result.stdout
    assert "--allow-remote-cdp" in result.stdout
    read_tabs_schema = schema_payload()["output_schema"]["commandFlags"]["read-user-tabs"]
    assert "127.0.0.1:9222" in read_tabs_schema["description"]
    assert "--user-data-dir=<temporary-profile>" in read_tabs_schema["description"]
    assert "--allow-remote-cdp" in read_tabs_schema["description"]


def test_read_user_tabs_setup_cli_reports_managed_cdp_path():
    result = run_cli("read-user-tabs", "setup", "--json")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    setup = payload["evidence"]["setup"]
    assert payload["evidence"]["launch_required"] is True
    assert setup["cdp_base"] == "http://127.0.0.1:9222"
    assert "--remote-debugging-port=9222" in setup["required_flags"]
    assert "--user-data-dir=<temporary-profile>" in setup["required_flags"]


def test_read_user_tabs_setup_cli_rejects_unsafe_start_url_before_launch():
    result = run_cli(
        "read-user-tabs",
        "setup",
        "--launch",
        "--start-url",
        "file:///etc/passwd",
        "--json",
    )

    assert result.returncode == 4
    payload = json.loads(result.stdout)
    assert payload["status"] == "unsafe_url_blocked"
    assert payload["error"]["code"] == "blocked_scheme"
    assert payload["evidence"]["setup"]["cdp_base"] == "http://127.0.0.1:9222"


def test_interactive_browser_help_and_schema_mark_provider_capabilities():
    from browser_fetch_router.schema import schema_payload

    result = run_cli("interactive-browser", "--help")

    assert result.returncode == 0
    assert "cloud=live" in result.stdout
    assert "browserbase=live" in result.stdout
    assert "local" not in result.stdout.lower()
    assert "stepCount" in result.stdout
    interactive_schema = schema_payload()["output_schema"]["commandFlags"]["interactive-browser"]
    assert "cloud=live" in interactive_schema["description"]
    assert "browserbase=live" in interactive_schema["description"]
    capabilities = {item["id"]: item for item in interactive_schema["providerCapabilities"]}
    assert capabilities["cloud"]["status"] == "live"
    assert capabilities["browserbase"]["status"] == "live"
    assert "local" not in capabilities


def test_paid_help_and_schema_name_the_callers_session_id():
    """Paid Parallel and hosted providers refuse to run without the caller's
    BFR_SESSION_ID, so help and schema list it with the key and the flag
    wherever they say what those routes need."""
    from browser_fetch_router.schema import schema_payload

    def flat(text):
        return " ".join(text.split())

    read_web_help = run_cli("read-web", "--help")
    interactive_help = run_cli("interactive-browser", "--help")
    flags = schema_payload()["output_schema"]["commandFlags"]

    assert read_web_help.returncode == 0
    assert interactive_help.returncode == 0
    parallel = "--allow-paid, PARALLEL_API_KEY and the caller's BFR_SESSION_ID"
    assert parallel in flat(read_web_help.stdout)
    assert parallel in flags["read-web"]["description"]
    hosted = (
        "cloud=live with BROWSER_USE_API_KEY, --allow-hosted-browser and the "
        "caller's BFR_SESSION_ID",
        "browserbase=live with BROWSERBASE_API_KEY, --allow-hosted-browser and "
        "the caller's BFR_SESSION_ID",
    )
    for phrase in hosted:
        assert phrase in flat(interactive_help.stdout)
        assert phrase in flags["interactive-browser"]["description"]
        assert phrase in flags["interactive-browser"]["properties"]["--provider"]["description"]
    # The --provider help names the key, the flag and the session id for both
    # providers too. Read its help string from the parser: argparse wraps the
    # printed help at hyphens, splitting "--allow-hosted-browser".
    import argparse

    from browser_fetch_router.cli import build_parser

    subparsers = next(
        action for action in build_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    provider = next(
        action for action in subparsers.choices["interactive-browser"]._actions
        if "--provider" in action.option_strings
    )
    for phrase in hosted:
        assert phrase in flat(provider.help), phrase
    assert flat(interactive_help.stdout).count("BFR_SESSION_ID") == 4


def test_invalid_flag_is_structured_usage_error():
    result = run_cli("read-web", "--invalid-flag", "--json")
    assert result.returncode == 64
    payload = json.loads(result.stdout)
    assert payload["status"] == "usage_error"
    assert payload["error"]["code"] == "usage_error"


def test_argparse_usage_error_redacts_secret_shaped_argument():
    result = run_cli(
        "read-web",
        "https://example.com/",
        "--invalid-flag",
        _SYNTHETIC_JINA_KEY,
    )

    assert result.returncode == 64
    payload = json.loads(result.stdout)
    assert payload["status"] == "usage_error"
    assert _SYNTHETIC_JINA_KEY not in result.stdout
    assert "[redacted]" in payload["error"]["message"]


def test_internal_usage_error_redacts_secret_shaped_message(capsys):
    from browser_fetch_router import cli

    exit_code = cli._usage_error(
        "read-web",
        f"invalid value {_SYNTHETIC_JINA_KEY}",
    )
    captured = capsys.readouterr()

    assert exit_code == 64
    payload = json.loads(captured.out)
    assert _SYNTHETIC_JINA_KEY not in captured.out
    assert "[redacted]" in payload["error"]["message"]


def test_alias_invocation_prepends_subcommand():
    assert normalize_argv(
        None,
        invoked_as="/usr/local/bin/read-web",
        process_args=["https://example.com", "--json"],
    ) == ["read-web", "https://example.com", "--json"]


def test_primary_invocation_leaves_subcommand_args_unchanged():
    assert normalize_argv(
        None,
        invoked_as="/usr/local/bin/browser-fetch-router",
        process_args=["read-web", "https://example.com", "--json"],
    ) == ["read-web", "https://example.com", "--json"]


def test_doctor_uses_temp_home_and_reports_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-m", "browser_fetch_router", "doctor", "--json"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env={**__import__("os").environ, "HOME": str(tmp_path)},
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    paths = payload["evidence"]["paths"]
    assert str(tmp_path) in paths["config"]
    assert str(tmp_path) in paths["state"]
    assert str(tmp_path) in paths["cache"]


def test_doctor_global_install_verification_reports_explicit_current_shim(tmp_path):
    from browser_fetch_router.schema import schema_payload

    fake_exe = write_fake_global_bfr(tmp_path, schema_payload())
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")
    env["PATH"] = str(fake_exe.parent) + os.pathsep + env.get("PATH", "")

    result = run_cli(
        "doctor",
        "--global-install",
        "--global-shim",
        str(fake_exe),
        "--json",
        env=env,
    )

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    global_install = payload["evidence"]["global_install"]
    assert global_install["shim_path"] == str(fake_exe)
    assert global_install["candidate"]["package_root"] == str(_REPO_ROOT)
    assert global_install["target"]["executable"] == str(fake_exe)
    assert global_install["target"]["resolved_executable"] == str(
        fake_exe.resolve()
    )
    assert global_install["target"]["package_root"] == str(
        tmp_path / "site-packages"
    )
    assert global_install["schema_version"] == "browser-fetch-router.v1"
    assert global_install["schema_defaults"][
        "interactive-browser.--max-cost-usd"
    ] == pytest.approx(0.25)
    assert global_install["schema_defaults"]["interactive-browser.--max-steps"] == 10
    assert (
        global_install["schema_defaults"]["read-web.--allow-jina-auth"]
        is False
    )
    assert (
        "interactive-browser.provider.local.status"
        not in global_install["schema_defaults"]
    )
    assert global_install["doctor_status"] == "ok"
    assert global_install["read_web_help_has_allow_jina_auth"] is True


def test_doctor_global_install_verification_detects_old_auth_contract_when_candidate_is_first_on_path(
    tmp_path,
):
    from browser_fetch_router.schema import schema_payload

    stale_schema = schema_payload()
    del stale_schema["output_schema"]["commandFlags"]["read-web"]["properties"][
        "--allow-jina-auth"
    ]
    fake_exe = write_fake_global_bfr(tmp_path / "external", stale_schema)
    candidate_exe = write_fake_global_bfr(
        tmp_path / "candidate",
        schema_payload(),
    )
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")
    env["PATH"] = str(candidate_exe.parent) + os.pathsep + env.get("PATH", "")

    result = run_cli(
        "doctor",
        "--global-install",
        "--global-shim",
        str(fake_exe),
        "--json",
        env=env,
    )

    assert result.returncode == 3
    payload = json.loads(result.stdout)
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "stale_global_install"
    assert str(_REPO_ROOT.resolve()) in payload["error"]["reinstall_instruction"]
    global_install = payload["evidence"]["global_install"]
    assert global_install["target"]["executable"] == str(fake_exe)
    assert {
        "path": "read-web.--allow-jina-auth",
        "expected": False,
        "actual": None,
    } in global_install["schema_mismatches"]
    assert {
        "path": "read-web.--help.--allow-jina-auth",
        "expected": True,
        "actual": False,
    } in global_install["command_mismatches"]


def test_doctor_stale_install_remediation_uses_reviewed_absolute_checkout(
    tmp_path,
    monkeypatch,
):
    from browser_fetch_router.doctor import run_doctor
    from browser_fetch_router.schema import schema_payload

    stale_schema = schema_payload()
    del stale_schema["output_schema"]["commandFlags"]["read-web"]["properties"][
        "--allow-jina-auth"
    ]
    fake_exe = write_fake_global_bfr(tmp_path / "external", stale_schema)
    unrelated_cwd = tmp_path / "unrelated-project"
    unrelated_cwd.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(unrelated_cwd)

    result = run_doctor(
        global_install=True,
        global_shim=str(fake_exe),
    )

    assert result["status"] == "tool_setup_failed"
    instruction = result["error"]["reinstall_instruction"]
    assert str(_REPO_ROOT.resolve()) in instruction
    assert "`pipx install --force .`" not in instruction


def test_doctor_global_install_still_detects_stale_schema_defaults(tmp_path):
    from browser_fetch_router.schema import schema_payload

    stale_schema = schema_payload()
    stale_schema["output_schema"]["commandFlags"]["interactive-browser"][
        "properties"
    ]["--max-cost-usd"]["default"] = 0.05
    fake_exe = write_fake_global_bfr(tmp_path, stale_schema)
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")

    result = run_cli(
        "doctor",
        "--global-install",
        "--global-shim",
        str(fake_exe),
        "--json",
        env=env,
    )

    assert result.returncode == 3
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "stale_global_install"
    assert {
        "path": "interactive-browser.--max-cost-usd",
        "expected": 0.25,
        "actual": 0.05,
    } in payload["evidence"]["global_install"]["schema_mismatches"]


def test_doctor_global_shim_must_be_absolute(tmp_path):
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")

    result = run_cli(
        "doctor",
        "--global-install",
        "--global-shim",
        "relative/browser-fetch-router",
        "--json",
        env=env,
    )

    assert result.returncode == 64
    payload = json.loads(result.stdout)
    assert payload["status"] == "usage_error"
    assert payload["command"] == "doctor"


def test_doctor_rejects_explicit_self_verification(tmp_path):
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")
    candidate_module = _REPO_ROOT / "browser_fetch_router" / "__main__.py"

    result = run_cli(
        "doctor",
        "--global-install",
        "--global-shim",
        str(candidate_module),
        "--json",
        env=env,
    )

    assert result.returncode == 3
    payload = json.loads(result.stdout)
    assert payload["status"] == "tool_setup_failed"
    assert payload["error"]["code"] == "global_install_self_verification"


def test_doctor_global_install_verification_reports_missing_shim_as_command_mismatch(tmp_path):
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    env = subprocess_env()
    env["HOME"] = str(tmp_path / "home")
    env["PATH"] = str(empty_bin)

    result = run_cli("doctor", "--global-install", "--json", env=env)

    assert result.returncode == 3
    payload = json.loads(result.stdout)
    global_install = payload["evidence"]["global_install"]
    assert global_install["schema_mismatches"] == []
    assert global_install["command_mismatches"] == [{
        "path": "command",
        "expected": "browser-fetch-router",
        "actual": None,
    }]


# --- Dispatcher safety net: every command must produce an envelope, never a
# Python traceback. The CLI's `_emit` wraps every handler so a bug in any
# handler (raised exception of any type) is converted to a structured payload
# with a documented exit code. -----------------------------------------------


def test_dispatcher_returns_unsafe_envelope_when_handler_raises_safety_error():
    """End-to-end through subprocess: read-web of a loopback URL exercises
    the full dispatch path. Confirms that a SafetyError raised deep inside
    the orchestration surfaces as `unsafe_url_blocked` (exit 4)."""
    result = run_cli("read-web", "http://127.0.0.1/", "--json")
    assert result.returncode == 4
    payload = json.loads(result.stdout)
    assert payload["status"] == "unsafe_url_blocked"
    assert payload["command"] == "read-web"
    assert payload["url"] == "http://127.0.0.1/"
    assert payload["error"]["code"]


def test_dispatcher_returns_internal_error_envelope_for_uncaught_exception(tmp_path, monkeypatch):
    """If a handler raises an exception OTHER than SafetyError, the
    dispatcher converts it to `internal_error` (exit 70) instead of letting
    a Python traceback escape to stderr. Verified by directly invoking
    `cli._emit` with a handler that raises an arbitrary exception."""
    from browser_fetch_router import cli

    def boom():
        raise RuntimeError("simulated bug")

    # Capture stdout to inspect the envelope.
    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exit_code = cli._emit("read-web", url="https://example.com/", handler=boom)

    payload = json.loads(buf.getvalue())
    assert exit_code == 70
    assert payload["status"] == "internal_error"
    assert payload["command"] == "read-web"
    assert payload["url"] == "https://example.com/"
    assert payload["error"]["code"] == "uncaught_exception"
    assert payload["error"]["type"] == "RuntimeError"
    assert payload["error"]["message"] == "Internal handler failure"


def test_dispatcher_converts_keyboardinterrupt_to_interrupted_envelope(tmp_path, monkeypatch, capsys):
    """Round-3 fix (cluster 1, finding I): SIGINT during a long-running
    operation must produce an `interrupted` envelope + audit entry + exit
    130, NOT propagate as a bare KeyboardInterrupt traceback. Forensics
    requires the cancelled-but-already-acted case to be recorded — an
    attacker SIGINT-ing immediately after a side effect committed cannot
    suppress the audit trail.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import cli

    def interrupt():
        raise KeyboardInterrupt()

    exit_code = cli._emit("read-web", handler=interrupt, audit=False)
    out = capsys.readouterr().out
    import json

    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["status"] == "interrupted"
    assert payload["error"]["code"] == "user_interrupt"
    assert exit_code == 130, "POSIX SIGINT exit convention"


def test_dispatcher_handler_returning_envelope_uses_status_exit_code():
    """When the handler returns a normal envelope, the dispatcher looks up
    the exit code from STATUS_EXIT_CODES rather than hardcoding 0/1."""
    from browser_fetch_router import cli
    from browser_fetch_router.schema import envelope

    def handler():
        return envelope(
            command="read-web",
            status="cost_cap_exceeded",  # exit code 5 per STATUS_EXIT_CODES
            url="https://example.com/",
            error={"code": "cost_cap_exceeded"},
        )

    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exit_code = cli._emit("read-web", handler=handler)
    assert exit_code == 5


def test_interactive_browser_default_cost_cap_matches_schema():
    from browser_fetch_router import cli
    from browser_fetch_router.schema import schema_payload

    parser = cli.build_parser()
    args = parser.parse_args(["interactive-browser", "open page https://example.com"])
    interactive_schema = schema_payload()["output_schema"]["commandFlags"]["interactive-browser"]

    assert args.max_cost_usd == pytest.approx(0.25)
    assert interactive_schema["properties"]["--max-cost-usd"]["default"] == pytest.approx(0.25)
