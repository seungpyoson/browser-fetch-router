# Jina Authentication and Read-Web Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve issue #67 by making Jina Reader authentication an explicit, per-invocation capability while preserving anonymous defaults, preventing cross-provider credential leakage, and loading `JINA_API_KEY` through the existing Development-vault registry.

**Architecture:** `agent-config` remains the single 1Password reference source and its generic `load-env` implementation remains unchanged. In `browser-fetch-router`, the shared CLI owns consent, cache namespaces, locking, rate limiting, and provider-scoped client selection; `env_allowlist.py` owns offline credential validation; the Jina adapter owns request construction and response classification. All agent adapters remain thin wrappers over the same CLI.

**Tech Stack:** Python 3.11+, stdlib `argparse`/`inspect`/`sqlite3`/`fcntl`/`urllib.parse`, pytest, Bash registry metadata, 1Password CLI, JSON Schema.

**Approved design:** `docs/superpowers/specs/2026-07-31-jina-auth-hardening-design.md`

**Tracked issue:** [#67 — Jina route fails with HTTP 401](https://github.com/seungpyoson/browser-fetch-router/issues/67)

## Global Constraints

- Use synthetic credentials only in code and tests. Never print, log, hash, measure, snapshot, or commit the real Development-vault credential.
- `JINA_API_KEY` being present is configuration, not consent. Without `--allow-jina-auth`, no code path may read, validate, or send it.
- `--allow-paid` remains Parallel-only. It must not authorize Jina authentication.
- Provider policy stays in the shared CLI. Do not add Claude-only launchers, hooks, skills, or credential brokers.
- The generic provider context may carry `allow_jina_auth: bool`; it may not carry the Jina credential, an Authorization header, or a secret-derived value.
- Automated tests must make no authenticated Jina request and no paid Parallel request.
- Preserve unrelated user changes in both worktrees. Before each commit, inspect `git status --short` and stage only the files named by that task.
- Follow red-green-refactor for every production change. If a claimed RED test passes, stop and correct the test before implementing.
- Run router tests from the router repository root and registry tests from the sibling `../agent-config` repository.
- Roll out the default-anonymous router capability before refreshing the runtime registry.

## File Map

### Companion registry repository

- `../agent-config/lib/key_registry.sh` — canonical `JINA_API_KEY` 1Password reference.
- `../agent-config/lib/tests/test_key_registry.py` — portable-provider mapping contract.
- `../agent-config/lib/tests/op_literal_inventory.json` — exact registry and aggregate literal inventory.
- `../agent-config/lib/load_env.py` — generic loader; verify but do not modify.

### Router public surface

- `browser_fetch_router/cli.py` — `--allow-jina-auth` and `--global-shim`.
- `browser_fetch_router/schemas/v1.json` — explicit flag defaults and doctor capability.
- `browser_fetch_router/read_web.py` — consent, cache/lock order, credential retrieval, limiter, and client isolation.

### Credential and provider boundary

- `browser_fetch_router/env_allowlist.py` — provider-specific offline validator dispatch.
- `browser_fetch_router/providers/jina.py` — explicit credential argument, anonymous compatibility, response mapping.
- `browser_fetch_router/providers/parallel.py` — provider-scoped client argument.
- `browser_fetch_router/providers/fxtwitter.py` and `browser_fetch_router/providers/reddit.py` — primary-provider client argument parity.

### Shared state and transport

- `browser_fetch_router/cache.py` — existing cache and best-effort lock primitives.
- `browser_fetch_router/cost.py` — common cost-store initialization and authenticated Jina token bucket.
- `browser_fetch_router/paths.py` — optional bounded `SentinelLock` acquisition.
- `browser_fetch_router/http_client.py` — full-origin redirect header containment.
- `browser_fetch_router/audit.py` — bounded multi-view Jina credential redaction.

### Diagnostics, docs, and adapters

- `browser_fetch_router/doctor.py` — truthful credential state and explicit global-shim verification.
- `browser_fetch_router/install_agent.py` — generated thin-adapter text.
- `browser_fetch_router/adapters/{claude,codex,gemini,kimi,opencode,pi}/SKILL.md` — packaged thin adapters.
- `README.md` and `docs/browser-fetch-router-read-web-contract.md` — operator contract.

---

### Task 1: Finish the companion registry change and exact-literal inventory

**Repository:** `../agent-config`

**Files:**

- Verify existing changes: `lib/key_registry.sh`
- Verify existing changes: `lib/tests/test_key_registry.py`
- Modify: `lib/tests/op_literal_inventory.json`
- Do not modify: `lib/load_env.py`

**Interfaces:**

- Consumes: `${__CLAUDE_KEYREG_VAULT_NAME}` and the existing generic `ai:op://` registry grammar.
- Produces: `JINA_API_KEY -> op://Development/jina-api/api-key` under the default Development vault.

- [ ] **Step 1: Confirm the source mapping already follows the generic pattern**

Run:

```bash
git diff main...HEAD -- lib/key_registry.sh lib/tests/test_key_registry.py
python3 -m pytest lib/tests/test_key_registry.py -q
```

Expected: the diff contains exactly one registry line and one portable-provider fixture; registry tests pass. The registry line must be:

```bash
"JINA_API_KEY=ai:op://${__CLAUDE_KEYREG_VAULT_NAME}/jina-api/api-key"
```

The Python mapping must be:

```python
"JINA_API_KEY": "op://Development/jina-api/api-key",
```

- [ ] **Step 2: Prove the literal inventory is RED**

Run:

```bash
python3 -m pytest lib/tests/test_runtime_config_files.py::test_active_secret_surfaces_have_one_resolver_and_never_execute_cache -q
```

Expected: failure containing an unapproved `lib/key_registry.sh` Jina line plus stale/unapproved `PORTABLE_AI_PROVIDER_KEYS` assignment findings.

- [ ] **Step 3: Update both inventory surfaces**

In the `lib/key_registry.sh` inventory object, add:

```json
"line: \"JINA_API_KEY=ai:op://${__CLAUDE_KEYREG_VAULT_NAME}/jina-api/api-key\"": 1
```

In the `lib/tests/test_key_registry.py` inventory object, replace the old eight-reference `PORTABLE_AI_PROVIDER_KEYS` assignment with the exact current assignment reported by the failing test. It must contain `JINA_API_KEY` immediately after `PARALLEL_API_KEY`, and its occurrence count must be `9`.

- [ ] **Step 4: Verify GREEN**

Run:

```bash
python3 -m pytest lib/tests/test_key_registry.py lib/tests/test_runtime_config_files.py::test_active_secret_surfaces_have_one_resolver_and_never_execute_cache -q
git diff --check
```

Expected: all selected tests pass and `lib/load_env.py` remains unchanged.

- [ ] **Step 5: Commit the companion change**

```bash
git add lib/key_registry.sh lib/tests/test_key_registry.py lib/tests/op_literal_inventory.json
git commit -m "Register Jina API key"
```

---

### Task 2: Enforce the provider-specific Jina credential grammar

**Repository:** `browser-fetch-router`

**Files:**

- Modify: `tests/browser_fetch_router/test_env_allowlist.py`
- Modify: `browser_fetch_router/env_allowlist.py`

**Interfaces:**

- Consumes: an environment variable name and local string value.
- Produces: `missing | malformed | configured`; configured means syntax-only, never remote acceptance.
- Adds: `validate_provider_credential(env_var: str, value: str) -> bool`.

- [ ] **Step 1: Replace permissive fixtures with the exact validator contract**

Use a synthetic helper:

```python
def _valid_jina_key(*, suffix: str = "A" * 24) -> str:
    return f"jina_{suffix}"
```

Add these tests:

```python
def test_jina_validator_accepts_rfc6750_wire_characters():
    value = _valid_jina_key(suffix="Ab9-._~+/token===")
    assert env_allowlist.validate_provider_credential("JINA_API_KEY", value)


@pytest.mark.parametrize(
    "value",
    [
        "jina_" + "A" * 13,
        "jina_" + "A" * 252,
        "wrong_" + "A" * 24,
        "jina_" + "A" * 20 + "=inside",
        "jina_" + "A" * 20 + "!",
        "jina_" + "A" * 20 + " ",
        "jina_" + "A" * 20 + "\n",
    ],
)
def test_jina_validator_rejects_wrong_bounds_prefix_or_bearer_grammar(value):
    assert not env_allowlist.validate_provider_credential("JINA_API_KEY", value)
```

Keep generic provider behavior pinned:

```python
def test_non_jina_provider_keeps_existing_printable_ascii_rule():
    assert env_allowlist.validate_provider_credential("PARALLEL_API_KEY", "plain-printable-key")
```

Update existing Jina fixtures to valid-shaped synthetic values and assert malformed values never appear in warnings.

- [ ] **Step 2: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_env_allowlist.py -q
```

Expected: `validate_provider_credential` is missing, and current printable-ASCII validation accepts invalid Jina forms.

- [ ] **Step 3: Add the validator map**

Implement the RFC 6750 boundary with a full match:

```python
_BEARER_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")


def _valid_jina_api_key(value: str) -> bool:
    return (
        20 <= len(value) <= 256
        and value.startswith("jina_")
        and _BEARER_TOKEN_RE.fullmatch(value) is not None
    )


_PROVIDER_CREDENTIAL_VALIDATORS = {
    "JINA_API_KEY": _valid_jina_api_key,
}
```

`validate_provider_credential` must first retain the generic non-empty, ASCII, printable rule, then apply the optional per-variable validator. Route `_provider_credential_value_and_state`, `provider_credential_state`, and `provider_credential` through that one function.

Do not enforce an exact 65-character length. A code comment may note that
current Jina OpenAPI error prose mentions 65, but the implemented contract is
the approved 20–256 bound plus standardized Bearer grammar.

- [ ] **Step 4: Verify GREEN and regression safety**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_env_allowlist.py tests/browser_fetch_router/test_round5_replication.py -q
git diff --check
```

- [ ] **Step 5: Commit**

```bash
git add browser_fetch_router/env_allowlist.py tests/browser_fetch_router/test_env_allowlist.py
git commit -m "Validate Jina bearer credentials"
```

---

### Task 3: Make the Jina adapter explicit, anonymous-by-default, and truthful

**Files:**

- Modify: `browser_fetch_router/providers/jina.py`
- Modify: `browser_fetch_router/read_web.py`
- Modify: `tests/browser_fetch_router/test_browser_reliability_providers.py`

**Interfaces:**

- Replace: `fetch(url, ctx)`
- With: `fetch(url, ctx, *, credential: str | None = None, http_client: object | None = None)`
- Invariant: the adapter never reads `JINA_API_KEY` from the environment.

- [ ] **Step 1: Add direct-adapter consent and compatibility tests**

Use a valid synthetic value:

```python
SYNTHETIC_JINA_KEY = "jina_" + "A" * 24
```

Add named tests that assert:

```python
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
```

`_LegacyTextClient.get_text` must accept only `url` and `max_bytes`; its anonymous test proves `extra_headers` is omitted rather than passed as `None`.

- [ ] **Step 2: Add authenticated signature and response tests**

Cover these exact outcomes:

- valid explicit key sends one `Authorization: Bearer <synthetic>` header;
- malformed explicit key returns `quota_or_key_missing / jina_key_malformed` without a call;
- authenticated client whose signature cannot bind `extra_headers` returns `tool_setup_failed / jina_http_client_incompatible`;
- a bind-compatible client that raises `TypeError` internally returns `internal_error / jina_http_client_internal_error`;
- anonymous `401` returns `auth_required / jina_auth_required` with `retry_flag: --allow-jina-auth`;
- authenticated `401` returns `quota_or_key_missing / jina_auth_failed`;
- either mode's `403` returns `quota_or_key_missing / jina_access_or_quota_denied`;
- upstream `429` returns `rate_limited / jina_rate_limited` with only `http_status: 429`;
- `404` and other `4xx/5xx` retain their specified classifications;
- exception text, response text, result, and evidence contain neither the synthetic key nor the complete Authorization header.

- [ ] **Step 3: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_browser_reliability_providers.py -q
```

Expected: current code auto-reads the environment, always passes `extra_headers`, conflates `401/403`, and catches internal `TypeError` as a provider outage.

- [ ] **Step 4: Implement the explicit adapter contract**

Required control flow:

```python
allow_auth = bool(ctx.get("allow_jina_auth", False))
client = http_client or SafeHttpClient()

if not allow_auth:
    response = client.get_text(target, max_bytes=10_000_000)
else:
    if credential is None:
        return _key_missing_result(target)
    if not validate_provider_credential(JINA_API_KEY_ENV, credential):
        return _key_malformed_result(target)
    headers = {"Authorization": f"Bearer {credential}"}
    call = client.get_text
    try:
        inspect.signature(call).bind(
            target,
            max_bytes=10_000_000,
            extra_headers=headers,
        )
    except (TypeError, ValueError):
        return _client_incompatible_result(target)
    try:
        response = call(
            target,
            max_bytes=10_000_000,
            extra_headers=headers,
        )
    except TypeError:
        return _client_internal_error_result(target)
```

Keep `SafetyError` propagation unchanged. All locally generated messages must be static and secret-free.

At the existing routing call site, extract the current injected primary client
and pass it through the new explicit keyword so this slice does not break
`read_web(http_client=...)` before Task 6 completes the provider-scoped client
refactor:

```python
return fetch_jina(
    url,
    ctx,
    credential=None,
    http_client=ctx.get("http_client"),
)
```

Update every monkeypatched `fetch_jina` double in the selected provider test
file to accept the new keyword arguments explicitly or via `**kwargs`.

- [ ] **Step 5: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_browser_reliability_providers.py tests/browser_fetch_router/test_read_web.py -q
git diff --check
```

- [ ] **Step 6: Commit**

```bash
git add browser_fetch_router/providers/jina.py browser_fetch_router/read_web.py tests/browser_fetch_router/test_browser_reliability_providers.py
git commit -m "Require explicit Jina adapter authentication"
```

---

### Task 4: Harden common cost-store initialization and bounded sentinel locking

**Files:**

- Modify: `browser_fetch_router/paths.py`
- Modify: `browser_fetch_router/cost.py`
- Modify: `tests/browser_fetch_router/test_cost.py`
- Modify: `tests/browser_fetch_router/test_round17_replication.py`

**Interfaces:**

- Preserve blocking `SentinelLock(path)` behavior for existing consumers.
- Add bounded acquisition for the cost initializer.
- Add one common cost-store initializer used by `CostLedger`, `TokenBucket`, and `CircuitBreaker`.
- Add a static exception type for TokenBucket initialization/read/write failures that routing can map to `jina_limiter_unavailable`.

- [ ] **Step 1: Add bounded-lock tests**

Add a child-process test that holds the sentinel and a parent assertion that:

```python
started = time.monotonic()
with pytest.raises(TimeoutError, match="sentinel_lock_timeout"):
    with SentinelLock(lock_path, timeout_seconds=0.2):
        pass
assert time.monotonic() - started < 1.0
```

Also retain a test proving `SentinelLock(path)` without a timeout still uses the existing blocking context-manager contract.

- [ ] **Step 2: Add absent-database cold-start tests**

From a genuinely absent `cost.db`, start a mixed process set that constructs both:

```python
CostLedger(db_path)
TokenBucket(
    db_path,
    "jina-reader-auth",
    capacity=20,
    refill_seconds=60,
)
```

Use a process-safe queue to collect exceptions. Assert every worker succeeds, the database exists with mode `0o600`, the parent directory is `0o700`, and both the `costs` and `token_buckets` tables exist.

Add corrupt/read-only initialization tests that raise the new static cost-store exception within the ten-second budget rather than raw `sqlite3.OperationalError`.

Add auth-bucket semantics tests for provider ID `jina-reader-auth`: two
independent instances share state; the first 20 same-time consumes succeed and
the 21st fails; one token refills after three seconds; backward wall-clock
movement refills nothing; recovery from a future timestamp is fail-closed for
at most one refill window and produces an actionable retry hint; a large
forward correction restores no more than the 20-token capacity at one instant;
and `retry_after_seconds()` reports the next continuous refill without claiming
a rolling-window ceiling or spending cap.

- [ ] **Step 3: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_cost.py tests/browser_fetch_router/test_round17_replication.py -q
```

Expected: bounded `SentinelLock` is unsupported and concurrent cold construction can surface SQLite initialization failures.

- [ ] **Step 4: Implement bounded `SentinelLock`**

Add `timeout_seconds: float | None = None` to the constructor. When it is `None`, retain `flock(LOCK_EX)`. Otherwise poll `LOCK_EX | LOCK_NB` against a `time.monotonic()` deadline and raise `TimeoutError("sentinel_lock_timeout")`; always close the descriptor on failure.

- [ ] **Step 5: Implement one common cost-store initializer**

The initializer must:

1. call `ensure_private_dir(path.parent)`;
2. acquire a sibling initialization sentinel within one monotonic ten-second deadline;
3. connect with the remaining timeout;
4. execute `PRAGMA busy_timeout` before `PRAGMA journal_mode=WAL`;
5. retry only `SQLITE_BUSY` and `SQLITE_LOCKED` while budget remains;
6. create the shared schema once;
7. chmod the database to `0o600`;
8. convert timeout, storage, and logically invalid persisted-row failures to a
   static `CostStoreUnavailable`.

Constructors must call the common initializer rather than repeating `mkdir` plus `_ensure_schema`.
`TokenBucket.consume()` and `retry_after_seconds()` must translate SQLite
storage failures and non-numeric, null, non-finite, negative, or over-capacity
persisted bucket values to the same static exception while preserving
constructor parameter validation as `ValueError`.

- [ ] **Step 6: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_cost.py tests/browser_fetch_router/test_round17_replication.py tests/browser_fetch_router/test_persistence_contract.py -q
git diff --check
```

- [ ] **Step 7: Commit**

```bash
git add browser_fetch_router/paths.py browser_fetch_router/cost.py tests/browser_fetch_router/test_cost.py tests/browser_fetch_router/test_round17_replication.py
git commit -m "Harden shared cost store initialization"
```

---

### Task 5: Add the shared CLI consent boundary, mode caches, and authenticated limiter

**Files:**

- Modify: `browser_fetch_router/cli.py`
- Modify: `browser_fetch_router/read_web.py`
- Modify: `browser_fetch_router/providers/parallel.py`
- Modify: `browser_fetch_router/providers/fxtwitter.py`
- Modify: `browser_fetch_router/providers/reddit.py`
- Modify: `browser_fetch_router/schemas/v1.json`
- Modify: `tests/browser_fetch_router/test_cli_contract.py`
- Modify: `tests/browser_fetch_router/test_read_web.py`
- Modify: `tests/browser_fetch_router/test_cache.py`
- Modify: `tests/browser_fetch_router/test_browser_reliability_providers.py`

**Interfaces:**

- Add CLI: `browser-fetch-router read-web <url> --allow-jina-auth --json`.
- Add Python: `read_web(..., allow_jina_auth: bool = False, http_client_factory: Callable[[str], object] | None = None)`.
- Each provider accepts an explicit provider-scoped `http_client` keyword.
- Legacy `http_client` binds only to the classified primary provider and is never forwarded to Parallel.

- [ ] **Step 1: Add help and schema tests**

Extend `test_read_web_help_and_schema_document_public_and_paid_paths`:

```python
assert "--allow-jina-auth" in result.stdout
read_web_schema = schema_payload()["output_schema"]["commandFlags"]["read-web"]
assert read_web_schema["properties"]["--allow-jina-auth"]["default"] is False
assert "free or prepaid" in read_web_schema["properties"]["--allow-jina-auth"]["description"]
```

Assert `--allow-paid` still describes only Parallel.

- [ ] **Step 2: Add the 2x2 flag and non-Jina isolation tests**

Parameterize `allow_jina_auth` and `allow_paid` over all four combinations. For a generic URL, assert the two booleans reach only their intended policy branches. For X and Reddit, monkeypatch the credential reader and token bucket to raise if touched, then call `read_web(..., allow_jina_auth=True, no_cache=True)` and assert the normal X/Reddit provider result.

Use a state-retaining synthetic Jina client and a distinct Parallel client from
`http_client_factory(provider_id)`. Assert the clients have different identity
and Parallel receives neither Jina Authorization material nor a credential in
its context. When the factory returns the same object for `"jina-reader"` and
`"parallel"`, assert a static
`tool_setup_failed / provider_client_isolation_failed` result before the
Parallel adapter runs.

```python
class RetainingClient:
    def __init__(self):
        self.retained_headers = {}

    def get_text(self, url, *, max_bytes, extra_headers=None):
        self.retained_headers.update(extra_headers or {})
        return _Response(200, low_quality_jina_text)
```

- [ ] **Step 3: Add mode-cache and auth-order tests**

Pin these namespace constants or equivalent outputs:

```python
JINA_ANONYMOUS_CACHE_NAMESPACE = "jina-reader:anonymous:v2"
JINA_AUTHENTICATED_CACHE_NAMESPACE = "jina-reader:authenticated:v2"
JINA_PARALLEL_CACHE_NAMESPACE = "jina-reader:parallel-fallback:v2"
```

Tests must prove:

- old `cache_key("jina-reader", url)` entries miss in both new modes;
- anonymous and authenticated Jina results do not cross modes;
- a successful Parallel result uses the shared fallback namespace and Parallel TTL rather than either Jina mode namespace;
- a shared fallback hit is consulted before authenticated credential validation;
- X and Reddit still use their legacy route keys;
- an authenticated cache hit succeeds after the key becomes missing or malformed;
- the warm hit still succeeds with a corrupt/read-only cost database and does not construct `TokenBucket`;
- a missing or malformed key on a miss consumes no token and makes no request;
- below-timeout concurrent same-mode misses produce one Jina dispatch and one bucket consumption;
- an explicit simulated lock timeout may produce a duplicate but releases its descriptor cleanly.

- [ ] **Step 4: Add local limiter and recovery tests**

Assert:

```python
assert bucket_args == (
    state_dir() / "cost.db",
    "jina-reader-auth",
    20,
    60,
)
```

Local exhaustion must return:

```python
{
    "status": "rate_limited",
    "error": {
        "code": "jina_local_rate_limited",
        "retry_after_seconds": expected_retry,
        "message": static_message,
    },
}
```

Limiter storage failure must return `tool_setup_failed / jina_limiter_unavailable` and make no Jina call. Anonymous routing must never construct the bucket.

Add paired finalizer tests:

```python
assert auth_required["next_path"] == "read-web"
assert auth_required["error"]["retry_flag"] == "--allow-jina-auth"
assert login_wall["next_path"] == "interactive-browser"
```

- [ ] **Step 5: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_cache.py tests/browser_fetch_router/test_browser_reliability_providers.py -q
```

- [ ] **Step 6: Implement the consent and mode-cache flow**

Add `--allow-jina-auth` to argparse and pass it unchanged to `read_web`.

For the Jina route only:

```text
mode cache → shared fallback cache → attempt mode lock → recheck both
→ if authenticated: retrieve/validate key → resolve/signature-preflight Jina client
  and retain the exact bound call → initialize/consume bucket
→ call fetch_jina with the explicit credential and prepared bound call
→ shape/write a Jina result to the mode namespace, or a successful Parallel
  result to the shared fallback namespace
→ release acquired mode lock
```

This slice establishes the shared fallback namespace. Task 6 adds the dedicated
cross-mode fallback lock and holds that lock through publication.

Resolve provider clients with this deterministic rule:

1. `http_client_factory`, when supplied, resolves each provider ID;
2. otherwise `http_client` is used only for the classified primary provider;
3. providers not covered by either seam construct their own default client.

The factory and resolved clients remain routing locals. The `ctx` passed to
providers may contain `allow_jina_auth`, `allow_paid`, session/agent metadata,
and side-effect policy; it may not contain a client, credential, Authorization
header, or secret-derived value. Before fallback, reject identical explicitly
resolved Jina and Parallel client objects with the static isolation error.

Mode-lock timeout follows the documented best-effort policy and proceeds after
the post-attempt cache recheck. `release()` only closes or unlocks the caller's
own descriptor; it cannot release another process's lock.

- [ ] **Step 7: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_cache.py tests/browser_fetch_router/test_browser_reliability_providers.py -q
git diff --check
```

- [ ] **Step 8: Commit**

```bash
git add browser_fetch_router/cli.py browser_fetch_router/read_web.py browser_fetch_router/providers/parallel.py browser_fetch_router/providers/fxtwitter.py browser_fetch_router/providers/reddit.py browser_fetch_router/schemas/v1.json tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_cache.py tests/browser_fetch_router/test_browser_reliability_providers.py
git commit -m "Add explicit Jina authentication routing"
```

---

### Task 6: Deduplicate Parallel fallback across Jina modes

**Files:**

- Modify: `browser_fetch_router/read_web.py`
- Modify: `tests/browser_fetch_router/test_read_web.py`
- Modify: `tests/browser_fetch_router/test_browser_reliability_providers.py`

**Interfaces:**

- Adds one shared fallback lock keyed by normalized URL.
- Preserves the Task 5 provider-scoped client boundary.

- [ ] **Step 1: Add shared-fallback cache tests**

Seed and assert the shared cache contract:

```python
shared_key = cache_key(
    "jina-reader:parallel-fallback:v2",
    normalize_and_validate_url("https://example.com/article"),
)
```

Tests must prove:

- a successful Parallel fallback writes the shaped envelope under `shared_key` with the Parallel TTL;
- both Jina modes reuse it;
- reuse works without `--allow-paid`;
- the returned envelope reports `provider == "parallel"` and `evidence.cached is True`;
- no new Jina or Parallel request occurs on the hit;
- `--no-cache` bypasses shared reads, writes, locks, and reuse.

- [ ] **Step 2: Add concurrent shared-lock tests**

Use two threads or processes, one anonymous and one authenticated, both with `allow_paid=True` and the same URL. Block the first synthetic Parallel call long enough for the second to wait below the lock deadline. Assert exactly one Parallel call and that the waiter cannot observe a miss after the first call returns.

Instrument `CacheStore.write` and `InflightLock.release` and assert the successful shared cache write event occurs before the shared lock release event.

Add an explicit above-timeout test that documents possible duplicate paid dispatch without claiming exactly-once behavior.

- [ ] **Step 3: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_browser_reliability_providers.py -q
```

- [ ] **Step 4: Hold the shared lock through cache publication**

For an eligible `insufficient_content` result:

1. require `allow_paid` before a new paid call;
2. attempt the shared lock and record acquisition;
3. recheck the shared cache;
4. resolve a distinct Parallel client;
5. dispatch Parallel;
6. shape a successful envelope;
7. write it to the shared namespace with Parallel TTL;
8. warn on a failed cache write;
9. release the shared lock.

Never route auth, access/quota, local-limit, or upstream-429 outcomes to Parallel.

- [ ] **Step 5: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_browser_reliability_providers.py tests/browser_fetch_router/test_cache.py -q
git diff --check
```

- [ ] **Step 6: Commit**

```bash
git add browser_fetch_router/read_web.py tests/browser_fetch_router/test_read_web.py tests/browser_fetch_router/test_browser_reliability_providers.py
git commit -m "Deduplicate cross-mode Parallel fallback"
```

---

### Task 7: Strip sensitive headers on every origin change

**Files:**

- Modify: `browser_fetch_router/http_client.py`
- Modify: `tests/browser_fetch_router/test_http_client.py`

**Interfaces:**

- Adds internal normalized origin helper: `(scheme, hostname, effective_port)`.
- Preserves current URL-safety and redirect-method behavior.

- [ ] **Step 1: Add redirect-chain tests**

Add tests for:

- `https://a.example -> https://b.example`;
- `https://a.example -> http://a.example` with the existing explicit downgrade override;
- `https://a.example:8443 -> https://a.example:443` using a test path that permits both ports;
- `A -> B -> A`.

For each origin change, capture raw outbound requests and assert
`Authorization`, `Proxy-Authorization`, `Cookie`, and every current
provider-key header (`X-API-Key`, `X-Browser-Use-API-Key`, and `Api-Key`)
disappear before the changed-origin hop. In `A -> B -> A`, assert they remain
absent on the return hop.

- [ ] **Step 2: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_http_client.py -q
```

Expected: host changes pass today, while same-host scheme/port changes retain headers.

- [ ] **Step 3: Implement previous-hop origin comparison**

Add:

```python
def _origin_tuple(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    effective_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme.lower(), (parsed.hostname or "").lower(), effective_port
```

Compare `_origin_tuple(current)` to `_origin_tuple(new_url)` on every hop. Once sensitive headers are stripped, never reconstruct them from the original request.

- [ ] **Step 4: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_http_client.py tests/browser_fetch_router/test_http_transport_contract.py -q
git diff --check
```

- [ ] **Step 5: Commit**

```bash
git add browser_fetch_router/http_client.py tests/browser_fetch_router/test_http_client.py
git commit -m "Contain credentials across redirects"
```

---

### Task 8: Make audit redaction bounded, multi-view, and fail-closed

**Files:**

- Modify: `browser_fetch_router/audit.py`
- Modify: `tests/browser_fetch_router/test_audit.py`
- Modify: `tests/browser_fetch_router/test_round17_replication.py`
- Modify: `tests/browser_fetch_router/test_cli_contract.py`

**Interfaces:**

- Adds internal decoded-view detector with an eight-pass work budget.
- Returns only original/re-encoded or redacted text; decoded scan views are never emitted.

- [ ] **Step 1: Expand the synthetic corpus**

Use a valid-shaped token containing RFC 6750 punctuation:

```python
token = "jina_" + "Ab9-._~+/" * 3 + "==="
```

Parameterize:

- plaintext;
- partially, fully, and mixed percent encoding;
- one, two, and three encoding layers;
- eight layers;
- nine layers to exhaust the budget;
- path-segment and `/` delimiter spanning;
- query key and value;
- parameter and non-parameter fragment;
- URL userinfo;
- free-form task text.

For every case assert the complete token and complete `Authorization: Bearer <token>` string are absent. For nine-layer input, assert the whole audited field becomes `[redacted]`.

- [ ] **Step 2: Add output-channel regressions**

Drive synthetic request-bearing exceptions, warnings, result evidence, CLI stdout, CLI stderr, and `audit.jsonl`. Assert none contains:

```python
for forbidden in (token, f"Authorization: Bearer {token}"):
    assert forbidden not in stdout
    assert forbidden not in stderr
    assert forbidden not in audit_text
    assert forbidden not in json.dumps(payload)
```

- [ ] **Step 3: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_audit.py tests/browser_fetch_router/test_round17_replication.py tests/browser_fetch_router/test_cli_contract.py -q
```

- [ ] **Step 4: Implement a redaction superset**

Widen the Jina detector so it covers every accepted RFC 6750 character, every accepted length, and longer credential-like values. Do not use the validator's 256-character maximum as a redaction escape.

Implement:

```python
def _decoded_views(value: str, *, max_passes: int = 8) -> tuple[list[str], bool]:
    views = [value]
    current = value
    for _ in range(max_passes):
        decoded = unquote(current)
        if decoded == current:
            return views, False
        views.append(decoded)
        current = decoded
    return views, unquote(current) != current
```

The boolean means decoding could still progress and therefore requires whole-field redaction.

- [ ] **Step 5: Apply whole-input and component scans**

For free-form text, scan every view; preserve non-secret text only when the match maps safely to the original representation, otherwise redact the whole field.

For URLs:

1. scan the whole original value across all views, including scheme/netloc/userinfo/path/query/fragment;
2. scan path segments, query keys/values, and both fragment shapes;
3. replace an affected component with `[redacted]`;
4. if a whole-input match cannot be wholly assigned to one raw component, redact the whole URL;
5. reassemble safely;
6. run the same multi-view detector over the reassembled value;
7. redact the whole result if the final scan matches or exhausts its budget.

- [ ] **Step 6: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_audit.py tests/browser_fetch_router/test_round17_replication.py tests/browser_fetch_router/test_cli_contract.py -q
git diff --check
```

- [ ] **Step 7: Commit**

```bash
git add browser_fetch_router/audit.py tests/browser_fetch_router/test_audit.py tests/browser_fetch_router/test_round17_replication.py tests/browser_fetch_router/test_cli_contract.py
git commit -m "Harden Jina credential redaction"
```

---

### Task 9: Make doctor truthful and global-install verification non-tautological

**Files:**

- Modify: `browser_fetch_router/doctor.py`
- Modify: `browser_fetch_router/cli.py`
- Modify: `browser_fetch_router/schemas/v1.json`
- Modify: `tests/browser_fetch_router/test_doctor.py`
- Modify: `tests/browser_fetch_router/test_cli_contract.py`

**Interfaces:**

- Add: `doctor --global-install --global-shim /absolute/path`.
- Change: local Jina state is `missing | malformed | configured`.
- Add: `authenticated_opt_in_required: true`.

- [ ] **Step 1: Rewrite doctor credential-state tests**

Expected evidence:

```python
{
    "credential_state": "configured",
    "authenticated_opt_in_required": True,
}
```

Use `missing`, `malformed`, and `configured`; never `anonymous` or `authenticated` as a credential state. Assert doctor performs no network request and emits no key, key length, substring, hash, or secret reference.

- [ ] **Step 2: Add explicit global-shim capability tests**

Extend the fake-shim harness to prove:

- a new candidate detects a target schema lacking `read-web.--allow-jina-auth`;
- the target is still detected when the candidate directory is first on `PATH`;
- evidence reports candidate verifier identity, target executable identity, and package roots;
- target `read-web --help` must include `--allow-jina-auth`;
- an explicit relative `--global-shim` is rejected as usage error;
- an explicit target resolving to the candidate itself returns `tool_setup_failed / global_install_self_verification`;
- a distinct old target returns `tool_setup_failed / stale_global_install`.

- [ ] **Step 3: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_doctor.py tests/browser_fetch_router/test_cli_contract.py -q
```

- [ ] **Step 4: Implement truthful evidence and explicit targeting**

Use:

```python
def run_doctor(
    *,
    global_install: bool = False,
    global_shim: str | None = None,
) -> dict[str, object]:
```

and:

```python
def verify_global_install(
    command: str = "browser-fetch-router",
    *,
    global_shim: str | None = None,
) -> dict[str, Any]:
```

Resolve an explicit target only from its absolute path. Extend `_global_schema_contract` with:

```python
"read-web.--allow-jina-auth": read_web_default_for("--allow-jina-auth")
```

The expected value is `False`; an old schema produces `None` and therefore mismatches. Check the target's `read-web --help` independently.

Report installation roots without exposing environment credentials. Reject identical resolved executable identity or identical reported package root as self-verification.

- [ ] **Step 5: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_doctor.py tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_acceptance_contract.py -q
git diff --check
```

- [ ] **Step 6: Commit**

```bash
git add browser_fetch_router/doctor.py browser_fetch_router/cli.py browser_fetch_router/schemas/v1.json tests/browser_fetch_router/test_doctor.py tests/browser_fetch_router/test_cli_contract.py
git commit -m "Make Jina diagnostics truthful"
```

---

### Task 10: Synchronize docs and every thin agent adapter

**Files:**

- Modify: `README.md`
- Modify: `docs/browser-fetch-router-read-web-contract.md`
- Modify: `docs/browser-fetch-router-install-agent-contract.md`
- Modify: `browser_fetch_router/install_agent.py`
- Modify: `browser_fetch_router/adapters/claude/SKILL.md`
- Modify: `browser_fetch_router/adapters/codex/SKILL.md`
- Modify: `browser_fetch_router/adapters/gemini/SKILL.md`
- Modify: `browser_fetch_router/adapters/kimi/SKILL.md`
- Modify: `browser_fetch_router/adapters/opencode/SKILL.md`
- Modify: `browser_fetch_router/adapters/pi/SKILL.md`
- Modify: `tests/browser_fetch_router/test_install_agent.py`
- Modify: `tests/browser_fetch_router/test_cli_contract.py`

**Interfaces:**

- Every adapter documents the same two commands.
- No adapter implements provider logic or reads `JINA_API_KEY`.

- [ ] **Step 1: Add parity tests before editing prose**

Add a single table-driven test over README, the read-web contract, this
implementation plan, `_default_adapter_text`, and all six packaged adapters.
Assert every surface contains:

```text
browser-fetch-router read-web <url> --json
browser-fetch-router read-web <url> --allow-jina-auth --json
```

Also assert each surface states:

- default is anonymous;
- authenticated Jina may consume free or prepaid account tokens;
- `--allow-paid` controls only a new Parallel fallback;
- adapters must not read or embed the credential.

Add negative assertions for the superseded phrases:

```python
runtime_text = "\n".join(
    [readme_text, read_web_contract_text, generated_adapter_text, *adapter_texts]
)
for forbidden in (
    "sends it automatically",
    "automatically sends it",
    "configured keys are used automatically",
):
    assert forbidden not in runtime_text
```

- [ ] **Step 2: Verify RED**

```bash
python3 -m pytest tests/browser_fetch_router/test_install_agent.py tests/browser_fetch_router/test_cli_contract.py -q
```

- [ ] **Step 3: Update the operator contract**

Document:

- ambient key presence alone never authorizes use;
- anonymous `401` recovery is `--allow-jina-auth`;
- local state means missing/malformed/configured, not remotely authenticated;
- current Jina prose mentions a 65-character shape, but local validation intentionally uses the forward-compatible 20–256 RFC 6750 contract;
- `401`, combined access-or-quota `403`, upstream `429`, and local limiting are distinct;
- mode-separated Jina caches and shared cached Parallel fallback;
- cached Parallel content may be reused without a new paid opt-in because no new request occurs;
- `doctor --global-install --global-shim <captured-absolute-path> --json` must be run by the candidate verifier.

- [ ] **Step 4: Update generated and packaged adapters**

Keep all adapter text agent-neutral. Add only shared CLI usage and the consent distinction. Do not add an adapter-side conditional, environment read, or provider implementation.

- [ ] **Step 5: Verify GREEN**

```bash
python3 -m pytest tests/browser_fetch_router/test_install_agent.py tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_acceptance_contract.py -q
rg -n "sends it automatically|automatically sends it|configured keys are used automatically" \
  README.md \
  docs/browser-fetch-router-read-web-contract.md \
  docs/browser-fetch-router-install-agent-contract.md \
  browser_fetch_router/install_agent.py \
  browser_fetch_router/adapters
git diff --check
```

Expected: tests pass and the final `rg` prints no matches.

- [ ] **Step 6: Commit**

```bash
git add README.md docs/browser-fetch-router-read-web-contract.md docs/browser-fetch-router-install-agent-contract.md browser_fetch_router/install_agent.py browser_fetch_router/adapters tests/browser_fetch_router/test_install_agent.py tests/browser_fetch_router/test_cli_contract.py
git commit -m "Document explicit Jina authentication"
```

---

### Task 11: Synchronize the tested registry and refresh the generic loader

**State changes outside the repositories:**

- Source: `../agent-config/lib/key_registry.sh`
- Runtime mirror: `${HOME}/.claude/lib/key_registry.sh`
- Generated owner-only cache: `${HOME}/.cache/op/env.json`

**Safety rule:** do not print, inspect, hash, measure, or serialize the credential. Stop if the runtime mirror contains unrelated manual drift.

- [ ] **Step 1: Install and verify the default-anonymous router first**

Install the tested router build, then verify:

```bash
python3 -m pip install .
browser-fetch-router read-web --help
browser-fetch-router schema --json
```

Expected: help includes `--allow-jina-auth`; schema reports its default as `false`.

- [ ] **Step 2: Compare the runtime registry without resolving secrets**

Run:

```bash
diff -u \
  "${HOME}/.claude/lib/key_registry.sh" \
  ../agent-config/lib/key_registry.sh
```

If differences are limited to the tested repository source, synchronize the
complete canonical file with owner-only permissions:

```bash
install -m 600 \
  ../agent-config/lib/key_registry.sh \
  "${HOME}/.claude/lib/key_registry.sh"
```

If unrelated runtime changes exist, stop and reconcile them instead of
overwriting.

- [ ] **Step 3: Run the existing generic loader**

Run:

```bash
load-env
```

Do not add a Jina-specific branch to `load_env.py`. A loader failure must leave the previous atomic cache intact.

- [ ] **Step 4: Verify presence only**

Open a fresh shell that applies the generated cache and run a boolean-only assertion:

```bash
zsh -lc '[[ -n ${JINA_API_KEY+x} && -n "$JINA_API_KEY" ]]'
```

Expected: exit code `0` and no output. Do not run `env`, `printenv`, `set`, `echo`, length checks, hashes, or substring checks.

---

### Task 12: Run full verification, one authorized smoke test, and synchronize both PRs

**Files/state:**

- Router branch and draft PR #68.
- Agent-config branch and draft PR #887.
- No new production code unless a verification failure is first reproduced by a focused test.

- [ ] **Step 1: Run the complete router suite**

```bash
python3 -m pytest tests/browser_fetch_router
```

Expected: all tests pass with no real key required.

- [ ] **Step 2: Run the complete companion checks**

From `../agent-config`:

```bash
python3 -m pytest lib/tests/test_key_registry.py lib/tests/test_runtime_config_files.py -q
```

Expected: registry, aggregate mapping, and exact-literal inventory all pass.

- [ ] **Step 3: Verify package installation outside the checkout**

Capture the existing external shim before constructing the candidate environment:

```bash
external_bfr_shim="$(command -v browser-fetch-router)"
bfr_verify_dir="$(mktemp -d)"
python3 -m venv "$bfr_verify_dir/venv"
"$bfr_verify_dir/venv/bin/python" -m pip install .
"$bfr_verify_dir/venv/bin/browser-fetch-router" --help
"$bfr_verify_dir/venv/bin/browser-fetch-router" read-web --help
```

Expected: installation succeeds and candidate help exposes the explicit flag.

- [ ] **Step 4: Verify the external shim from the candidate**

```bash
"$bfr_verify_dir/venv/bin/python" -m browser_fetch_router doctor \
  --global-install \
  --global-shim "$external_bfr_shim" \
  --json
```

Expected after installing the reviewed candidate globally: status `ok`, distinct verifier/target identities, and `read-web.--allow-jina-auth == false` in compared defaults. Before global reinstall, `stale_global_install` is the correct result.

- [ ] **Step 5: Run one authenticated Jina smoke test**

Only after all local checks pass and the fresh shell has loaded the registry:

```bash
browser-fetch-router read-web https://example.com \
  --allow-jina-auth \
  --no-cache \
  --json
```

Expected: a structured Jina result. Do not enable `--allow-paid`; do not print request headers; do not add debug output; do not report key length, hash, prefix check details, or any credential substring.

- [ ] **Step 6: Inspect final repository state**

In each repository:

```bash
git status --short
git diff --check
git log --oneline --decorate -12
```

Expected: only intentional branch commits and no unstaged generated secret/cache files.

- [ ] **Step 7: Synchronize PR descriptions before ready-for-review**

PR #68 must say:

- default anonymous;
- `--allow-jina-auth` is per-invocation consent;
- `--allow-paid` remains Parallel-only;
- cache, limiter, redirect, redaction, diagnostics, and client-isolation hardening are included;
- no real credential is stored in the router.
- rollout and reverse-rollback ordering are explicit.

PR #887 must say:

- the mapping is generic and agent-neutral;
- the Development-vault reference is resolved by the existing loader;
- both literal-inventory surfaces were updated;
- router capability must roll out before registry enablement.
- rollback disables registry exposure and refreshes inherited environments before any unverified router downgrade.

- [ ] **Step 8: Request final code review**

Request an adversarial code review against the approved design and the full `main..HEAD` diffs in both repositories. Require reviewers to distinguish design compliance, implementation defects, test gaps, and unrelated pre-existing issues. Do not merge until both repositories' checks are green.
