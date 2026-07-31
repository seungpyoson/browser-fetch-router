# Jina Authentication and Read-Web Hardening Design

**Date:** 2026-07-31

**Status:** Approved, amended after multi-model adversarial review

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

As of the design date, the
[official Reader documentation](https://jina.ai/en-US/reader/) describes
anonymous Reader access as free at 20 requests per minute. A free API key
raises the Reader limit to 500 requests per minute and starts with free tokens,
but authenticated Reader output consumes that token balance. A topped-up or
auto-recharged key can therefore represent real spend. The 1Password item
proves only that a key exists; it does not prove the account's billing or
auto-recharge state.

The adversarial reviews found independent containment, truthfulness, and
compatibility gaps:

- weak local validation could label arbitrary strings as configured keys;
- percent-encoded and nested-percent-encoded Jina keys could survive audit
  redaction, including in free-form task text;
- Authorization could survive an HTTPS-to-HTTP redirect on the same host when
  the explicit downgrade override was enabled;
- an older global installation could pass the existing schema comparison;
- anonymous requests always passed a new keyword to injected HTTP clients,
  breaking compatible test and integration doubles;
- legacy Jina cache entries did not record whether account authentication was
  used;
- the first design described a production Jina limiter that was only declared
  in configuration and misstated continuous-refill token-bucket semantics;
- fixed 65-character validation was not supported by a public Jina contract;
- grouping `401` and `403` together would mislabel balance or resource-limit
  failures as invalid authentication;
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
- **One-way cache sharing from anonymous to authenticated mode:** it could save
  account tokens, but it would make an explicitly authenticated invocation
  report behavior governed by anonymous limits. Version one uses symmetric
  isolation for a simpler and more truthful contract.
- **A strict rolling-window limiter:** the existing SQLite token-bucket
  primitive provides an adequate local burst guard without adding a second
  rate-limiter algorithm. Its continuous-refill behavior is documented
  precisely instead of being described as a hard rolling ceiling.

## Goals

- Resolve `JINA_API_KEY` through the existing registry and canonical
  `load-env` pipeline without a provider-specific loader.
- Keep anonymous Jina as the default for every coding agent.
- Require `--allow-jina-auth` before reading or sending the credential.
- Reject missing or structurally malformed credentials before an authenticated
  network request.
- Wire authenticated Jina requests to the existing cross-process SQLite
  token-bucket primitive.
- Classify authentication, access/balance, and upstream rate-limit failures
  without overclaiming.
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
- Providing a strict dollar, token-balance, or rolling-window request cap.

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
both include the exact mapping. The inventory refresh must cover both the
literal registry line and the aggregate `PORTABLE_AI_PROVIDER_KEYS` assignment
rather than hand-approving only the first reported drift. Verification may
inspect only presence, classification, or a boolean shape result; it must never
emit the key value, a substring, a hash, or its actual length.

## Credential-Use Policy

`read-web` gains `--allow-jina-auth`, defaulting to false.

When the flag is absent:

- the fetch path does not retrieve or validate `JINA_API_KEY`;
- it sends no Authorization header;
- a configured or malformed ambient value does not alter the request;
- a Jina `401` returns `auth_required` / `jina_auth_required` and suggests
  configuring a key and retrying with `--allow-jina-auth`;
- a Jina `403` returns a non-overclaiming
  `quota_or_key_missing` / `jina_access_or_quota_denied` error. Its static
  message may mention access policy, balance, or resource limits, but must not
  claim that an absent credential was invalid.

When the flag is present:

- on an authenticated-mode cache miss, an absent key returns
  `quota_or_key_missing` / `jina_key_missing` before the network;
- on an authenticated-mode cache miss, a malformed key returns
  `quota_or_key_missing` / `jina_key_malformed` before the network;
- a configured key is sent as `Authorization: Bearer <credential>`;
- an authenticated `401` returns
  `quota_or_key_missing` / `jina_auth_failed`;
- an authenticated `403` returns
  `quota_or_key_missing` / `jina_access_or_quota_denied`;
- the request is subject to the cross-process `jina-reader-auth` token bucket.

`--allow-paid` remains exclusively responsible for Parallel fallback. The CLI
help, schema, README, and every generated adapter describe this distinction and
warn that authenticated Jina may consume free or prepaid account tokens.

Only the `jina-reader` route changes cache namespaces. New anonymous and
authenticated requests use separate, versioned namespaces such as
`jina-reader:anonymous:v2` and `jina-reader:authenticated:v2`; the envelope's
public route remains `jina-reader`. Both new namespaces deliberately miss
legacy Jina entries whose keys did not record authentication mode. This
prevents an anonymous or legacy entry from silently satisfying an invocation
whose operator explicitly requested authenticated limits, and prevents an
authenticated result from defining anonymous-mode behavior. X, Reddit, and
Parallel cache keys remain unchanged. Cache keys never contain the credential
or a credential fingerprint.

## Credential Validation

The shared credential boundary performs provider-specific offline validation
for `JINA_API_KEY`:

- required prefix: `jina_`;
- total length from 20 through 256 characters;
- ASCII, printable, and free of whitespace or HTTP header control characters.

Jina's [public API contract](https://api.jina.ai/openapi.json) documents the
prefix but not a fixed length or suffix alphabet. The Development-vault
credential matches the current commonly observed shape in a boolean-only
check, but that observation is not a durable provider contract. The bounded
length catches obvious misbindings while allowing future formats. The suffix
is not restricted to an undocumented character class.

`env_allowlist.py` keeps its generic provider boundary and dispatches optional
per-variable validators through a small validator map. Other provider
credentials retain their existing validation behavior. The audit detector is
a conservative superset of the Jina validator, including punctuation accepted
by the header-safe rule.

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

The Jina adapter defaults `ctx["allow_jina_auth"]` to false. A direct adapter
call without that explicit context therefore remains anonymous and does not
consult the environment.

The normative authenticated data flow is:

```text
versioned cache lookup
→ explicit auth guard
→ credential retrieval and validation
→ cross-process bucket consumption
→ provider dispatch
```

Missing or malformed credentials consume neither limiter capacity nor a
network request. The production wiring constructs
`TokenBucket(state_dir() / "cost.db", "jina-reader-auth", capacity=20,
refill_seconds=60)`. The SQLite primitive and a generic `jina-reader` bucket
declaration exist today; the auth-specific identifier and production
`read-web` wiring are new. Initialization must reuse the private-directory and
`0o600` database hardening used by `CostLedger`.

This is a continuous-refill token bucket: it permits an initial burst of up to
20 authenticated requests, then restores one token every three seconds, shared
across separate CLI processes. It is not a promise of at most 20 requests in
every rolling 60-second interval. Local exhaustion returns `rate_limited` /
`jina_local_rate_limited` with a retry hint and does not contact Jina. This is a
burst guard, not a dollar or token-balance guarantee.

The Jina adapter calls the legacy anonymous client shape:

```text
client.get_text(url, max_bytes=...)
```

It adds `extra_headers` only for authenticated requests. This preserves
anonymous compatibility with injected clients that predate optional headers.
Authenticated integrations require the header-capable client contract. A
programmer-level `TypeError` from an incompatible injected client must not be
relabeled as a Jina provider outage.

Provider response classification:

- `200`–`299`: return Reader content;
- `401`: return the mode-appropriate `jina_auth_required` or
  `jina_auth_failed` error;
- `403`: return `jina_access_or_quota_denied` without claiming the key is
  invalid;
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
downgrade override. Comparison is previous hop to next hop, and stripped
headers are never restored later in the chain, including an `A → B → A`
redirect. The Jina adapter itself constructs only an HTTPS `r.jina.ai` target.

## Audit Redaction

Audit sanitization scans the original value plus bounded one-pass and two-pass
percent-decoded views of every audited input, including free-form interactive
tasks. It never emits a decoded secret. For URL-shaped input it applies the
same detection to:

- individual path segments;
- query keys and values;
- fragment keys and values or a non-parameter fragment.

If any decoded view matches a credential, the complete affected URL component
is replaced with `[redacted]` and safely re-encoded. If an encoded secret is
detected in free-form text where an exact source span cannot be mapped safely,
the complete audit input is replaced with `[redacted]`. A final scan of the
reassembled value is fail-closed: any remaining match redacts the complete
input. Detection covers punctuation accepted by validation as well as plain,
partially encoded, fully encoded, mixed, and double-encoded synthetic
fixtures. No test uses the real credential.

## Diagnostics and Global Installation

`doctor --json` reports:

- `missing` when no key is present;
- `configured` when the local value has the documented shape;
- `malformed` when a present value fails local validation;
- `authenticated_opt_in_required: true`.

It never reports `authenticated` based only on local syntax and never performs
a network request.

The public schema includes the `--allow-jina-auth` property with an explicit
`default: false`. The global-install contract compares that capability and
checks `read-web --help` for the flag. An older installation lacking the
property is reported as `stale_global_install` even if it has the same broad
v1 schema version and command list.

The verifier must run from the reviewed checkout or candidate virtual
environment and inspect the PATH-resolved global shim. Invoking an old global
CLI's own `doctor` is not evidence of freshness because the old process can
compare its schema with itself.

## Test Strategy

Implementation follows red-green-refactor. Regression tests cover:

1. exact Development-vault registry mapping plus literal and aggregate
   inventory parity;
2. the full `--allow-jina-auth` × `--allow-paid` flag matrix;
3. anonymous mode and direct adapter calls ignoring ambient valid and
   malformed values;
4. authenticated opt-in with missing, malformed, valid, and punctuation-bearing
   synthetic keys in the documented length range;
5. new anonymous and authenticated Jina namespaces both missing legacy cache
   entries while non-Jina cache keys remain unchanged;
6. missing or malformed keys consuming neither a bucket token nor a network
   request;
7. cross-process `jina-reader-auth` bucket sharing, burst/refill behavior,
   retry hints, and private state-store permissions;
8. separate anonymous/authenticated `401`, truthful `403`, local-limit, and
   upstream `429` handling;
9. anonymous compatibility with clients that do not accept `extra_headers`,
   plus truthful handling of an incompatible authenticated test client;
10. plain, partially encoded, fully encoded, mixed, and double-encoded Jina
    tokens with punctuation in URL paths, query keys/values, fragments, and
    free-form tasks;
11. Authorization and Cookie stripping on scheme, host, and effective-port
    changes, including `A → B → A`;
12. both flags together with Jina-to-Parallel fallback and proof that no Jina
    credential reaches the Parallel request;
13. truthful doctor credential states and the opt-in marker;
14. a new candidate verifier detecting an old global shim, explicit schema
    default parity, and `read-web --help` capability;
15. CLI help, schema, README, contract, implementation-plan, generated-adapter,
    and PR-description parity.

Final verification:

- targeted tests are run after each red-green slice;
- `python3 -m pytest tests/browser_fetch_router`;
- the sibling registry and runtime-config inventory suites;
- package installation into a temporary environment;
- the candidate environment's `browser-fetch-router --help` and
  `browser-fetch-router read-web --help`;
- `python3 -m browser_fetch_router doctor --global-install --json` from the
  reviewed checkout or candidate environment against the PATH-resolved shim;
- one authenticated Jina smoke test only after the local checks pass, with no
  header, key, substring, or key-length output.

## Rollout and Failure Handling

The registry remains the single 1Password reference source. If refresh fails,
the atomic loader preserves the previous cache.

The CLI change is backward-compatible: existing invocations remain anonymous.
Operators opt into account-backed Jina only by adding
`--allow-jina-auth`. Failures distinguish authentication, account/access,
quota, and rate-limit classes without pretending the account has already been
validated.

Roll out the default-anonymous CLI capability before enabling the registry
change broadly. Before either draft PR is marked ready, synchronize its body
with this design and require both repositories' checks to pass.
