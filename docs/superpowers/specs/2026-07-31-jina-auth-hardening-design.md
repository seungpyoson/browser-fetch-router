# Jina Authentication and Read-Web Hardening Design

**Date:** 2026-07-31

**Status:** Approved, amended after adversarial review

**Issue:** [#67 — Jina route fails with HTTP 401](https://github.com/seungpyoson/browser-fetch-router/issues/67)

## Problem

The generic `read-web` route historically sent Jina Reader requests without
credentials and treated every non-success response as a generic provider
outage. When anonymous Reader access returned `401`, the router could neither
explain the failure nor use the Jina credential already available through the
shared 1Password pipeline.

The first implementation corrected the missing Authorization header, but an
adversarial review found that it used any ambient `JINA_API_KEY`
automatically. Authenticated Jina calls consume the account's free or prepaid
token balance, so merely launching an agent with the variable present must not
authorize its use.

The same review found independent containment and compatibility gaps:

- weak local validation could label arbitrary strings as configured keys;
- percent-encoded Jina keys could survive audit redaction;
- Authorization could survive an HTTPS-to-HTTP redirect on the same host when
  the explicit downgrade override was enabled;
- an older global installation could pass the existing schema comparison;
- anonymous requests always passed a new keyword to injected HTTP clients,
  breaking compatible test and integration doubles;
- the sibling `agent-config` PR did not update its literal inventory, causing
  CI to fail.

## Design Decision

`browser-fetch-router` is one shared plugin used by Claude, Codex, Gemini,
OpenCode, Pi, Kimi, and other coding agents. Provider policy therefore belongs
in the shared CLI, not in a Claude-specific launcher, hook, skill, or credential
broker.

Every adapter will use the same contract:

```text
browser-fetch-router read-web <url> --json
browser-fetch-router read-web <url> --allow-jina-auth --json
```

The first command is anonymous. The second explicitly permits authenticated
Jina for that invocation.

The following alternatives are rejected:

- **Automatic use when the variable exists:** ambient configuration is not
  spending consent.
- **Reuse `--allow-paid`:** that flag already has a narrow contract for the
  paid Parallel fallback; overloading it would couple unrelated providers.
- **Claude-only credential injection:** it would make one adapter behave
  differently and violate the repository rule that adapters stay thin.

## Goals

- Resolve `JINA_API_KEY` through the existing registry and canonical
  `load-env` pipeline without a provider-specific loader.
- Keep anonymous Jina as the default for every coding agent.
- Require `--allow-jina-auth` before reading or sending the credential.
- Reject missing or structurally malformed credentials before an authenticated
  network request.
- Bound bursts of authenticated requests with the existing process-shared
  Jina token bucket.
- Classify authentication and upstream rate-limit failures accurately.
- Prevent credentials from surviving redirects, audits, diagnostics, or error
  evidence.
- Detect stale global installations that lack the new opt-in contract.
- Preserve compatible anonymous HTTP-client integrations.

## Non-goals

- Changing Jina account billing, auto-top-up, or token limits.
- Claiming that a CLI flag isolates an environment variable from the parent
  coding agent. Any process that inherits a secret can read it; true
  cross-agent credential isolation requires a separate shared launcher or
  operating-system sandbox project.
- Adding a Jina-specific 1Password resolution path to the router.
- Validating the key over the network during `doctor`.
- Changing the routing order for X, Reddit, or interactive-browser providers.
- Adding a direct origin-fetch fallback.

## Cross-Agent Credential Loading

The canonical registry remains `lib/key_registry.sh` in the sibling
`agent-config` repository. Jina stays beside the existing portable web and AI
provider credentials:

```text
JINA_API_KEY=ai:op://${__CLAUDE_KEYREG_VAULT_NAME}/jina-api/api-key
```

The effective Development-vault reference is
`op://Development/jina-api/api-key`. The item is `jina-api`; its field label is
the literal hyphenated `api-key`.

`load_env.py` needs no Jina-specific code. It already enumerates the registry,
resolves all references in one atomic `op run`, validates the candidate cache,
and installs it without printing secret values. Coding-agent adapters likewise
need no secret-loading logic; they inherit documented environment variables
and invoke the shared CLI.

The sibling repository's registry tests and approved literal inventory must
both include the exact mapping. Verification may inspect only presence and
classification, never the key value, a substring, or its length.

## Credential-Use Policy

`read-web` gains `--allow-jina-auth`, defaulting to false.

When the flag is absent:

- the fetch path does not retrieve or validate `JINA_API_KEY`;
- it sends no Authorization header;
- a configured or malformed ambient value does not alter the request;
- a Jina `401` or `403` explains that anonymous access was rejected and
  suggests configuring a key and retrying with `--allow-jina-auth`.

When the flag is present:

- on an authenticated-mode cache miss, an absent key returns
  `jina_key_missing` before the network;
- on an authenticated-mode cache miss, a malformed key returns
  `jina_key_malformed` before the network;
- a configured key is sent as `Authorization: Bearer <credential>`;
- an authenticated `401` or `403` returns `jina_auth_failed`;
- the request is subject to the process-shared `jina-reader` token bucket,
  conservatively limited to 20 network requests per 60 seconds.

`--allow-paid` remains exclusively responsible for Parallel fallback. The CLI
help, schema, README, and every generated adapter describe this distinction and
warn that authenticated Jina may consume free or prepaid account tokens.

Anonymous and authenticated Jina cache keys are partitioned by auth mode. This
prevents an anonymous cache entry from silently satisfying an invocation whose
operator explicitly requested authenticated limits, and prevents an
authenticated result from defining anonymous-mode behavior. Cache keys never
contain the credential or a credential fingerprint.

## Credential Validation

The shared credential boundary performs provider-specific offline validation
for `JINA_API_KEY`:

- exact length: 65 characters;
- required prefix: `jina_`;
- ASCII, printable, and free of whitespace or HTTP header control characters.

The suffix is not restricted to an undocumented character class. This avoids
rejecting future valid keys while enforcing the stable shape documented by
Jina and the requirements of an HTTP Authorization header.

The state vocabulary remains:

- `missing`;
- `malformed`;
- `configured`.

`configured` means only that the local value has the documented shape. It does
not claim that Jina accepted it.

## Routing, Rate Limiting, and Provider Behavior

`cli.py` passes `allow_jina_auth` to `read_web.py`. The routing layer owns the
opt-in, cache partition, and process-shared rate-limit decision; the Jina
adapter owns request construction and response classification.

The local token bucket is consumed only for an authenticated Jina network
request, after cache lookup and immediately before provider dispatch. Local
exhaustion returns `rate_limited` with a retry hint and does not contact Jina.
This is a burst guard, not a dollar or token-balance guarantee.

The Jina adapter calls the legacy anonymous client shape:

```text
client.get_text(url, max_bytes=...)
```

It adds `extra_headers` only for authenticated requests. This preserves
anonymous compatibility with injected clients that predate optional headers.

Provider response classification:

- `200`–`299`: return Reader content;
- `401` or `403`: return the mode-appropriate structured authentication error;
- `429`: return `rate_limited`;
- `404`: return `private_or_deleted`;
- other `400`–`599`: return `provider_unavailable`;
- transport and safety failures: retain their structured mappings.

No result, exception, warning, or evidence may include the credential or the
complete Authorization header.

## Redirect Containment

Authorization and Cookie headers are origin-bound. `SafeHttpClient` compares
the full normalized origin tuple:

```text
(scheme, hostname, effective_port)
```

It strips both headers before following any redirect whose tuple differs. This
includes host changes, port changes, and an HTTPS-to-HTTP downgrade on the same
host. The existing URL-safety policy still blocks downgrades by default; the
header rule remains necessary when an operator explicitly enables the
downgrade override.

## Audit Redaction

Audit sanitization applies the secret patterns to decoded URL components as
well as the original text:

- path;
- query keys and values;
- fragment keys and values or a non-parameter fragment.

Components are safely re-encoded after redaction, followed by a final
secret-pattern pass. A percent-encoded `jina_` prefix must therefore never be
decoded into plaintext and written to `audit.jsonl`. Tests use synthetic
65-character fixtures only.

## Diagnostics and Global Installation

`doctor --json` reports:

- `anonymous` when no key is present;
- `configured` when the local value has the documented shape;
- `malformed` otherwise;
- `authenticated_opt_in_required: true`.

It never reports `authenticated` based only on local syntax and never performs
a network request.

The public schema includes the `--allow-jina-auth` property with a false
default. The global-install contract compares that capability. An older
installation lacking the property is reported as `stale_global_install` even
if it has the same broad v1 schema version and command list.

## Test Strategy

Implementation follows red-green-refactor. Regression tests cover:

1. exact Development-vault registry mapping and literal-inventory parity;
2. anonymous mode ignoring ambient valid and malformed values;
3. authenticated opt-in with missing, malformed, and valid synthetic keys;
4. separate anonymous and authenticated cache behavior;
5. the process-shared authenticated Jina rate limit;
6. mode-specific `401`/`403` handling and upstream `429`;
7. anonymous compatibility with clients that do not accept
   `extra_headers`;
8. percent-encoded Jina tokens in URL paths, queries, and fragments;
9. Authorization and Cookie stripping on scheme, host, and port changes;
10. truthful doctor states;
11. stale global installations without the opt-in schema capability;
12. CLI help, schema, README, and generated adapter parity.

Final verification:

- targeted tests are run after each red-green slice;
- `python3 -m pytest tests/browser_fetch_router`;
- the sibling registry and runtime-config inventory suites;
- package installation into a temporary environment;
- `browser-fetch-router --help` and
  `browser-fetch-router doctor --global-install --json` outside the checkout;
- one authenticated Jina smoke test only after the local checks pass, with no
  header, key, substring, or key-length output.

## Rollout and Failure Handling

The registry remains the single 1Password reference source. If refresh fails,
the atomic loader preserves the previous cache.

The CLI change is backward-compatible: existing invocations remain anonymous.
Operators opt into account-backed Jina only by adding
`--allow-jina-auth`. Authenticated failures identify key/account problems;
anonymous failures identify the available opt-in without pretending the
account has already been validated.
