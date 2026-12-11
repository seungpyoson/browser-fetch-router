import json
import sqlite3
import threading
import time
from urllib.parse import quote, unquote

import pytest

from browser_fetch_router.read_web import classify_route

SYNTHETIC_JINA_KEY = "jina_" + "A" * 24


def test_x_routes_to_fxtwitter():
    assert classify_route("https://x.com/jack/status/20") == "fxtwitter"
    assert classify_route("https://twitter.com/jack/status/20") == "fxtwitter"


def test_reddit_routes_to_reddit_json():
    assert classify_route("https://www.reddit.com/r/redditdev/comments/abc/title/") == "reddit-json"
    assert classify_route("https://old.reddit.com/r/python/comments/abc/title/") == "reddit-json"
    assert classify_route("https://notreddit.com/r/python/comments/abc/title/") == "jina-reader"


def test_generic_routes_to_jina():
    assert classify_route("https://example.com/") == "jina-reader"


@pytest.mark.parametrize("allow_jina_auth", [False, True])
@pytest.mark.parametrize("allow_paid", [False, True])
def test_read_web_keeps_jina_and_parallel_flags_independent(
    monkeypatch,
    tmp_path,
    allow_jina_auth,
    allow_paid,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    credential_reads = []
    bucket_args = []
    seen = {}

    def credential_state(env_var):
        credential_reads.append(("state", env_var))
        return "configured"

    def credential(env_var):
        credential_reads.append(("value", env_var))
        return SYNTHETIC_JINA_KEY

    class Bucket:
        def __init__(self, path, provider, *, capacity, refill_seconds):
            bucket_args.append((path, provider, capacity, refill_seconds))

        def consume(self):
            return True

    def fake_jina(
        url,
        ctx,
        *,
        credential=None,
        http_client=None,
        _authenticated_get_text=None,
    ):
        seen.update(ctx=ctx, credential=credential, http_client=http_client)
        return {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": "content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "provider_credential_state", credential_state)
    monkeypatch.setattr(module, "provider_credential", credential)
    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(module, "fetch_jina", fake_jina)

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=allow_jina_auth,
        allow_paid=allow_paid,
        no_cache=True,
    )

    assert result["status"] == "ok"
    assert seen["ctx"]["allow_jina_auth"] is allow_jina_auth
    assert seen["ctx"]["allow_paid"] is allow_paid
    assert seen["credential"] == (
        SYNTHETIC_JINA_KEY if allow_jina_auth else None
    )
    if allow_jina_auth:
        assert credential_reads == [
            ("state", "JINA_API_KEY"),
            ("value", "JINA_API_KEY"),
        ]
        assert len(bucket_args) == 1
    else:
        assert credential_reads == []
        assert bucket_args == []


@pytest.mark.parametrize(
    ("url", "provider_attr", "provider_name"),
    [
        ("https://x.com/jack/status/20", "fetch_fxtwitter", "fxtwitter"),
        ("https://www.reddit.com/r/python/", "fetch_reddit", "reddit-json"),
    ],
)
def test_non_jina_routes_ignore_jina_auth_flag(
    monkeypatch,
    tmp_path,
    url,
    provider_attr,
    provider_name,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    def forbidden(*_args, **_kwargs):
        raise AssertionError("non-Jina route touched Jina credential or limiter")

    def provider(_url, ctx, *, http_client=None):
        return {
            "status": "ok",
            "provider": provider_name,
            "route": provider_name,
            "content_markdown": "content",
            "evidence": {"allow_jina_auth_seen": ctx["allow_jina_auth"]},
            "error": None,
        }

    monkeypatch.setattr(module, "provider_credential_state", forbidden)
    monkeypatch.setattr(module, "provider_credential", forbidden)
    monkeypatch.setattr(module, "TokenBucket", forbidden)
    monkeypatch.setattr(module, provider_attr, provider)

    result = module.read_web(
        url,
        allow_jina_auth=True,
        no_cache=True,
    )

    assert result["status"] == "ok"
    assert result["provider"] == provider_name


def test_router_uses_distinct_provider_scoped_clients(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    class JinaClient:
        def get_text(self, url, *, max_bytes, extra_headers=None):
            raise AssertionError("provider fake owns dispatch in this test")

    class ParallelClient:
        def request(self, method, url, **kwargs):
            raise AssertionError("provider fake owns dispatch in this test")

    jina_client = JinaClient()
    parallel_client = ParallelClient()
    seen = {}

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    from browser_fetch_router.cost import TokenBucket

    class OpenJinaBucket:
        def consume(self):
            return True

    def Bucket(path, provider, **kwargs):
        # Only the Jina limiter is stubbed; the Parallel fallback needs the
        # real bucket because read_web takes its token inside the ledger
        # transaction.
        if provider == "parallel":
            return TokenBucket(path, provider, **kwargs)
        return OpenJinaBucket()

    def fake_jina(
        url,
        ctx,
        *,
        credential=None,
        http_client=None,
        _authenticated_get_text=None,
    ):
        seen["jina"] = (ctx, credential, http_client)
        return {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        }

    def fake_parallel(url, ctx, *, http_client=None, api_key=None):
        seen["parallel"] = (ctx, http_client)
        seen["parallel_key"] = api_key
        return {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(module, "fetch_jina", fake_jina)
    monkeypatch.setattr(module, "fetch_parallel", fake_parallel)

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
        http_client_factory=lambda provider: {
            "jina-reader": jina_client,
            "parallel": parallel_client,
        }[provider],
    )

    assert result["status"] == "ok"
    jina_ctx, credential, actual_jina_client = seen["jina"]
    parallel_ctx, actual_parallel_client = seen["parallel"]
    assert actual_jina_client is jina_client
    assert actual_parallel_client is parallel_client
    assert actual_parallel_client is not actual_jina_client
    assert credential == SYNTHETIC_JINA_KEY
    # The key validated before the reservation is the one handed over.
    assert seen["parallel_key"] == "test-parallel-key"
    for ctx in (jina_ctx, parallel_ctx):
        assert "http_client" not in ctx
        assert "credential" not in ctx
        assert "Authorization" not in ctx


def test_router_rejects_reused_jina_client_before_parallel(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    shared_client = object()
    parallel_called = False

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        },
    )

    def fake_parallel(*_args, **_kwargs):
        nonlocal parallel_called
        parallel_called = True
        raise AssertionError("Parallel must not receive the Jina client")

    monkeypatch.setattr(module, "fetch_parallel", fake_parallel)

    result = module.read_web(
        "https://example.com/article",
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
        http_client_factory=lambda _provider: shared_client,
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "provider_client_isolation_failed"
    assert parallel_called is False


def test_shape_envelope_redacts_jina_secret_before_cache_or_output():
    from browser_fetch_router import read_web as module

    encoded_key = quote(SYNTHETIC_JINA_KEY, safe="")
    request_url = f"https://example.com/?next={encoded_key}"
    authorization = f"Authorization: Bearer {SYNTHETIC_JINA_KEY}"

    payload = module._shape_envelope(
        {
            "status": "ok",
            "provider": "jina-reader",
            "content_markdown": authorization,
            "evidence": {
                "provider_url": f"https://r.jina.ai/{request_url}",
                "warning": authorization,
            },
            "error": None,
        },
        request_url,
        "jina-reader",
    )
    serialized = json.dumps(payload)

    assert SYNTHETIC_JINA_KEY not in unquote(serialized)
    assert authorization not in unquote(serialized)


def test_jina_legacy_cache_misses_and_modes_do_not_cross(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cache import CacheStore, cache_key
    from browser_fetch_router.paths import cache_dir
    from browser_fetch_router.url_safety import normalize_and_validate_url

    url = normalize_and_validate_url("https://example.com/article")
    store = CacheStore(cache_dir() / "web")
    store.write(
        cache_key("jina-reader", url),
        {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": "legacy",
            "evidence": {},
            "error": None,
        },
        ttl_seconds=600,
    )
    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )

    class Bucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            return True

    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda _url, ctx, *, credential=None, http_client=None,
        _authenticated_get_text=None: {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": (
                "authenticated" if ctx["allow_jina_auth"] else "anonymous"
            ),
            "evidence": {},
            "error": None,
        },
    )

    anonymous = module.read_web(url)
    authenticated = module.read_web(url, allow_jina_auth=True)

    assert anonymous["content_markdown"] == "anonymous"
    assert authenticated["content_markdown"] == "authenticated"
    assert anonymous["evidence"]["cached"] is False
    assert authenticated["evidence"]["cached"] is False


def test_authenticated_cache_hit_precedes_key_and_limiter_checks(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )

    class Bucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            return True

    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": "warm",
            "evidence": {},
            "error": None,
        },
    )

    first = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
    )
    assert first["evidence"]["cached"] is False

    def forbidden(*_args, **_kwargs):
        raise AssertionError("warm cache hit touched credential or limiter")

    monkeypatch.setattr(module, "provider_credential_state", forbidden)
    monkeypatch.setattr(module, "provider_credential", forbidden)
    monkeypatch.setattr(module, "TokenBucket", forbidden)
    monkeypatch.setattr(module, "fetch_jina", forbidden)

    second = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
    )
    assert second["status"] == "ok"
    assert second["evidence"]["cached"] is True
    assert second["content_markdown"] == "warm"


@pytest.mark.parametrize(
    ("credential_state", "expected_code"),
    [
        ("missing", "jina_key_missing"),
        ("malformed", "jina_key_malformed"),
    ],
)
def test_missing_or_malformed_jina_key_uses_no_bucket_or_network(
    monkeypatch,
    tmp_path,
    credential_state,
    expected_code,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: credential_state,
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid credential consumed a token or used network")

    monkeypatch.setattr(module, "provider_credential", forbidden)
    monkeypatch.setattr(module, "TokenBucket", forbidden)
    monkeypatch.setattr(module, "fetch_jina", forbidden)

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        no_cache=True,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == expected_code


def test_incompatible_authenticated_client_consumes_no_limiter_token(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    consumed = []

    class RecordingBucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            consumed.append(True)
            return True

    class AnonymousOnlyClient:
        def get_text(self, url, *, max_bytes):
            raise AssertionError("incompatible client must not be invoked")

    monkeypatch.setattr(module, "TokenBucket", RecordingBucket)

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        no_cache=True,
        http_client=AnonymousOnlyClient(),
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "jina_http_client_incompatible"
    assert consumed == []


def test_authenticated_client_factory_failure_consumes_no_limiter_token(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    consumed = []

    class RecordingBucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            consumed.append(True)
            return True

    def broken_factory(_provider):
        raise RuntimeError("synthetic factory failure")

    monkeypatch.setattr(module, "TokenBucket", RecordingBucket)

    with pytest.raises(RuntimeError, match="synthetic factory failure"):
        module.read_web(
            "https://example.com/article",
            allow_jina_auth=True,
            no_cache=True,
            http_client_factory=broken_factory,
        )

    assert consumed == []


def test_authenticated_client_contract_is_not_reinspected_after_limiter(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    consumed = []

    class RecordingBucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            consumed.append(True)
            return True

    class ChangingClient:
        def __init__(self):
            self.accesses = 0

        @property
        def get_text(self):
            self.accesses += 1
            if self.accesses == 1:
                return lambda _url, *, max_bytes, extra_headers: type(
                    "Response",
                    (),
                    {
                        "status_code": 200,
                        "text": "# Synthetic article\n" + "content " * 100,
                        "headers": {},
                    },
                )()
            return lambda _url, *, max_bytes: pytest.fail(
                "authenticated client contract was inspected twice"
            )

    monkeypatch.setattr(module, "TokenBucket", RecordingBucket)

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        no_cache=True,
        http_client=ChangingClient(),
    )

    assert result["status"] == "ok"
    assert consumed == [True]


def test_local_jina_limiter_contract_and_retry_hint(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module
    from browser_fetch_router.paths import state_dir

    args = []
    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )

    class ExhaustedBucket:
        def __init__(self, path, provider, *, capacity, refill_seconds):
            args.append((path, provider, capacity, refill_seconds))

        def consume(self):
            return False

        def retry_after_seconds(self):
            return 2.5

    monkeypatch.setattr(module, "TokenBucket", ExhaustedBucket)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: pytest.fail("rate-limited request reached Jina"),
    )
    monkeypatch.setattr(
        module,
        "fetch_parallel",
        lambda *_args, **_kwargs: pytest.fail(
            "local Jina limiting reached paid fallback"
        ),
    )

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
    )

    assert args == [
        (state_dir() / "cost.db", "jina-reader-auth", 20, 60),
    ]
    assert result["status"] == "rate_limited"
    assert result["error"]["code"] == "jina_local_rate_limited"
    assert result["error"]["retry_after_seconds"] == 2.5


def test_limiter_storage_failure_is_static_and_skips_jina(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import CostStoreUnavailable

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )

    class BrokenBucket:
        def __init__(self, *_args, **_kwargs):
            raise CostStoreUnavailable("ledger_unavailable")

    monkeypatch.setattr(module, "TokenBucket", BrokenBucket)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: pytest.fail("broken limiter reached Jina"),
    )

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        no_cache=True,
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"] == {
        "code": "jina_limiter_unavailable",
        "message": "Authenticated Jina rate limiter is unavailable",
    }


def test_invalid_limiter_row_fails_closed_before_jina_dispatch(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import TokenBucket
    from browser_fetch_router.paths import state_dir

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: pytest.fail("invalid limiter state reached Jina"),
    )
    db_path = state_dir() / "cost.db"
    TokenBucket(
        db_path,
        "jina-reader-auth",
        capacity=20,
        refill_seconds=60,
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO token_buckets(provider, tokens, updated_at) VALUES (?, ?, ?)",
            ("jina-reader-auth", "not-a-number", 100.0),
        )

    result = module.read_web(
        "https://example.com/article",
        allow_jina_auth=True,
        no_cache=True,
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"] == {
        "code": "jina_limiter_unavailable",
        "message": "Authenticated Jina rate limiter is unavailable",
    }


def test_jina_auth_recovery_and_login_wall_have_distinct_next_paths():
    from browser_fetch_router import read_web as module

    common = {
        "schema_version": "browser-fetch-router.v1",
        "command": "read-web",
        "status": "auth_required",
        "url": "https://example.com/",
        "route": "jina-reader",
        "provider": "jina-reader",
        "title": None,
        "content_markdown": None,
        "evidence": {},
    }
    auth_required = module._finalize(
        {
            **common,
            "error": {
                "code": "jina_auth_required",
                "retry_flag": "--allow-jina-auth",
            },
        },
        common["url"],
        common["route"],
        50_000,
        cached_hit=False,
        session_id=None,
        invoking_agent=None,
    )
    login_wall = module._finalize(
        {**common, "error": {"code": "jina_login_wall"}},
        common["url"],
        common["route"],
        50_000,
        cached_hit=False,
        session_id=None,
        invoking_agent=None,
    )

    assert auth_required["next_path"] == "read-web"
    assert auth_required["error"]["retry_flag"] == "--allow-jina-auth"
    assert login_wall["next_path"] == "interactive-browser"


def test_concurrent_authenticated_miss_consumes_one_token_and_dispatches_once(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    entered = threading.Event()
    release = threading.Event()
    dispatches = []
    token_consumes = []
    results = []
    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )

    class Bucket:
        def __init__(self, *_args, **_kwargs):
            pass

        def consume(self):
            token_consumes.append(True)
            return True

    def fake_jina(*_args, **_kwargs):
        dispatches.append(True)
        entered.set()
        assert release.wait(timeout=2.0)
        return {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": "content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(module, "fetch_jina", fake_jina)

    def invoke():
        results.append(
            module.read_web(
                "https://example.com/concurrent",
                allow_jina_auth=True,
            )
        )

    first = threading.Thread(target=invoke)
    second = threading.Thread(target=invoke)
    first.start()
    assert entered.wait(timeout=2.0)
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(timeout=3.0)
    second.join(timeout=3.0)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(dispatches) == 1
    assert len(token_consumes) == 1
    assert sorted(result["evidence"]["cached"] for result in results) == [
        False,
        True,
    ]


def test_shared_parallel_cache_reused_without_allow_paid_across_jina_modes(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    calls = {"jina": 0, "parallel": 0}

    def fake_jina(*_args, **_kwargs):
        calls["jina"] += 1
        return {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        }

    def fake_parallel(*_args, **_kwargs):
        calls["parallel"] += 1
        return {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "fetch_jina", fake_jina)
    monkeypatch.setattr(module, "fetch_parallel", fake_parallel)
    first = module.read_web(
        "https://example.com/shared",
        allow_paid=True,
        session_id="test-session",
    )
    assert first["provider"] == "parallel"
    assert first["evidence"]["cached"] is False

    def forbidden(*_args, **_kwargs):
        raise AssertionError("shared fallback hit performed new auth or network work")

    monkeypatch.setattr(module, "provider_credential_state", forbidden)
    monkeypatch.setattr(module, "provider_credential", forbidden)
    monkeypatch.setattr(module, "TokenBucket", forbidden)
    monkeypatch.setattr(module, "fetch_jina", forbidden)
    monkeypatch.setattr(module, "fetch_parallel", forbidden)

    second = module.read_web(
        "https://example.com/shared",
        allow_jina_auth=True,
        allow_paid=False,
    )

    assert second["provider"] == "parallel"
    assert second["evidence"]["cached"] is True
    assert second["content_markdown"] == "paid content"
    assert calls == {"jina": 1, "parallel": 1}


def test_no_cache_bypasses_shared_parallel_cache_and_locks(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        },
    )
    monkeypatch.setattr(
        module,
        "fetch_parallel",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        },
    )
    primed = module.read_web(
        "https://example.com/no-cache",
        allow_paid=True,
        session_id="test-session",
    )
    # The priming call must reach Parallel and fill the shared cache, or the
    # --no-cache assertions below would pass without a cache to bypass.
    assert primed["status"] == "ok"
    assert primed["provider"] == "parallel"
    assert primed["evidence"]["cached"] is False

    def forbidden_lock(*_args, **_kwargs):
        raise AssertionError("--no-cache created an in-flight lock")

    monkeypatch.setattr(module, "InflightLock", forbidden_lock)
    result = module.read_web(
        "https://example.com/no-cache",
        no_cache=True,
        allow_paid=False,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "paid_fallback_not_allowed"
    assert result["evidence"]["cached"] is False


def test_concurrent_cross_mode_fallback_dispatches_parallel_once(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    primary_barrier = threading.Barrier(2)
    parallel_entered = threading.Event()
    release_parallel = threading.Event()
    parallel_calls = []
    results = []

    monkeypatch.setattr(
        module,
        "provider_credential_state",
        lambda _env_var: "configured",
    )
    monkeypatch.setattr(
        module,
        "provider_credential",
        lambda _env_var: SYNTHETIC_JINA_KEY,
    )
    from browser_fetch_router.cost import TokenBucket

    class OpenJinaBucket:
        def consume(self):
            return True

    def Bucket(path, provider, **kwargs):
        # Only the Jina limiter is stubbed; the Parallel fallback needs the
        # real bucket because read_web takes its token inside the ledger
        # transaction.
        if provider == "parallel":
            return TokenBucket(path, provider, **kwargs)
        return OpenJinaBucket()

    def fake_jina(*_args, **_kwargs):
        primary_barrier.wait(timeout=2.0)
        return {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        }

    def fake_parallel(*_args, **_kwargs):
        parallel_calls.append(True)
        parallel_entered.set()
        assert release_parallel.wait(timeout=2.0)
        return {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "TokenBucket", Bucket)
    monkeypatch.setattr(module, "fetch_jina", fake_jina)
    monkeypatch.setattr(module, "fetch_parallel", fake_parallel)

    def invoke(authenticated):
        results.append(
            module.read_web(
                "https://example.com/cross-mode",
                allow_jina_auth=authenticated,
                allow_paid=True,
                session_id="test-session",
            )
        )

    anonymous = threading.Thread(target=invoke, args=(False,))
    authenticated = threading.Thread(target=invoke, args=(True,))
    anonymous.start()
    authenticated.start()
    assert parallel_entered.wait(timeout=2.0)
    time.sleep(0.1)
    release_parallel.set()
    anonymous.join(timeout=3.0)
    authenticated.join(timeout=3.0)

    assert not anonymous.is_alive()
    assert not authenticated.is_alive()
    assert len(parallel_calls) == 1
    assert sorted(result["evidence"]["cached"] for result in results) == [
        False,
        True,
    ]


def test_shared_fallback_cache_write_precedes_shared_lock_release(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cache import cache_key
    from browser_fetch_router.url_safety import normalize_and_validate_url

    normalized = normalize_and_validate_url("https://example.com/ordered")
    shared_key = cache_key(module.JINA_PARALLEL_CACHE_NAMESPACE, normalized)
    events = []
    real_lock = module.InflightLock
    real_write = module.CacheStore.write

    class RecordingLock:
        def __init__(self, root, key):
            self.key = key
            self.inner = real_lock(root, key)

        def acquire(self, *, timeout_seconds=5.0):
            return self.inner.acquire(timeout_seconds=timeout_seconds)

        def release(self):
            if self.key == shared_key:
                events.append("shared_release")
            self.inner.release()

    def recording_write(self, key, payload, *, ttl_seconds):
        real_write(self, key, payload, ttl_seconds=ttl_seconds)
        if key == shared_key:
            events.append("shared_write")

    monkeypatch.setattr(module, "InflightLock", RecordingLock)
    monkeypatch.setattr(module.CacheStore, "write", recording_write)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        },
    )
    monkeypatch.setattr(
        module,
        "fetch_parallel",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        },
    )

    result = module.read_web(normalized, allow_paid=True, session_id="test-session")

    assert result["status"] == "ok"
    assert events == ["shared_write", "shared_release"]


def test_shared_fallback_lock_timeout_proceeds_best_effort(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cache import cache_key
    from browser_fetch_router.url_safety import normalize_and_validate_url

    normalized = normalize_and_validate_url("https://example.com/timeout")
    shared_key = cache_key(module.JINA_PARALLEL_CACHE_NAMESPACE, normalized)
    acquired = []
    parallel_calls = []

    class TimeoutRecordingLock:
        def __init__(self, _root, key):
            self.key = key

        def acquire(self, *, timeout_seconds=5.0):
            acquired.append((self.key, timeout_seconds))
            return self.key != shared_key

        def release(self):
            pass

    monkeypatch.setattr(module, "InflightLock", TimeoutRecordingLock)
    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        },
    )

    def fake_parallel(*_args, **_kwargs):
        parallel_calls.append(True)
        return {
            "status": "ok",
            "provider": "parallel",
            "route": "parallel",
            "content_markdown": "paid content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "fetch_parallel", fake_parallel)

    result = module.read_web(normalized, allow_paid=True, session_id="test-session")

    assert result["status"] == "ok"
    assert shared_key in [key for key, _timeout in acquired]
    assert len(parallel_calls) == 1


def test_mode_lock_timeout_proceeds_and_caches_best_effort(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    calls = []

    class TimedOutLock:
        def __init__(self, _root, _key):
            pass

        def acquire(self, *, timeout_seconds=5.0):
            assert timeout_seconds == 5.0
            return False

        def release(self):
            pass

    def fake_jina(*_args, **_kwargs):
        calls.append("jina")
        return {
            "status": "ok",
            "provider": "jina-reader",
            "route": "jina-reader",
            "content_markdown": "best-effort content",
            "evidence": {},
            "error": None,
        }

    monkeypatch.setattr(module, "InflightLock", TimedOutLock)
    monkeypatch.setattr(module, "fetch_jina", fake_jina)

    first = module.read_web("https://example.com/mode-timeout")
    second = module.read_web("https://example.com/mode-timeout")

    assert first["status"] == "ok"
    assert first["evidence"]["cached"] is False
    assert second["status"] == "ok"
    assert second["evidence"]["cached"] is True
    assert calls == ["jina"]


# --- Task 13: live provider orchestration with mocked fetches ---------------


def test_read_web_uses_fxtwitter_for_x(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_fxtwitter",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "title": "@jack",
            "content_markdown": "hello from x",
            "provider": "fxtwitter",
            "route": "fxtwitter",
            "evidence": {},
            "error": None,
        },
    )
    payload = module.read_web("https://x.com/jack/status/20")
    assert payload["status"] == "ok"
    assert payload["route"] == "fxtwitter"
    assert payload["content_markdown"] == "hello from x"


def test_parallel_requires_allow_paid(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "insufficient_content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_low_quality"},
        },
    )
    payload = module.read_web("https://example.com/", allow_paid=False, no_cache=True)
    assert payload["status"] == "quota_or_key_missing"
    assert payload["error"]["code"] == "paid_fallback_not_allowed"


@pytest.mark.parametrize(
    ("primary_status", "error_code"),
    [
        ("auth_required", "jina_auth_required"),
        ("quota_or_key_missing", "jina_access_or_quota_denied"),
        ("rate_limited", "jina_rate_limited"),
    ],
)
def test_paid_parallel_fallback_rejects_auth_quota_and_rate_failures(
    monkeypatch,
    tmp_path,
    primary_status,
    error_code,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda *_args, **_kwargs: {
            "status": primary_status,
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": error_code},
        },
    )

    def forbidden_parallel(*_args, **_kwargs):
        raise AssertionError("auth, quota, and rate failures cannot trigger spend")

    monkeypatch.setattr(module, "fetch_parallel", forbidden_parallel)

    payload = module.read_web(
        "https://example.com/",
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
    )

    assert payload["status"] == primary_status
    assert payload["error"]["code"] == error_code


def test_content_is_truncated_with_indicator(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "content_markdown": "x" * 100,
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": None,
        },
    )
    payload = module.read_web("https://example.com/", max_chars=10, no_cache=True)
    assert payload["content_markdown"].endswith("[TRUNCATED after 10 chars]")
    assert payload["evidence"]["truncated"] is True
    assert payload["evidence"]["original_chars"] == 100


def test_unsafe_url_handler_propagates_safety_error(monkeypatch, tmp_path):
    """read_web() now propagates SafetyError out — the CLI dispatcher
    (`cli._emit`) is the single place that converts it to an
    `unsafe_url_blocked` envelope. Direct callers must catch SafetyError
    themselves. End-to-end CLI behavior is covered by
    `test_cli_dispatcher_*`."""
    import pytest
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module
    from browser_fetch_router.url_safety import SafetyError

    with pytest.raises(SafetyError):
        module.read_web("http://127.0.0.1/")


def test_blocked_signal_sets_next_path(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "blocked_needs_browser",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": {"code": "jina_blocked_signal"},
        },
    )
    payload = module.read_web("https://example.com/", no_cache=True)
    assert payload["status"] == "blocked_needs_browser"
    assert payload["next_path"] == "interactive-browser"


# --- Task 13: env_allowlist ------------------------------------------------


def test_provider_env_drops_agent_keys(monkeypatch):
    from browser_fetch_router.env_allowlist import provider_env

    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai")
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-google")
    monkeypatch.setenv("PARALLEL_API_KEY", "secret-parallel")
    monkeypatch.setenv("HOME", "/tmp/home")
    env = provider_env({"PARALLEL_API_KEY"})
    assert env.get("PARALLEL_API_KEY") == "secret-parallel"
    assert "ANTHROPIC_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "GEMINI_API_KEY" not in env
    assert "GOOGLE_API_KEY" not in env
    assert env.get("HOME") == "/tmp/home"


def test_provider_env_refuses_to_pass_blocked_keys_even_if_requested(monkeypatch):
    from browser_fetch_router.env_allowlist import provider_env

    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    env = provider_env({"ANTHROPIC_API_KEY"})  # caller misbehaving
    assert "ANTHROPIC_API_KEY" not in env


# --- Internal-review WARNING #1 fix: _finalize must not mutate input -------


def test_finalize_does_not_mutate_caller_evidence(monkeypatch, tmp_path):
    """_finalize must deep-copy its input. Mutating the caller's evidence
    dict in place would corrupt cached envelopes shared across reads."""
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    original_evidence = {"provider_url": "https://example.com/"}
    original_payload = {
        "schema_version": "browser-fetch-router.v1",
        "command": "read-web",
        "status": "ok",
        "url": "https://example.com/",
        "route": "jina-reader",
        "provider": "jina-reader",
        "title": "Example",
        "content_markdown": "x" * 30,
        "evidence": original_evidence,
        "error": None,
    }
    out = module._finalize(
        original_payload,
        "https://example.com/",
        "jina-reader",
        max_chars=10,
        cached_hit=True,
        session_id="s1",
        invoking_agent="claude",
    )
    # Output is decorated.
    assert out["evidence"]["cached"] is True
    assert out["evidence"]["session_id"] == "s1"
    # Input untouched.
    assert original_evidence == {"provider_url": "https://example.com/"}
    assert "cached" not in original_evidence
    assert original_payload["content_markdown"] == "x" * 30  # not truncated


# --- Internal-review WARNING #3 fix: cache stores un-truncated payload -----


def test_cache_stores_untruncated_so_larger_max_chars_re_reads_full(
    monkeypatch, tmp_path
):
    """A second call with a LARGER max_chars must see the full content,
    not the previously-truncated content + stale `[TRUNCATED]` suffix."""
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    long_content = "abc" * 1000  # 3000 chars

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "content_markdown": long_content,
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": None,
        },
    )
    # First call: small max_chars triggers truncation.
    first = module.read_web("https://example.com/article", max_chars=100)
    assert first["evidence"]["truncated"] is True
    assert first["content_markdown"].endswith("[TRUNCATED after 100 chars]")
    assert first["evidence"]["original_chars"] == len(long_content)

    # Second call: HIT cache, larger max_chars, must NOT show truncation suffix.
    second = module.read_web("https://example.com/article", max_chars=10_000)
    assert second["evidence"]["cached"] is True
    assert second["evidence"]["truncated"] is False
    assert second["content_markdown"] == long_content
    assert "[TRUNCATED" not in second["content_markdown"]


def test_cache_does_not_record_session_id_in_evidence(monkeypatch, tmp_path):
    """Cached envelopes must NOT carry the original caller's session_id;
    each read should stamp its own session_id."""
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(
        module,
        "fetch_jina",
        lambda url, ctx, **kwargs: {
            "status": "ok",
            "content_markdown": "hello world content",
            "provider": "jina-reader",
            "route": "jina-reader",
            "evidence": {},
            "error": None,
        },
    )
    first = module.read_web("https://example.com/article", session_id="alice")
    assert first["evidence"]["session_id"] == "alice"
    assert first["evidence"]["cached"] is False

    # Second call with a different session_id reads from cache but stamps the
    # NEW session_id, not the cached one.
    second = module.read_web("https://example.com/article", session_id="bob")
    assert second["evidence"]["cached"] is True
    assert second["evidence"]["session_id"] == "bob"


# --- Parallel fallback rate and cost caps -----------------------------------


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
        "content_markdown": "paid content",
        "evidence": {},
        "error": None,
    }


def _forbidden_parallel(*_args, **_kwargs):
    raise AssertionError("Parallel was called past a closed cap")


def _cost_rows(session_id=None):
    from contextlib import closing

    from browser_fetch_router.paths import state_dir

    db_path = state_dir() / "cost.db"
    if not db_path.exists():
        return []
    query = "SELECT session_id, provider, estimated_cost_usd FROM costs"
    params = ()
    if session_id is not None:
        query += " WHERE session_id = ?"
        params = (session_id,)
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(query, params).fetchall()


FROZEN_NOW = 1_800_000_000.0


class _FrozenClock:
    """Stands in for the `time` module inside cost.py: wall-clock reads
    return one fixed instant, so token counts are exact; everything else
    (monotonic deadlines, sleep) is the real module."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def _freeze_cost_clock(monkeypatch, now=FROZEN_NOW):
    from browser_fetch_router import cost

    monkeypatch.setattr(cost, "time", _FrozenClock(now))


def _parallel_bucket_row():
    from contextlib import closing

    from browser_fetch_router.paths import state_dir

    db_path = state_dir() / "cost.db"
    if not db_path.exists():
        return None
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT tokens, updated_at FROM token_buckets WHERE provider = 'parallel'"
        ).fetchone()


def _seed_parallel_bucket(tokens, updated_at=FROZEN_NOW):
    from contextlib import closing

    from browser_fetch_router.cost import TokenBucket
    from browser_fetch_router.paths import state_dir

    db_path = state_dir() / "cost.db"
    TokenBucket(db_path, "parallel", capacity=10, refill_seconds=60)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO token_buckets(provider, tokens, updated_at) VALUES ('parallel', ?, ?) "
            "ON CONFLICT(provider) DO UPDATE SET tokens=excluded.tokens, updated_at=excluded.updated_at",
            (tokens, updated_at),
        )
    assert _parallel_bucket_row() == (tokens, updated_at)


def test_parallel_fallback_records_each_call_in_cost_ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    _freeze_cost_clock(monkeypatch)
    calls = []

    def counting_parallel(*args, **kwargs):
        calls.append(True)
        return _parallel_ok()

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", counting_parallel)

    for path in ("one", "two"):
        result = module.read_web(
            f"https://example.com/{path}",
            allow_paid=True,
            session_id="sess-ledger",
        )
        assert result["status"] == "ok"
        assert result["provider"] == "parallel"

    # A cache hit makes no new paid call and records nothing.
    cached = module.read_web(
        "https://example.com/one",
        allow_paid=True,
        session_id="sess-ledger",
    )
    assert cached["evidence"]["cached"] is True

    assert len(calls) == 2
    assert _cost_rows("sess-ledger") == [
        ("sess-ledger", "parallel", module.PARALLEL_EXTRACT_COST_USD),
        ("sess-ledger", "parallel", module.PARALLEL_EXTRACT_COST_USD),
    ]
    # Two of the ten tokens spent; the frozen clock adds no refill.
    assert _parallel_bucket_row() == (8.0, FROZEN_NOW)


def test_parallel_fallback_uses_parallel_bucket_and_stops_when_empty(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import TokenBucket
    from browser_fetch_router.paths import state_dir

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(0.0)
    args = []

    class RecordingBucket(TokenBucket):
        def __init__(self, path, provider, *, capacity, refill_seconds):
            args.append((path, provider, capacity, refill_seconds))
            super().__init__(
                path,
                provider,
                capacity=capacity,
                refill_seconds=refill_seconds,
            )

    monkeypatch.setattr(module, "TokenBucket", RecordingBucket)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    result = module.read_web(
        "https://example.com/limited",
        allow_paid=True,
        no_cache=True,
        session_id="sess-limited",
    )

    assert args == [(state_dir() / "cost.db", "parallel", 10, 60)]
    assert result["status"] == "rate_limited"
    assert result["provider"] == "parallel"
    assert result["error"]["code"] == "parallel_local_rate_limited"
    # One token short at 10 tokens per 60 seconds.
    assert result["error"]["retry_after_seconds"] == 6.0
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (0.0, FROZEN_NOW)


def test_parallel_fallback_real_bucket_refuses_eleventh_call_in_a_minute(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    _freeze_cost_clock(monkeypatch)
    calls = []

    def counting_parallel(*args, **kwargs):
        calls.append(True)
        return _parallel_ok()

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", counting_parallel)

    results = [
        module.read_web(
            f"https://example.com/burst-{index}",
            allow_paid=True,
            no_cache=True,
            session_id="sess-burst",
        )
        for index in range(11)
    ]

    assert [result["status"] for result in results] == ["ok"] * 10 + ["rate_limited"]
    assert results[10]["error"]["retry_after_seconds"] == 6.0
    assert len(calls) == 10
    assert len(_cost_rows("sess-burst")) == 10
    assert _parallel_bucket_row() == (0.0, FROZEN_NOW)


def test_parallel_fallback_session_cap_blocks_call(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.paths import state_dir

    _freeze_cost_clock(monkeypatch)
    calls = []

    def counting_parallel(*args, **kwargs):
        calls.append(True)
        return _parallel_ok()

    # 0.001 + 0.001 == 0.002 exactly in binary floating point.
    monkeypatch.setattr(module, "PARALLEL_SESSION_COST_CAP_USD", 0.002)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", counting_parallel)

    results = [
        module.read_web(
            f"https://example.com/session-{index}",
            allow_paid=True,
            no_cache=True,
            session_id="sess-cap",
        )
        for index in range(3)
    ]

    assert [result["status"] for result in results] == [
        "ok",
        "ok",
        "cost_cap_exceeded",
    ]
    assert results[2]["error"]["code"] == "parallel_cost_cap_exceeded"
    assert results[2]["error"]["session_cap_usd"] == 0.002
    assert len(calls) == 2
    assert len(_cost_rows("sess-cap")) == 2
    # The refused third attempt spent no token.
    assert _parallel_bucket_row() == (8.0, FROZEN_NOW)
    # Parallel's cap never locks the session out of other paid providers.
    assert not CostLedger(state_dir() / "cost.db").is_paid_disabled("sess-cap")

    # Another session still has its own Parallel budget.
    other = module.read_web(
        "https://example.com/session-other",
        allow_paid=True,
        no_cache=True,
        session_id="sess-cap-other",
    )
    assert other["status"] == "ok"


def test_parallel_fallback_daily_cap_spans_sessions(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    _freeze_cost_clock(monkeypatch)
    calls = []

    def counting_parallel(*args, **kwargs):
        calls.append(True)
        return _parallel_ok()

    monkeypatch.setattr(module, "PARALLEL_DAILY_COST_CAP_USD", 0.001)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", counting_parallel)

    first = module.read_web(
        "https://example.com/day-a",
        allow_paid=True,
        no_cache=True,
        session_id="sess-day-a",
    )
    second = module.read_web(
        "https://example.com/day-b",
        allow_paid=True,
        no_cache=True,
        session_id="sess-day-b",
    )

    assert first["status"] == "ok"
    assert second["status"] == "cost_cap_exceeded"
    assert second["error"]["code"] == "parallel_cost_cap_exceeded"
    assert second["error"]["daily_cap_usd"] == 0.001
    assert len(calls) == 1
    # The refused second attempt spent no token.
    assert _parallel_bucket_row() == (9.0, FROZEN_NOW)


def test_parallel_fallback_ignores_hosted_browser_spend(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.paths import state_dir

    ledger = CostLedger(state_dir() / "cost.db")
    assert ledger.reserve(
        "sess-mixed",
        "browser-use-cloud",
        0.25,
        request_cap=0.25,
        session_cap=0.25,
        daily_cap=5.0,
    )
    ledger.disable_session("sess-mixed", "session_cap_exceeded")
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _parallel_ok)

    result = module.read_web(
        "https://example.com/mixed",
        allow_paid=True,
        no_cache=True,
        session_id="sess-mixed",
    )

    assert result["status"] == "ok"
    assert ("sess-mixed", "parallel", module.PARALLEL_EXTRACT_COST_USD) in _cost_rows(
        "sess-mixed"
    )


@pytest.mark.parametrize("sqlite_sum", ["native", "plain_float"])
def test_parallel_real_session_cap_allows_exactly_fifty_calls(
    monkeypatch,
    tmp_path,
    emulate_plain_float_sum,
    sqlite_sum,
):
    """The real caps, unpatched: $0.05 a session at $0.001 a call is 50
    calls, also where SQLite's SUM adds floats in order (before 3.43)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import cost
    from browser_fetch_router import read_web as module

    assert module.PARALLEL_EXTRACT_COST_USD == 0.001
    assert module.PARALLEL_SESSION_COST_CAP_USD == 0.05
    clock = _FrozenClock(FROZEN_NOW)
    monkeypatch.setattr(cost, "time", clock)
    if sqlite_sum == "plain_float":
        emulate_plain_float_sum()
    calls = []

    def counting_parallel(*args, **kwargs):
        calls.append(True)
        return _parallel_ok()

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", counting_parallel)

    statuses = []
    for index in range(51):
        # One token refills every 6 s (10 per 60 s), so the bucket never
        # refuses here; only the session cap does.
        clock.now = FROZEN_NOW + 6.0 * index
        result = module.read_web(
            f"https://example.com/real-cap-{index}",
            allow_paid=True,
            no_cache=True,
            session_id="sess-real-cap",
        )
        statuses.append(result["status"])

    assert statuses == ["ok"] * 50 + ["cost_cap_exceeded"]
    assert result["error"]["code"] == "parallel_cost_cap_exceeded"
    assert len(calls) == 50
    assert len(_cost_rows("sess-real-cap")) == 50


@pytest.mark.parametrize("scope", ["session", "day"])
def test_parallel_unreadable_ledger_amount_blocks_call(monkeypatch, tmp_path, scope):
    """A text amount in the cap's scope (SUM would count it as zero) means
    spend cannot be read: no paid call, reported as needing repair."""
    from contextlib import closing
    from datetime import UTC, datetime

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import CostLedger
    from browser_fetch_router.paths import state_dir

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)
    CostLedger(state_dir() / "cost.db")
    today = datetime.fromtimestamp(FROZEN_NOW, UTC).date().isoformat()
    with closing(sqlite3.connect(state_dir() / "cost.db")) as conn, conn:
        conn.execute(
            "INSERT INTO costs VALUES ('bad-row', ?, ?, 'parallel', 'unreadable', 't')",
            (
                "sess-bad-amount" if scope == "session" else "sess-other",
                "2020-01-01" if scope == "session" else today,
            ),
        )
    seeded = _cost_rows()
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    result = module.read_web(
        "https://example.com/bad-amount",
        allow_paid=True,
        no_cache=True,
        session_id="sess-bad-amount",
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "parallel_cost_controls_unavailable"
    assert result["error"]["reason"] == "ledger_unavailable"
    assert _cost_rows() == seeded
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


@pytest.mark.parametrize(
    "failure",
    [
        {
            "status": "provider_unavailable",
            "provider": "parallel",
            "route": "parallel",
            "evidence": {},
            "error": {"code": "parallel_http_error", "http_status": 500},
        },
        {
            "status": "provider_unavailable",
            "provider": "parallel",
            "route": "parallel",
            "evidence": {},
            "error": {"code": "parallel_request_failed", "message": "timeout"},
        },
        {
            "status": "rate_limited",
            "provider": "parallel",
            "route": "parallel",
            "evidence": {},
            "error": {"code": "parallel_rate_limited", "http_status": 429},
        },
    ],
)
def test_parallel_failed_call_keeps_its_ledger_row(monkeypatch, tmp_path, failure):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", lambda *_a, **_k: failure)

    result = module.read_web(
        "https://example.com/failed",
        allow_paid=True,
        no_cache=True,
        session_id="sess-failed",
    )

    assert result["status"] == failure["status"]
    assert result["error"]["code"] == failure["error"]["code"]
    assert _cost_rows("sess-failed") == [
        ("sess-failed", "parallel", module.PARALLEL_EXTRACT_COST_USD)
    ]


def test_parallel_exception_keeps_its_ledger_row(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    def exploding_parallel(*_args, **_kwargs):
        raise RuntimeError("connection reset mid-response")

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", exploding_parallel)

    with pytest.raises(RuntimeError, match="connection reset"):
        module.read_web(
            "https://example.com/exploded",
            allow_paid=True,
            no_cache=True,
            session_id="sess-exploded",
        )

    assert _cost_rows("sess-exploded") == [
        ("sess-exploded", "parallel", module.PARALLEL_EXTRACT_COST_USD)
    ]


@pytest.mark.parametrize("key", [None, "bad\x01key"], ids=["missing", "malformed"])
def test_parallel_missing_key_spends_no_token_and_writes_no_row(
    monkeypatch,
    tmp_path,
    key,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    if key is None:
        monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    else:
        monkeypatch.setenv("PARALLEL_API_KEY", key)
    from browser_fetch_router import env_allowlist
    from browser_fetch_router import read_web as module

    # The malformed-key warning is emitted once per process; keep this
    # test's warning out of the process-wide record other tests assert on.
    monkeypatch.setattr(env_allowlist, "_WARNED_MALFORMED_CREDS", set())

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)

    class NoRequestClient:
        def request(self, *_args, **_kwargs):
            raise AssertionError("missing key still sent a request")

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)

    result = module.read_web(
        "https://example.com/no-key",
        allow_paid=True,
        no_cache=True,
        session_id="sess-no-key",
        http_client_factory=lambda provider: (
            NoRequestClient() if provider == "parallel" else object()
        ),
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "parallel_key_missing"
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("bucket", "ledger_unavailable"),
        ("ledger", "ledger_unavailable"),
        ("ledger_locked", "ledger_busy"),
        ("init_locked", "ledger_busy"),
        ("mirror", "mirror_io_error"),
        ("mirror_fifo", "mirror_io_error"),
        ("mirror_locked", "mirror_lock_timeout"),
    ],
)
def test_parallel_cost_controls_unavailable_blocks_call(
    monkeypatch,
    tmp_path,
    broken,
    reason,
    fail_if_blocked,
):
    import fcntl
    import os
    import sqlite3

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import cost
    from browser_fetch_router import read_web as module
    from browser_fetch_router.cost import CostStoreUnavailable
    from browser_fetch_router.paths import state_dir

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)

    class Broken:
        def __init__(self, *_args, **_kwargs):
            raise CostStoreUnavailable("ledger_unavailable")

    holder = None
    db_holder = None
    init_holder = None
    if broken == "bucket":
        monkeypatch.setattr(module, "TokenBucket", Broken)
    elif broken == "ledger":
        monkeypatch.setattr(module, "CostLedger", Broken)
    elif broken == "ledger_locked":
        # Another writer holds the cost.db write lock past the busy timeout,
        # shortened here from the 10 s default for the reservation only.
        real_connect = cost._connect

        def short_busy_connect(path, *, timeout_seconds=0.05, deadline_monotonic=None):
            return real_connect(
                path,
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
            )

        db_holder = sqlite3.connect(state_dir() / "cost.db", isolation_level=None)
        db_holder.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(cost, "_connect", short_busy_connect)
    elif broken == "init_locked":
        # Another process holds the store's init lock past the deadline,
        # shortened here from the 10 s default.
        from browser_fetch_router.paths import SentinelLock

        real_init = cost._initialize_cost_store
        monkeypatch.setattr(
            cost,
            "_initialize_cost_store",
            lambda path: real_init(path, timeout_seconds=0.05),
        )
        init_holder = SentinelLock(state_dir() / ".cost.db.init.lock")
        init_holder.__enter__()
    elif broken == "mirror":
        # A directory where the audit mirror belongs makes the durable
        # append fail with a real OSError after the row is inserted.
        (state_dir() / "cost.jsonl").mkdir()
    elif broken == "mirror_fifo":
        # A FIFO with no reader: a blocking open for writing would wait
        # forever while the cost.db write lock is held.
        os.mkfifo(state_dir() / "cost.jsonl", 0o600)
    else:
        # Another writer holds the cost.jsonl flock past the bounded wait.
        mirror = state_dir() / "cost.jsonl"
        mirror.write_bytes(b"")
        monkeypatch.setattr(cost, "MIRROR_LOCK_TIMEOUT_SECONDS", 0.05)
        holder = os.open(mirror, os.O_RDWR)
        fcntl.flock(holder, fcntl.LOCK_EX)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    try:
        with fail_if_blocked():
            result = module.read_web(
                "https://example.com/broken-controls",
                allow_paid=True,
                no_cache=True,
                session_id="sess-broken",
            )
    finally:
        if holder is not None:
            os.close(holder)
        if init_holder is not None:
            init_holder.__exit__(None, None, None)
        if db_holder is not None:
            db_holder.execute("ROLLBACK")
            db_holder.close()

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "parallel_cost_controls_unavailable"
    assert result["error"]["reason"] == reason
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


def test_parallel_fallback_requires_session_id(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    result = module.read_web(
        "https://example.com/no-session",
        allow_paid=True,
        no_cache=True,
    )

    assert result["status"] == "usage_error"
    assert result["error"]["code"] == "parallel_session_id_missing"
    assert result["error"]["env"] == "BFR_SESSION_ID"
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


def test_parallel_fallback_refuses_generated_session_id(monkeypatch, tmp_path):
    """An id `current_session_id` generated because BFR_SESSION_ID is unset
    names one process, so it is refused like a missing one."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import read_web as module
    from browser_fetch_router.session import current_session_id

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    result = module.read_web(
        "https://example.com/generated-session",
        allow_paid=True,
        no_cache=True,
        session_id=current_session_id(),
    )

    assert result["status"] == "usage_error"
    assert result["error"]["code"] == "parallel_session_id_missing"
    assert result["error"]["env"] == "BFR_SESSION_ID"
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


def test_cli_parallel_fallback_without_session_id_is_usage_error(
    monkeypatch, tmp_path, capsys
):
    """BFR_SESSION_ID unset: the CLI would generate an id per process, giving
    every call a fresh session cap. The paid call is refused with the
    usage_error exit code before the bucket or the ledger is touched."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    from browser_fetch_router import cli
    from browser_fetch_router import read_web as module
    from browser_fetch_router.status import STATUS_EXIT_CODES

    _freeze_cost_clock(monkeypatch)
    _seed_parallel_bucket(10.0)
    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", _forbidden_parallel)

    rc = cli.main([
        "read-web", "https://example.com/cli-no-session", "--allow-paid", "--json", "--no-cache",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == STATUS_EXIT_CODES["usage_error"]
    assert payload["status"] == "usage_error"
    assert payload["error"]["code"] == "parallel_session_id_missing"
    assert payload["error"]["env"] == "BFR_SESSION_ID"
    assert _cost_rows() == []
    assert _parallel_bucket_row() == (10.0, FROZEN_NOW)


def test_cli_parallel_fallback_charges_the_callers_session_id(
    monkeypatch, tmp_path, capsys
):
    """With BFR_SESSION_ID set, the CLI's paid call goes ahead and is
    charged to that session."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    monkeypatch.setenv("BFR_SESSION_ID", "bfr-cli-caller")
    from browser_fetch_router import cli
    from browser_fetch_router import read_web as module

    _freeze_cost_clock(monkeypatch)
    calls = []

    def recording_parallel(*args, **kwargs):
        calls.append(args)
        return _parallel_ok()

    monkeypatch.setattr(module, "fetch_jina", _jina_insufficient)
    monkeypatch.setattr(module, "fetch_parallel", recording_parallel)

    cli.main([
        "read-web", "https://example.com/cli-session", "--allow-paid", "--json", "--no-cache",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert payload["provider"] == "parallel"
    assert len(calls) == 1
    assert _cost_rows() == [("bfr-cli-caller", "parallel", 0.001)]


@pytest.mark.parametrize(
    "doc",
    ["README.md", "docs/browser-fetch-router-read-web-contract.md"],
)
def test_parallel_docs_state_the_real_scope_of_its_controls(doc):
    """The bucket and caps live in one state directory, not one machine; the
    price behind the caps is Parallel's listed price, not checked against a
    bill, so they are call counts; the daily cap counts calls by the UTC day
    they are approved, so a calendar day can see more requests sent, by the
    previous day's unsent approvals (any number of callers); Parallel ignores
    hosted-browser lockouts."""
    from pathlib import Path

    from browser_fetch_router.read_web import (
        PARALLEL_DAILY_COST_CAP_USD,
        PARALLEL_EXTRACT_COST_USD,
        PARALLEL_SESSION_COST_CAP_USD,
    )

    repo = Path(__file__).resolve().parents[2]
    text = " ".join((repo / doc).read_text(encoding="utf-8").split())
    session_calls = round(PARALLEL_SESSION_COST_CAP_USD / PARALLEL_EXTRACT_COST_USD)
    daily_calls = round(PARALLEL_DAILY_COST_CAP_USD / PARALLEL_EXTRACT_COST_USD)

    for phrase in (
        "`$HOME/.local/state/browser-fetch-router`",
        "not machine-wide" if doc.startswith("docs/") else "not per machine",
        "$1 per 1,000 URLs",
        "checked 2026-12-11; not checked against a bill",
        f"{session_calls} calls per session",
        f"{daily_calls} calls per day",
        "The daily cap counts calls by the UTC day they are approved",
        "a call approved just before 00:00 UTC and sent just after it counts "
        "against the earlier day",
        f"can exceed {daily_calls} by the previous day's calls approved but not "
        "yet sent at midnight",
        "burst of 10",
        "one call every 6 seconds",
        "Parallel does not honour hosted-browser lockouts",
    ):
        assert phrase in text, phrase
    for overstatement in (
        "every process on the machine",
        "rate limited per machine",
        "for a single caller",
        "reported by a web search",
    ):
        assert overstatement not in text, overstatement
