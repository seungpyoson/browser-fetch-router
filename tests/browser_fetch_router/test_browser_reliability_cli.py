import json
import os
import subprocess
import sys
from pathlib import Path

from browser_fetch_router import cli

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli_process(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["PYTHONPATH"] = str(_REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "browser_fetch_router", *args],
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class _Response:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


class _TextClient:
    def get_text(
        self,
        url: str,
        *,
        max_bytes: int,
        extra_headers: dict[str, str] | None = None,
    ) -> _Response:
        return _Response(
            200,
            "\n".join(
                [
                    "Title: Example Domain",
                    "",
                    "# Example Domain",
                    "",
                    "This domain is for use in illustrative examples in documents.",
                    "You may use this domain in literature without prior coordination or asking for permission.",
                    "",
                    "[More information...](https://www.iana.org/domains/example)",
                ]
            ),
        )


class _RedditClient:
    def get_text(self, url: str, *, max_bytes: int) -> _Response:
        if "/comments/" in url:
            payload = [
                {
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "title": "Post title",
                                    "selftext": "Post body",
                                }
                            }
                        ]
                    }
                },
                {"data": {"children": [{"data": {"author": "alice", "body": "Comment"}}]}},
            ]
        else:
            payload = {
                "data": {
                    "children": [
                        {
                            "data": {
                                "title": "Python listing title",
                                "author": "releasebot",
                                "subreddit": "python",
                                "score": 7,
                                "num_comments": 2,
                            }
                        }
                    ]
                }
            }
        return _Response(200, json.dumps(payload))


def test_cli_subprocess_helper_runs_schema_from_temp_home(tmp_path):
    result = _run_cli_process(tmp_path, "schema", "--json")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "browser-fetch-router.v1"


def test_read_web_cli_accepts_short_valid_public_page(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router.providers import jina

    monkeypatch.setattr(jina, "SafeHttpClient", _TextClient)

    rc = cli.main(["read-web", "https://example.com/", "--json", "--no-cache"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["provider"] == "jina-reader"
    assert payload["quality"]["is_short_valid_content"] is True


def test_read_web_cli_handles_reddit_listing_and_post_urls(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router.providers import reddit

    monkeypatch.setattr(reddit, "SafeHttpClient", _RedditClient)

    listing_rc = cli.main([
        "read-web",
        "https://www.reddit.com/r/python/",
        "--json",
        "--no-cache",
    ])
    listing = json.loads(capsys.readouterr().out)

    post_rc = cli.main([
        "read-web",
        "https://www.reddit.com/r/python/comments/abc/post_title/",
        "--json",
        "--no-cache",
    ])
    post = json.loads(capsys.readouterr().out)

    assert listing_rc == 0
    assert listing["status"] == "ok"
    assert listing["provider"] == "reddit-json"
    assert "Python listing title" in listing["content_markdown"]
    assert post_rc == 0
    assert post["status"] == "ok"
    assert post["provider"] == "reddit-json"
    assert "Post body" in post["content_markdown"]


def test_paid_acceptance_case_uses_fallback_eligible_url(monkeypatch):
    from browser_fetch_router import acceptance

    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_assert_status(
        args: list[str],
        expected_status: str,
        **kwargs: object,
    ) -> dict[str, object]:
        calls.append((args, kwargs))
        return {"ok": True, "expected_status": expected_status, "actual_status": expected_status}

    monkeypatch.setattr(acceptance, "assert_status", fake_assert_status)
    monkeypatch.setattr(acceptance, "assert_exit", lambda *_args, **_kwargs: {"ok": True})

    result = acceptance.run_acceptance(include_network=True, include_paid=True)

    assert result["failed"] == 0
    paid_calls = [
        call for call in calls if "--allow-paid" in call[0]
    ]
    assert paid_calls == [
        (
            [
                "read-web",
                "https://raw.githubusercontent.com/octocat/Hello-World/master/README",
                "--allow-paid",
                "--json",
                "--no-cache",
            ],
            {
                "env": {"BFR_SESSION_ID": result["session_id"]},
                "timeout": acceptance.PAID_ACCEPTANCE_TIMEOUT_SECONDS,
            },
        )
    ]


def test_acceptance_status_check_allows_custom_timeout(monkeypatch):
    from browser_fetch_router import acceptance

    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["timeout"] = kwargs["timeout"]

        class _Proc:
            returncode = 0
            stdout = '{"status": "ok"}'
            stderr = ""

        return _Proc()

    monkeypatch.setattr(acceptance.subprocess, "run", fake_run)

    result = acceptance.assert_status(
        ["read-web", acceptance.PAID_FALLBACK_SMOKE_URL, "--allow-paid", "--json"],
        "ok",
        env={"BFR_SESSION_ID": "bfr-acceptance-timeout"},
        timeout=90,
    )

    assert result["ok"] is True
    assert captured["timeout"] == 90


# Loaded by every acceptance child through PYTHONPATH. When
# BFR_TEST_CHILD_LOG is set it logs the BFR_SESSION_ID the child started
# with and replaces the providers, so no child reaches the network: Jina
# reports insufficient content and Parallel succeeds without a request.
_CHILD_SITECUSTOMIZE = '''
import json
import os

_log = os.environ.get("BFR_TEST_CHILD_LOG")
if _log:
    with open(_log, "a", encoding="utf-8") as _handle:
        _handle.write(json.dumps(os.environ.get("BFR_SESSION_ID")) + "\\n")

    from browser_fetch_router import read_web as _read_web

    def _jina_insufficient(*_args, **_kwargs):
        return {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        }

    def _parallel_ok(*_args, **_kwargs):
        return {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "title": "Hello-World",
            "content_markdown": "Hello World! " * 40,
            "evidence": {},
            "error": None,
        }

    _read_web.fetch_jina = _jina_insufficient
    _read_web.fetch_parallel = _parallel_ok
'''


def _run_paid_acceptance_in_children(monkeypatch, tmp_path):
    """Run the real acceptance suite, paid case included, with each case in
    its own `python -m browser_fetch_router` child as the CLI runs it.
    Returns the summary, the session id each child started with, and the
    cost rows the children wrote."""
    import sqlite3
    from contextlib import closing

    from browser_fetch_router import acceptance
    from browser_fetch_router.paths import state_dir

    shim = tmp_path / "child-shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_CHILD_SITECUSTOMIZE, encoding="utf-8")
    child_log = tmp_path / "child-sessions.jsonl"
    monkeypatch.setenv("BFR_TEST_CHILD_LOG", str(child_log))
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(
            [str(shim), str(_REPO_ROOT), *filter(None, [os.environ.get("PYTHONPATH")])]
        ),
    )
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    # Two real local cases and the real paid case, so the run stays short
    # and needs no browser.
    monkeypatch.setattr(
        acceptance,
        "CASES_LOCAL",
        [
            case
            for case in acceptance.CASES_LOCAL
            if case[0] in {"schema-emits-version", "blocks-loopback"}
        ],
    )

    result = acceptance.run_acceptance(include_network=False, include_paid=True)

    child_sessions = [
        json.loads(line)
        for line in child_log.read_text(encoding="utf-8").splitlines()
    ]
    db_path = state_dir() / "cost.db"
    rows = []
    if db_path.exists():
        with closing(sqlite3.connect(db_path)) as conn:
            rows = conn.execute(
                "SELECT session_id, provider FROM costs"
            ).fetchall()
    return result, child_sessions, rows


def test_paid_acceptance_without_session_id_mints_one_for_the_run(
    monkeypatch, tmp_path
):
    """BFR_SESSION_ID unset: the paid child used to generate its own id and
    refuse it (usage_error, exit 64). The run mints one id, not recorded as
    generated, and every child runs under it."""
    from browser_fetch_router.session import is_caller_session_id

    result, child_sessions, rows = _run_paid_acceptance_in_children(
        monkeypatch, tmp_path
    )

    paid = {case["name"]: case for case in result["cases"]}["parallel-paid-extract"]
    assert paid["actual_status"] == "ok", paid
    assert paid["exit_code"] == 0
    assert result["failed"] == 0, result["cases"]
    session_id = result["session_id"]
    assert session_id.startswith("bfr-")
    assert is_caller_session_id(session_id)
    assert child_sessions == [session_id, session_id, session_id]
    assert rows == [(session_id, "parallel")]
    assert "BFR_SESSION_ID" not in os.environ


def test_paid_acceptance_passes_the_callers_session_id_to_every_child(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-acceptance-caller")

    result, child_sessions, rows = _run_paid_acceptance_in_children(
        monkeypatch, tmp_path
    )

    assert result["failed"] == 0, result["cases"]
    assert result["session_id"] == "bfr-acceptance-caller"
    assert child_sessions == ["bfr-acceptance-caller"] * 3
    assert rows == [("bfr-acceptance-caller", "parallel")]


def test_acceptance_mints_a_new_id_over_one_generated_in_this_process():
    """An id `current_session_id` generated in this process is not the
    caller's; the run mints its own instead of passing that one on."""
    from browser_fetch_router import acceptance
    from browser_fetch_router.session import current_session_id, is_caller_session_id

    generated = current_session_id()

    session_id = acceptance._acceptance_session_id()

    assert session_id != generated
    assert is_caller_session_id(session_id)
