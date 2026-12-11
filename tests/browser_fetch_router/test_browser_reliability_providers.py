import json

import pytest

from browser_fetch_router.providers import jina
from browser_fetch_router.providers import parallel
from browser_fetch_router.providers import reddit

SYNTHETIC_JINA_KEY = "jina_" + "A" * 24


def _example_domain_jina_text() -> str:
    return "\n".join(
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
    )


class _Response:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


class _TextClient:
    def __init__(self, text: str, *, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code
        self.requested: list[str] = []
        self.requests: list[dict[str, object]] = []

    def get_text(
        self,
        url: str,
        *,
        max_bytes: int,
        extra_headers: dict[str, str] | None = None,
    ) -> _Response:
        self.requested.append(url)
        self.requests.append(
            {
                "url": url,
                "max_bytes": max_bytes,
                "extra_headers": extra_headers,
            }
        )
        return _Response(self.status_code, self.text)


class _FailingTextClient:
    def __init__(self, message: str) -> None:
        self.message = message

    def get_text(
        self,
        url: str,
        *,
        max_bytes: int,
        extra_headers: dict[str, str] | None = None,
    ) -> _Response:
        raise RuntimeError(self.message)


class _LegacyTextClient:
    def __init__(self, text: str, *, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code
        self.requested: list[str] = []

    def get_text(self, url: str, *, max_bytes: int) -> _Response:
        self.requested.append(url)
        return _Response(self.status_code, self.text)


class _InternalTypeErrorClient:
    def __init__(self, message: str) -> None:
        self.message = message
        self.requests: list[dict[str, object]] = []

    def get_text(
        self,
        url: str,
        *,
        max_bytes: int,
        extra_headers: dict[str, str] | None = None,
    ) -> _Response:
        self.requests.append(
            {
                "url": url,
                "max_bytes": max_bytes,
                "extra_headers": extra_headers,
            }
        )
        raise TypeError(self.message)


class _RequestClient:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.requests: list[dict[str, object]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        body: bytes,
        max_bytes: int,
        extra_headers: dict[str, str],
    ) -> _Response:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "body": body,
                "max_bytes": max_bytes,
                "extra_headers": extra_headers,
            }
        )
        return self.response


def test_jina_accepts_short_valid_public_page_content():
    client = _TextClient(_example_domain_jina_text())

    result = jina.fetch("https://example.com/", {}, http_client=client)

    assert result["status"] == "ok"
    assert result["title"] == "Title: Example Domain"
    assert "illustrative examples" in result["content_markdown"]
    assert result["evidence"]["quality"]["is_short_valid_content"] is True
    assert client.requested == ["https://r.jina.ai/https://example.com/"]


def test_jina_direct_call_ignores_explicit_key_without_opt_in(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", SYNTHETIC_JINA_KEY)
    client = _LegacyTextClient(_example_domain_jina_text())

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": False},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "ok"
    assert client.requested == ["https://r.jina.ai/https://example.com/"]


def test_jina_direct_opt_in_without_argument_never_uses_ambient_key(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", SYNTHETIC_JINA_KEY)
    client = _TextClient(_example_domain_jina_text())

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        http_client=client,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "jina_key_missing"
    assert client.requests == []


def test_jina_sends_bearer_header_only_with_explicit_opt_in_and_key():
    client = _TextClient(_example_domain_jina_text())

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "ok"
    assert client.requests[0]["extra_headers"] == {
        "Authorization": f"Bearer {SYNTHETIC_JINA_KEY}"
    }


def test_jina_rejects_malformed_explicit_key_without_request(capsys):
    malformed = "jina_" + "A" * 20 + "=inside"
    client = _TextClient(_example_domain_jina_text())

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=malformed,
        http_client=client,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "jina_key_malformed"
    assert client.requests == []
    assert malformed not in json.dumps(result)
    assert malformed not in capsys.readouterr().err


def test_jina_authenticated_client_without_header_capability_is_setup_failure():
    client = _LegacyTextClient(_example_domain_jina_text())

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "tool_setup_failed"
    assert result["error"]["code"] == "jina_http_client_incompatible"
    assert SYNTHETIC_JINA_KEY not in json.dumps(result)
    assert client.requested == []


def test_jina_bind_compatible_internal_type_error_is_not_interface_failure():
    client = _InternalTypeErrorClient(
        f"failed with Authorization: Bearer {SYNTHETIC_JINA_KEY}"
    )

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "internal_error"
    assert result["error"]["code"] == "jina_http_client_internal_error"
    assert SYNTHETIC_JINA_KEY not in json.dumps(result)
    assert len(client.requests) == 1


def test_jina_anonymous_401_requests_explicit_retry_flag():
    client = _TextClient("authorization required", status_code=401)

    result = jina.fetch("https://example.com/", {}, http_client=client)

    assert result["status"] == "auth_required"
    assert result["error"] == {
        "code": "jina_auth_required",
        "http_status": 401,
        "message": "Jina Reader requires explicit authenticated access",
        "retry_flag": "--allow-jina-auth",
    }


def test_jina_authenticated_401_does_not_echo_key():
    client = _TextClient(
        f"Invalid Authorization: Bearer {SYNTHETIC_JINA_KEY}",
        status_code=401,
    )

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"]["code"] == "jina_auth_failed"
    assert result["error"]["http_status"] == 401
    assert SYNTHETIC_JINA_KEY not in json.dumps(result)


@pytest.mark.parametrize("authenticated", [False, True])
def test_jina_403_is_combined_access_or_quota_denial(authenticated):
    client = _TextClient("forbidden", status_code=403)

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": authenticated},
        credential=SYNTHETIC_JINA_KEY if authenticated else None,
        http_client=client,
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"] == {
        "code": "jina_access_or_quota_denied",
        "http_status": 403,
        "message": "Jina Reader denied access or account quota",
    }


def test_jina_maps_rate_limit():
    client = _TextClient("rate limit exceeded", status_code=429)

    result = jina.fetch("https://example.com/", {}, http_client=client)

    assert result["status"] == "rate_limited"
    assert result["error"] == {
        "code": "jina_rate_limited",
        "http_status": 429,
    }


def test_jina_maps_service_unavailable_as_provider_failure():
    client = _TextClient("temporarily unavailable", status_code=503)

    result = jina.fetch("https://example.com/", {}, http_client=client)

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {
        "code": "jina_http_error",
        "http_status": 503,
    }


def test_jina_request_exception_does_not_echo_explicit_key():
    client = _FailingTextClient(
        f"failed with Authorization: Bearer {SYNTHETIC_JINA_KEY}"
    )

    result = jina.fetch(
        "https://example.com/",
        {"allow_jina_auth": True},
        credential=SYNTHETIC_JINA_KEY,
        http_client=client,
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {
        "code": "jina_request_failed",
        "message": "Jina Reader request failed",
    }
    assert SYNTHETIC_JINA_KEY not in json.dumps(result)


def test_read_web_accepts_short_valid_public_page_content(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    from browser_fetch_router import read_web as module

    payload = module.read_web(
        "https://example.com/",
        no_cache=True,
        http_client=_TextClient(_example_domain_jina_text()),
    )

    assert payload["status"] == "ok"
    assert payload["provider"] == "jina-reader"
    assert payload["title"] == "Title: Example Domain"
    assert "illustrative examples" in payload["content_markdown"]
    assert payload["quality"]["is_short_valid_content"] is True


def test_read_web_paid_fallback_uses_parallel_extract_v1_response(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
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
    client = _RequestClient(
        _Response(
            200,
            json.dumps(
                {
                    "extract_id": "extract_123",
                    "results": [
                        {
                            "url": "https://example.com/article",
                            "title": "Example Article",
                            "full_content": "# Example Article\n\nRecovered by paid extract.",
                        }
                    ],
                    "errors": [],
                    "session_id": "session_123",
                }
            ),
        )
    )

    payload = module.read_web(
        "https://example.com/article",
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
        http_client_factory=lambda provider: (
            client if provider == "parallel" else object()
        ),
    )

    assert payload["status"] == "ok"
    assert payload["provider"] == "parallel"
    assert payload["route"] == "jina-reader"
    assert payload["title"] == "Example Article"
    assert "Recovered by paid extract" in payload["content_markdown"]
    assert client.requests[0]["url"] == "https://api.parallel.ai/v1/extract"


def test_read_web_paid_fallback_uses_parallel_specific_default_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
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

    captured: dict[str, float] = {}

    class _ParallelTimeoutClient:
        def __init__(self, timeout: float = 30.0) -> None:
            captured["timeout"] = timeout

        def request(self, *_args, **_kwargs) -> _Response:
            return _Response(
                200,
                json.dumps(
                    {
                        "extract_id": "extract_123",
                        "results": [
                            {
                                "url": "https://example.com/article",
                                "excerpts": ["Recovered by paid extract."],
                            }
                        ],
                        "errors": [],
                        "session_id": "session_123",
                    }
                ),
            )

    monkeypatch.setattr(parallel, "SafeHttpClient", _ParallelTimeoutClient)

    payload = module.read_web(
        "https://example.com/article",
        allow_paid=True,
        session_id="test-session",
        no_cache=True,
    )

    assert payload["status"] == "ok"
    assert payload["provider"] == "parallel"
    assert captured["timeout"] >= 60.0


def test_reddit_dict_listing_shapes_subreddit_posts():
    payload = {
        "data": {
            "children": [
                {
                    "data": {
                        "title": "Python 3.14 release notes",
                        "author": "releasebot",
                        "subreddit": "python",
                        "score": 314,
                        "num_comments": 27,
                        "permalink": "/r/Python/comments/abc/python_314_release_notes/",
                        "selftext": "Highlights from the release.",
                    }
                },
                {
                    "data": {
                        "title": "Packaging question",
                        "author": "packager",
                        "subreddit": "python",
                        "score": 42,
                        "num_comments": 8,
                    }
                },
            ]
        }
    }
    client = _TextClient(json.dumps(payload))

    result = reddit.fetch("https://www.reddit.com/r/python/", {"http_client": client})

    assert result["status"] == "ok"
    assert result["title"] == "Python 3.14 release notes"
    assert "# r/python" in result["content_markdown"]
    assert "Python 3.14 release notes" in result["content_markdown"]
    assert "u/releasebot" in result["content_markdown"]
    assert "Highlights from the release." in result["content_markdown"]
    assert "Packaging question" in result["content_markdown"]
    assert client.requested == ["https://www.reddit.com/r/python.json?limit=3"]


def test_reddit_dict_empty_listing_reports_insufficient_content():
    client = _TextClient(json.dumps({"data": {"children": []}}))

    result = reddit.fetch("https://www.reddit.com/r/empty/", {"http_client": client})

    assert result["status"] == "insufficient_content"
    assert result["error"] == {"code": "reddit_empty_listing"}
    assert result["content_markdown"] is None


def test_reddit_post_comment_list_shape_still_works():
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
        {
            "data": {
                "children": [
                    {"data": {"author": "alice", "body": "First comment"}},
                    {"data": {"author": "bob", "body": "Second comment"}},
                ]
            }
        },
    ]
    client = _TextClient(json.dumps(payload))

    result = reddit.fetch(
        "https://www.reddit.com/r/python/comments/abc/post_title/",
        {"http_client": client},
    )

    assert result["status"] == "ok"
    assert result["title"] == "Post title"
    assert "# Post title" in result["content_markdown"]
    assert "Post body" in result["content_markdown"]
    assert "**alice**: First comment" in result["content_markdown"]


def test_parallel_extract_uses_v1_api_shape_and_reads_excerpts(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            200,
            json.dumps(
                {
                    "extract_id": "extract_123",
                    "results": [
                        {
                            "url": "https://example.com/article",
                            "title": "Example Article",
                            "excerpts": [
                                "First relevant excerpt.",
                                "Second relevant excerpt.",
                            ],
                        }
                    ],
                    "errors": [],
                    "session_id": "session_123",
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "ok"
    assert result["title"] == "Example Article"
    assert (
        result["content_markdown"]
        == "First relevant excerpt.\n\nSecond relevant excerpt."
    )
    assert result["provider"] == "parallel"
    assert result["route"] == "parallel"

    assert len(client.requests) == 1
    request = client.requests[0]
    assert request["method"] == "POST"
    assert request["url"] == "https://api.parallel.ai/v1/extract"
    assert request["extra_headers"] == {
        "x-api-key": "test-parallel-key",
        "Content-Type": "application/json",
    }
    body = json.loads(request["body"])
    assert body["urls"] == ["https://example.com/article"]
    assert isinstance(body["objective"], str)
    assert "Extract" in body["objective"]


def test_parallel_extract_strips_full_content(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            200,
            json.dumps(
                {
                    "extract_id": "extract_123",
                    "results": [
                        {
                            "url": "https://example.com/article",
                            "title": "Example Article",
                            "full_content": "\n\n# Example Article\n\nRecovered by paid extract.\n\n",
                        }
                    ],
                    "errors": [],
                    "session_id": "session_123",
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "ok"
    assert result["content_markdown"] == "# Example Article\n\nRecovered by paid extract."


def test_parallel_extract_uses_provider_specific_timeout(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    captured: dict[str, float] = {}

    class _ParallelTimeoutClient:
        def __init__(self, timeout: float = 30.0) -> None:
            captured["timeout"] = timeout

        def request(self, *_args, **_kwargs) -> _Response:
            return _Response(
                200,
                json.dumps(
                    {
                        "extract_id": "extract_123",
                        "results": [
                            {
                                "url": "https://example.com/article",
                                "excerpts": ["Recovered by paid extract."],
                            }
                        ],
                        "errors": [],
                        "session_id": "session_123",
                    }
                ),
            )

    monkeypatch.setattr(parallel, "SafeHttpClient", _ParallelTimeoutClient)

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True},
    )

    assert result["status"] == "ok"
    assert captured["timeout"] >= 60.0


def test_parallel_extract_preserves_v1_validation_error_details(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            422,
            json.dumps(
                {
                    "type": "error",
                    "error": {
                        "ref_id": "extract_123",
                        "message": "Request validation error",
                    },
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {
        "code": "parallel_http_error",
        "http_status": 422,
        "message": "Request validation error",
        "ref_id": "extract_123",
    }


def test_parallel_extract_maps_missing_key_without_request(monkeypatch):
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    client = _RequestClient(_Response(200, "{}"))

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"] == {"code": "parallel_key_missing"}
    assert client.requests == []


def test_parallel_extract_sends_passed_key_without_reading_env(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "env-key-not-sent")

    def env_read(*_args, **_kwargs):
        raise AssertionError("passed api_key still read the environment")

    monkeypatch.setattr(parallel, "require_key", env_read)
    client = _RequestClient(_Response(429, "{}"))

    parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
        api_key="validated-key",
    )

    assert len(client.requests) == 1
    assert client.requests[0]["extra_headers"]["x-api-key"] == "validated-key"


def test_parallel_extract_maps_rate_limit(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            429,
            json.dumps(
                {
                    "type": "error",
                    "error": {
                        "ref_id": "extract_123",
                        "message": "Rate limit exceeded",
                    },
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "rate_limited"
    assert result["error"] == {
        "code": "parallel_rate_limited",
        "http_status": 429,
        "message": "Rate limit exceeded",
        "ref_id": "extract_123",
    }


def test_parallel_extract_maps_auth_failure(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            401,
            json.dumps(
                {
                    "type": "error",
                    "error": {
                        "ref_id": "extract_123",
                        "message": "Invalid API key",
                    },
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "quota_or_key_missing"
    assert result["error"] == {
        "code": "parallel_auth_failed",
        "http_status": 401,
        "message": "Invalid API key",
        "ref_id": "extract_123",
    }


def test_parallel_extract_rejects_invalid_json(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(_Response(200, "{not json"))

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {"code": "parallel_invalid_json"}


def test_parallel_extract_rejects_malformed_success_json_shape(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(_Response(200, "[]"))

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {"code": "parallel_invalid_json"}


def test_parallel_extract_maps_empty_result_without_url_error(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            200,
            json.dumps(
                {
                    "extract_id": "extract_123",
                    "results": [],
                    "errors": [],
                    "session_id": "session_123",
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "insufficient_content"
    assert result["error"] == {"code": "parallel_empty_response"}


def test_parallel_extract_preserves_v1_url_error_details(monkeypatch):
    monkeypatch.setenv("PARALLEL_API_KEY", "test-parallel-key")
    client = _RequestClient(
        _Response(
            200,
            json.dumps(
                {
                    "extract_id": "extract_123",
                    "results": [],
                    "errors": [
                        {
                            "url": "https://example.com/article",
                            "error_type": "fetch_error",
                            "http_status_code": 500,
                            "content": "Error fetching content from target",
                        }
                    ],
                    "session_id": "session_123",
                }
            ),
        )
    )

    result = parallel.fetch(
        "https://example.com/article",
        {"allow_paid": True, "http_client": client},
    )

    assert result["status"] == "provider_unavailable"
    assert result["error"] == {
        "code": "parallel_extract_error",
        "error_type": "fetch_error",
        "http_status": 500,
        "message": "Error fetching content from target",
    }
