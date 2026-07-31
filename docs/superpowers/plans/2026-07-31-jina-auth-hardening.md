# Jina Authentication and Read-Web Hardening Implementation Plan

> **For implementation:** Follow the test-driven-development workflow and
> execute each task in order. Do not expose the real Jina credential in output,
> fixtures, logs, diffs, or commits.

**Goal:** Load `JINA_API_KEY` from the Development-vault registry, use it for
Jina Reader requests, and make authentication, rate-limit, diagnostics, and
redaction behavior explicit.

**Architecture:** The sibling `agent-config` registry remains the only
1Password mapping source. Its existing generic loader resolves the registry and
needs no provider branch. Inside browser-fetch-router, the shared environment
allowlist owns credential validation, the Jina adapter owns request
authentication and HTTP classification, `doctor` reports local configuration,
and the audit module owns secret redaction.

**Tech stack:** Python 3.11+, pytest, Bash registry, 1Password CLI, JSON CLI
contracts.

---

### Task 1: Register the Development-vault Jina credential

**Files:**

- Modify: `/Users/spson/Projects/Claude/agent-config/lib/tests/test_key_registry.py`
- Modify: `/Users/spson/Projects/Claude/agent-config/lib/key_registry.sh`
- Do not modify: `/Users/spson/Projects/Claude/agent-config/lib/load_env.py`

**Step 1: Write the failing registry test**

Add this exact portable-provider mapping:

```python
"JINA_API_KEY": "op://Development/jina-api/api-key",
```

The hyphenated field name deliberately matches the existing 1Password item.

**Step 2: Verify RED**

Run:

```bash
python3 -m pytest lib/tests/test_key_registry.py::TestPortableAiProviderKeys -q
```

Expected: failure because `JINA_API_KEY` is not registered.

**Step 3: Implement the registry entry**

Add beside the other browser/fetch providers:

```bash
"JINA_API_KEY=ai:op://${__CLAUDE_KEYREG_VAULT_NAME}/jina-api/api-key"
```

Do not add Jina-specific parsing or resolution to `load_env.py`.

**Step 4: Verify GREEN**

Run the targeted test again, followed by:

```bash
python3 -m pytest lib/tests/test_key_registry.py -q
```

Expected: all registry tests pass and the effective default-loader reference is
`op://Development/jina-api/api-key`.

### Task 2: Add a shared, observable credential state

**Files:**

- Create: `tests/browser_fetch_router/test_env_allowlist.py`
- Modify: `browser_fetch_router/env_allowlist.py`

**Step 1: Write failing tests**

Cover:

- `JINA_API_KEY` is in `KNOWN_PROVIDER_KEYS`;
- an absent variable is `missing`;
- an empty variable is `malformed`;
- non-ASCII or non-printable content is `malformed`;
- printable ASCII content is `configured`;
- `provider_credential` still returns only configured values and preserves
  once-per-process malformed warnings.

Use synthetic values only.

**Step 2: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_env_allowlist.py -q
```

Expected: failure because the key and state helper do not exist.

**Step 3: Implement the smallest shared helper**

Add `JINA_API_KEY` to `KNOWN_PROVIDER_KEYS`. Extract a side-effect-free
credential-state helper used by both `provider_credential` and `doctor`.
Preserve the existing printable-ASCII header-safety rule and warning
deduplication.

**Step 4: Verify GREEN**

Run the new tests plus the existing malformed-warning regression tests:

```bash
python3 -m pytest tests/browser_fetch_router/test_env_allowlist.py tests/browser_fetch_router/test_round5_replication.py -q
```

### Task 3: Authenticate and classify Jina Reader requests

**Files:**

- Modify: `tests/browser_fetch_router/test_browser_reliability_providers.py`
- Modify: `browser_fetch_router/providers/jina.py`

**Step 1: Make the test client observe optional headers**

Update `_TextClient.get_text` to accept `extra_headers` and record request
metadata without logging it.

**Step 2: Write failing provider tests**

Cover:

- absent `JINA_API_KEY` sends no Authorization header;
- configured synthetic key sends `Authorization: Bearer <synthetic>`;
- malformed configuration performs no request and returns
  `quota_or_key_missing` / `jina_key_malformed`;
- 401 and 403 return `quota_or_key_missing` / `jina_auth_failed`;
- 429 returns `rate_limited` / `jina_rate_limited`;
- 503 remains `provider_unavailable`;
- no error or evidence field contains the synthetic key.

**Step 3: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_browser_reliability_providers.py -q
```

Expected: the new credential and classification assertions fail.

**Step 4: Implement authentication**

Read `JINA_API_KEY` only through the shared helper. Pass an Authorization header
to `SafeHttpClient.get_text` only when configured. Preserve SafetyError
propagation and the transport's cross-host Authorization stripping.

**Step 5: Implement structured status mapping**

Use static, actionable error text that cannot echo response bodies or headers.
Do not retry authenticated failures anonymously.

**Step 6: Verify GREEN**

Run the provider test file and the HTTP transport contract:

```bash
python3 -m pytest tests/browser_fetch_router/test_browser_reliability_providers.py tests/browser_fetch_router/test_http_transport_contract.py -q
```

### Task 4: Report Jina configuration in doctor

**Files:**

- Create: `tests/browser_fetch_router/test_doctor.py`
- Modify: `browser_fetch_router/doctor.py`

**Step 1: Write failing diagnostic tests**

With a temporary HOME, assert:

- absent key reports `anonymous`;
- configured synthetic key reports `authenticated`;
- empty or unsafe key reports `malformed`;
- serialized doctor evidence never contains the synthetic credential.

**Step 2: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_doctor.py -q
```

**Step 3: Add offline provider evidence**

Add a stable `providers.jina-reader.credential_state` entry to doctor evidence
using the side-effect-free shared state helper. Do not issue a network request
and do not include key length, prefix, value, or secret reference.

**Step 4: Verify GREEN**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_doctor.py tests/browser_fetch_router/test_cli_contract.py tests/browser_fetch_router/test_acceptance_contract.py -q
```

### Task 5: Redact Jina credential formats

**Files:**

- Modify: `tests/browser_fetch_router/test_round17_replication.py`
- Modify: `tests/browser_fetch_router/test_audit.py`
- Modify: `browser_fetch_router/audit.py`

**Step 1: Add synthetic failing fixtures**

Add a synthetic `jina_` token to `MODERN_SECRET_TOKENS` and a direct
free-text/URL regression test. Assert the complete token is absent and
`[redacted]` is present.

**Step 2: Verify RED**

Run:

```bash
python3 -m pytest tests/browser_fetch_router/test_audit.py tests/browser_fetch_router/test_round17_replication.py -q
```

**Step 3: Add the narrow redaction rule**

Extend `SECRET_TEXT_PATTERNS` with the documented Jina prefix and a conservative
minimum body length. Keep the existing Bearer rule as defense in depth.

**Step 4: Verify GREEN**

Run the same two files and confirm every modern-token fixture passes.

### Task 6: Document authenticated Reader behavior

**Files:**

- Modify: `README.md`
- Modify: `docs/browser-fetch-router-read-web-contract.md`

Document:

- anonymous Reader remains supported when `JINA_API_KEY` is absent;
- configured keys are used automatically and consume free/prepaid Jina tokens;
- `--allow-paid` still gates only the Parallel fallback;
- 401/403/429 have structured statuses;
- `doctor --json` reports only local credential state.

Do not include a real key or 1Password secret value.

### Task 7: Synchronize the runtime registry and refresh load-env

**Files/state:**

- Source:
  `/Users/spson/Projects/Claude/agent-config/lib/key_registry.sh`
- Runtime mirror: `/Users/spson/.claude/lib/key_registry.sh`
- Credential cache managed by the existing `load-env` workflow

**Step 1: Confirm source tests and inspect the exact target**

Use `cmp`/metadata checks before copying. Do not print either registry's
resolved secret values.

**Step 2: Synchronize the tested source**

Copy the canonical registry to the runtime mirror without changing
`load_env.py`.

**Step 3: Run load-env**

Invoke the existing loader. The loader's registry adapter selects
`Development` by default.

**Step 4: Verify presence only**

Use the existing credential-cache interface or a boolean JSON query to assert
that `JINA_API_KEY` exists. Never print the value, a substring, or its length.

If the 1Password desktop CLI connection is unavailable, stop this live step
without altering the previous cache and report it as incomplete; continue with
all synthetic repository verification.

### Task 8: Full verification and live smoke test

**Step 1: Run all repository tests**

```bash
python3 -m pytest tests/browser_fetch_router
```

**Step 2: Run registry tests**

```bash
python3 -m pytest lib/tests/test_key_registry.py
```

Run from the `agent-config` repository.

**Step 3: Verify installability outside the repository**

Create a temporary virtual environment, install the current repository with
`pip install .`, change to a temporary directory, and run:

```bash
browser-fetch-router --help
browser-fetch-router doctor --json
```

**Step 4: Run one authenticated smoke test**

After `load-env` succeeds, invoke a no-cache public Reader request with the
loaded environment. Assert only the command status, route, and provider.
Do not print headers, environment values, or cache contents.

**Step 5: Inspect final changes**

Run `git diff --check`, inspect both repositories' status, and verify no secret
or unrelated user change is present in the diff.
