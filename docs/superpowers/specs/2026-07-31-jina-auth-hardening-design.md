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
- treating the 65-character shape mentioned in current Jina error prose as a
  durable client-side contract would make future valid formats fail locally;
- grouping `401` and `403` together would mislabel balance or resource-limit
  failures as invalid authentication;
- the shared `auth_required` finalizer would direct an anonymous Jina `401` to
  `interactive-browser`, contradicting the new retry-with-auth path;
- Parallel fallback results were stored under the Jina classification cache
  key, so a naive auth-mode partition could duplicate paid fallback calls;
- the existing SQLite token bucket was atomic after initialization but raced
  when many processes initialized a missing database concurrently;
- a shared fallback lock did not explicitly cover the successful Parallel cache
  write, leaving a normal duplicate-paid-call window;
- a generic provider context or stateful injected HTTP client could carry Jina
  credential material into the Parallel fallback adapter;
- the proposed ten-second cost-store initialization budget did not include the
  existing `SentinelLock`'s unbounded wait;
- classifying every authenticated-call `TypeError` as an incompatible injected
  client could hide a first-party transport or response-processing defect;
- a candidate global installation could still verify itself if its executable
  appeared first on `PATH` or if an explicit target pointed back to the
  candidate;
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
  isolation for Jina-produced results. Parallel-produced fallback results are
  mode-independent and use a separate shared namespace because their envelope
  identifies the actual provider and sharing them prevents duplicate paid
  calls.
- **Mode-local storage for Parallel fallback results:** it would partition the
  same paid public result by an unrelated Jina-auth choice and could charge for
  the same fallback twice.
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
  configuring a key and retrying with `--allow-jina-auth`. Its machine-readable
  recovery fields are `next_path: "read-web"` and
  `error.retry_flag: "--allow-jina-auth"`; this error does not inherit the
  generic `auth_required → interactive-browser` decoration;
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
Only `insufficient_content` is eligible for a new Parallel fallback request.
Authentication failures, access/balance failures, upstream `429`, and
`jina_local_rate_limited` never trigger Parallel, even when `--allow-paid` is
present.

Only the `jina-reader` route changes cache namespaces. New anonymous and
authenticated requests use separate, versioned namespaces such as
`jina-reader:anonymous:v2` and `jina-reader:authenticated:v2`; the envelope's
public route remains `jina-reader`. Both new namespaces deliberately miss
legacy Jina entries whose keys did not record authentication mode. This
prevents an anonymous or legacy entry from silently satisfying an invocation
whose operator explicitly requested authenticated limits, and prevents an
authenticated result from defining anonymous-mode behavior. Cache keys for X
and Reddit remain unchanged.

Parallel is a fallback provider rather than a classification route, so its
successful read-web results do not have an independent legacy cache key.
Successful fallback envelopes are written under a new shared namespace such as
`jina-reader:parallel-fallback:v2`, with the Parallel TTL. Both Jina modes
consult that namespace after their mode-specific lookup misses. A shared
fallback hit is truthful because the envelope still reports
`provider: "parallel"` and `cached: true`; it causes no new paid request, so it
may be reused without `--allow-paid`. `--allow-paid` remains mandatory before
making a new Parallel request, and `--no-cache` bypasses all three namespaces.
A shared fallback lock and post-lock cache recheck deduplicate the below-timeout
concurrent path across anonymous and authenticated modes. The process that
performs a successful Parallel fallback shapes and writes that envelope to the
shared namespace before releasing the shared fallback lock. A cache-write
failure remains best-effort and is warned about before release; without a
successful write, a later caller may make another paid request.

Callers inspect the boolean result of both the mode-specific and shared
`InflightLock.acquire()` calls. A caller that times out follows the existing
best-effort policy and may dispatch without owning the lock. The timeout caveat
therefore applies to authenticated Jina dispatches and paid Parallel fallbacks:
below-timeout waiters are deduplicated, while a waiter that times out may
duplicate a request and limiter consumption. The design does not claim
exactly-once dispatch. Only an acquired lock defines a protected critical
section; timeout paths merely close their lock descriptor during cleanup.
`--no-cache` skips cache reads, cache writes, and both cache-fill locks.
Cache keys never contain the credential or a credential fingerprint.

## Credential Validation

The shared credential boundary performs provider-specific offline validation
for `JINA_API_KEY`:

- required prefix: `jina_`;
- total length from 20 through 256 characters;
- complete conformance to the
  [RFC 6750 `b64token` grammar](https://www.rfc-editor.org/rfc/rfc6750.html#section-2.1)
  used by the Bearer Authorization scheme: ASCII letters, digits, `-`, `.`,
  `_`, `~`, `+`, and `/`, with `=` allowed only as trailing padding.

Jina's [current OpenAPI error prose](https://api.jina.ai/openapi.json) describes
a valid key as 65 characters starting with `jina_`, but the security scheme does
not publish that length as a schema constraint or a stable format guarantee.
The client deliberately treats 65 as a current observation rather than a
durable contract. The suffix restriction above comes from the standardized
Bearer wire grammar, not an inferred Jina-specific alphabet. The
Development-vault credential matches the current commonly observed shape in a
boolean-only check. The bounded 20–256 range catches obvious misbindings while
allowing a future provider format to remain usable.

`env_allowlist.py` keeps its generic provider boundary and dispatches optional
per-variable validators through a small validator map. Other provider
credentials retain their existing validation behavior. The audit detector is
a conservative superset of the Jina validator: it covers every accepted
RFC 6750 character, every accepted length, and longer credential-like values
without treating the validator's upper bound as a redaction escape.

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

The generic provider context carries only one piece of Jina authentication
state: the boolean `ctx["allow_jina_auth"]`. It never carries `JINA_API_KEY`, an
Authorization header, or another secret-derived value. On an authenticated
cache miss, the routing layer retrieves and validates the credential through
the shared boundary, keeps it in a Jina-only local variable, resolves and
signature-preflights the provider-scoped Jina client, and retains that exact
bound `get_text` callable before consuming the limiter token immediately before
dispatch. It passes the credential and prepared callable to `fetch_jina`
through explicit provider-scoped arguments. Neither argument is ever forwarded
to `_maybe_paid_fallback` or `fetch_parallel`. Client-factory and signature
incompatibility failures therefore consume no limiter capacity.

HTTP-client injection is provider-scoped for the same reason. The legacy
`read_web(http_client=...)` seam remains available for single-provider
compatibility but binds only to the classification route's primary provider; it
is never forwarded to Parallel.
Tests or integrations that need to inject more than one provider use
`http_client_factory(provider_id)`, which returns distinct instances for Jina
and Parallel. The factory and resolved clients remain routing locals rather than
members of a reusable generic context; each adapter receives only its
provider-scoped client. Before a fallback, the router rejects identical
provider-client objects with a static `tool_setup_failed` /
`provider_client_isolation_failed` result. A client instance that has observed
Jina Authorization material is therefore never passed to `fetch_parallel`,
even if that client retains per-call headers internally. This protects against
accidental state retention; hostile in-process injected code remains outside
the isolation guarantee because it can read inherited process state directly.

The Jina adapter defaults `ctx["allow_jina_auth"]` to false and its explicit
credential argument to absent. A direct adapter call without the opt-in remains
anonymous and does not consult the environment, even if the caller supplies an
explicit credential argument. A direct call that explicitly opts in but
supplies no credential returns `jina_key_missing` without falling back to an
ambient value; a supplied credential is checked with the same validator before
header construction.

The normative authenticated data flow is:

```text
mode-specific cache lookup → shared Parallel-fallback cache lookup
→ attempt the mode-specific in-flight lock under its best-effort deadline
→ recheck both caches
→ explicit auth guard
→ credential retrieval and validation into a Jina-only local
→ resolve and signature-preflight a Jina-scoped HTTP client, retaining its bound call
→ cross-process bucket initialization and consumption → Jina dispatch
→ on eligible fallback, attempt the shared fallback lock and record acquisition
→ recheck the shared cache
→ resolve a distinct Parallel-scoped client → Parallel dispatch
→ shape and write a successful fallback before releasing the shared lock
→ otherwise write a successful Jina result to its mode-specific namespace
→ release the mode-specific in-flight lock
```

Cache hits happen before credential validation, so an authenticated-mode hit
remains usable if the ambient key was later removed or malformed; a hit spends
neither a limiter token nor account tokens. Missing or malformed credentials on
a miss consume neither limiter capacity nor a network request. Two concurrent
authenticated misses for the same mode and URL that acquire the lock within its
deadline share the post-lock cache recheck, so that path performs one Jina
dispatch and one bucket consumption. If a waiter times out, duplicate dispatch
and consumption are possible by explicit best-effort policy.

The production wiring constructs `TokenBucket(state_dir() / "cost.db",
"jina-reader-auth", ...)` from the single `PROVIDER_BUCKETS` declaration for
that identifier (`capacity=20`, `refill_seconds=60`).

All users of `cost.db` route cold initialization through one common initializer
guarded by a sibling `SentinelLock`. The initializer creates the private
directory, applies the `0o600` database hardening used by `CostLedger`, sets the
SQLite busy timeout before WAL/schema work, and retries `SQLITE_BUSY` or
`SQLITE_LOCKED` within one absolute monotonic ten-second deadline. The same
deadline is checked across private-directory setup, sentinel acquisition,
connection setup, every blocking pragma/schema statement, permission
hardening, and all retries; no stage starts a fresh relative budget.
`SentinelLock` gains an optional absolute-deadline mode for this initializer;
existing consumers keep their current default behavior.
This serialization covers a genuinely absent database and concurrent
`CostLedger`, `TokenBucket`, or other cost-store constructors; transaction-time
bucket updates continue to use SQLite `BEGIN IMMEDIATE`.

Limiter initialization, read, write, or persisted-state validation failure is
fail-closed for authenticated Jina: non-numeric, null, non-finite, negative, or
over-capacity bucket rows return `tool_setup_failed` /
`jina_limiter_unavailable` with a static, secret-free message and do not contact
Jina. Exhausting the sentinel or SQLite portion of the common deadline is the
same fail-closed outcome. Anonymous routing remains unaffected.
To recover from a persistently invalid row, stop router processes and remove
only the `provider = 'jina-reader-auth'` row from `token_buckets`; the next
authenticated invocation recreates it. Do not delete the shared `cost.db`,
which also contains cost-ledger and circuit-breaker state.

This is a continuous-refill token bucket: it permits an initial burst of up to
20 authenticated requests, then restores one token every three seconds, shared
across separate CLI processes. It is not a promise of at most 20 requests in
every rolling 60-second interval. Local exhaustion returns `rate_limited` /
`jina_local_rate_limited` with a retry hint and does not contact Jina. This is a
burst guard, not a dollar or token-balance guarantee. It uses wall-clock time:
backward movement is clamped to zero elapsed time without refilling, and a
future stored timestamp is clamped to at most one refill window beyond the
corrected clock. Retry hints include that catch-up interval. A sufficiently
large forward correction can restore at most one full burst; repeated calls at
the same corrected instant cannot restore another. Distinct repeated clock
corrections can each restore a burst, which is accepted for this local guard
and must not be described as a spending cap.

The Jina adapter calls the legacy anonymous client shape:

```text
client.get_text(url, max_bytes=...)
```

It adds `extra_headers` only for authenticated requests. This preserves
anonymous compatibility with injected clients that predate optional headers.
Authenticated integrations require the header-capable client contract. Before
the network call, the adapter uses `inspect.signature(...).bind(...)` against
the exact authenticated invocation. An unavailable signature or binding
failure returns `tool_setup_failed` / `jina_http_client_incompatible` with a
static message. After binding succeeds, a `TypeError` raised inside the call is
instead `internal_error` / `jina_http_client_internal_error`, also with a static
message. Neither case is relabeled as a provider outage or serializes exception
text.

Provider response classification:

- `200`–`299`: return Reader content;
- `401`: return the mode-appropriate `jina_auth_required` or
  `jina_auth_failed` error;
- `403`: return `jina_access_or_quota_denied` without claiming the key is
  invalid;
- `429`: return `rate_limited` / `jina_rate_limited` with `http_status: 429`;
  version one does not copy an upstream `Retry-After` value or reuse the
  locally computed `jina_local_rate_limited` retry hint;
- `404`: return `private_or_deleted`;
- other `400`–`599`: return `provider_unavailable`;
- transport and safety failures: retain their structured mappings.

No result, exception, warning, or evidence may include the credential or the
complete Authorization header. Every locally generated failure named above
uses a static message rather than exception text that could contain request
headers.

## Redirect Containment

Authorization, proxy authorization, cookie, and provider API-key headers are
origin-bound. `SafeHttpClient` compares the full normalized origin tuple:

```text
(scheme, hostname, effective_port)
```

It strips `Authorization`, `Proxy-Authorization`, `Cookie`, `X-API-Key`,
`X-Browser-Use-API-Key`, and `Api-Key` before following any redirect whose tuple
differs. This includes host changes, port changes, and an HTTPS-to-HTTP
downgrade on the same host. The existing URL-safety policy still blocks
downgrades by default; the header rule remains necessary when an operator
explicitly enables the downgrade override. Comparison is previous hop to next
hop, and stripped headers are never restored later in the chain, including an
`A → B → A`
redirect. The Jina adapter itself constructs only an HTTPS `r.jina.ai` target.

## Audit Redaction

Audit sanitization applies a work-bounded iterative detector to every audited
input, including free-form interactive tasks. It scans the original value and
each successive percent-decoded view until decoding is stable or eight passes
have completed. Percent decoding does not expand the input, so the eight-pass
limit bounds work. If another decode would still change the value after the
eighth pass, the complete audit input is replaced with `[redacted]`. No decoded
view is ever emitted.

The same multi-view detector first scans the complete input, including URL
scheme, netloc/userinfo, path, query, and fragment. For URL-shaped input it also
applies detection to:

- individual path segments;
- query keys and values;
- fragment keys and values or a non-parameter fragment.

If any decoded view matches a credential, the complete affected URL component
is replaced with `[redacted]` and safely re-encoded. If an encoded secret is
detected in free-form text, spans structural URL components, or cannot be
mapped wholly and safely to one raw component, the complete audit input is
replaced with `[redacted]`. A final fail-closed scan applies the same iterative
multi-view detector to the complete reassembled value; any remaining match or
exhausted decode budget redacts the complete input. Detection covers all RFC
6750 punctuation accepted by validation as well as plain, partially encoded,
fully encoded, mixed, triple/deeper encoded, and delimiter-spanning synthetic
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

`doctor --global-install` gains an optional
`--global-shim /absolute/path/to/browser-fetch-router` target. The verifier
reports both the candidate verifier identity and the resolved target identity.
The PATH-resolved behavior remains available for compatibility, but final
freshness verification must capture the external shim path before activating
or prepending the candidate environment and pass that absolute path explicitly.
For an explicit target, the verifier compares resolved executable identities
and reported package roots. If the target resolves to the candidate's own
installation, verification fails as `tool_setup_failed` /
`global_install_self_verification`; merely reporting the matching identities is
not success. This prevents a candidate-first `PATH` or mistaken explicit
argument from silently checking the candidate against itself. Invoking an old
global CLI's own `doctor` is not evidence of freshness because the old process
can compare its schema with itself.

## Test Strategy

Implementation follows red-green-refactor. Regression tests cover:

1. exact Development-vault registry mapping plus literal and aggregate
   inventory parity;
2. the full `--allow-jina-auth` × `--allow-paid` flag matrix, including proof
   that the Jina flag on X or Reddit reads no key and consumes no Jina bucket
   token;
3. anonymous mode and direct adapter calls ignoring ambient valid and
   malformed values; an opted-in direct call with no supplied credential
   returning `jina_key_missing` without reading a valid ambient value; and an
   explicit valid-shaped credential with opt-in false sending no Authorization
   header;
4. authenticated opt-in with missing, malformed, valid, RFC-6750 punctuation,
   invalid punctuation, at least one valid fixture ending in `===`, and rejected
   interior `=` synthetic keys in the documented length range;
5. new anonymous and authenticated Jina namespaces both missing legacy cache
   entries; authenticated cache hits surviving a later missing or malformed
   key; a shared Parallel-fallback namespace and TTL; reuse by both modes
   without `--allow-paid` and without a new Parallel call; concurrent
   below-timeout cross-mode fallback producing exactly one paid dispatch and
   writing before lock release; explicit above-timeout best-effort behavior;
   cached fallback hits reporting `provider: "parallel"` and `cached: true`;
   `--no-cache` bypassing reads, writes, locks, and reuse; and unchanged non-Jina
   cache keys;
6. missing or malformed keys consuming neither a bucket token nor a network
   request, plus below-timeout concurrent same-mode/same-URL misses producing
   one authenticated dispatch and one token consumption and above-timeout
   behavior remaining bounded without an exactly-once claim; client-factory or
   authenticated signature-preflight failure also consuming no token; and the
   exact bound call being dispatched without a second contract inspection;
7. cross-process `jina-reader-auth` bucket sharing, burst/refill behavior,
   atomic concurrent spend admission, truthful retry hints, backward/forward
   clock behavior including bounded recovery after correction, private state-store
   permissions, concurrent mixed `CostLedger`/`TokenBucket` cold start from an
   absent database, one absolute deadline spanning sentinel plus SQLite setup,
   a separate-process held-sentinel deadline, fail-closed corrupt/read-only
   storage behavior, and a warm authenticated cache hit succeeding without
   touching broken limiter storage;
8. separate anonymous/authenticated `401`, truthful `403`, local-limit, and
   exact upstream `jina_rate_limited` handling; `jina_auth_required` points to
   `read-web` with the retry flag while `jina_login_wall` still points to
   `interactive-browser`; none of `401`, `403`, local-limit, or `429` invokes
   Parallel;
9. anonymous compatibility with clients that do not accept `extra_headers`,
   signature-binding-based `jina_http_client_incompatible` handling, and a
   distinct static `jina_http_client_internal_error` for an internally raised
   `TypeError`;
10. plain, partially encoded, fully encoded, mixed, triple/deeper encoded,
    decode-budget-exhausting, delimiter-spanning, and userinfo Jina tokens with
    RFC-6750 punctuation in URL paths, query keys/values, fragments, and
    free-form tasks;
11. synthetic request-bearing exceptions, argparse/usage errors, transport
    warnings, results, evidence, and nested `code` fields proving the
    credential and complete Authorization header never reach stdout, stderr,
    caches, or `audit.jsonl`; only an exact allowlist of locally constructed
    top-level protocol error codes bypasses Jina-shaped detection;
12. `Authorization`, `Proxy-Authorization`, `Cookie`, `X-API-Key`,
    `X-Browser-Use-API-Key`, and `Api-Key` stripping on scheme, host, and
    effective-port changes, including `A → B → A`;
13. both flags together with Jina-to-Parallel fallback and proof that neither
    the Parallel context nor request receives any Jina credential or
    Authorization material; provider-scoped factory output has distinct
    identity; a synthetic state-retaining Jina client is never reused for
    Parallel; and identical injected clients fail locally before fallback with
    a static, secret-free `provider_client_isolation_failed` result;
14. truthful doctor credential states and the opt-in marker;
15. a new candidate verifier detecting an explicitly targeted old global shim
    even when the candidate is first on `PATH`, explicit schema default parity,
    reported verifier/target identities, rejection of an explicit self-target,
    and `read-web --help` capability;
16. CLI help, schema, README, contract, implementation-plan, generated-adapter,
    and PR-description parity.

Final verification:

- targeted tests are run after each red-green slice;
- `python3 -m pytest tests/browser_fetch_router`;
- the sibling registry and runtime-config inventory suites;
- package installation into a temporary environment;
- the candidate environment's `browser-fetch-router --help` and
  `browser-fetch-router read-web --help`;
- capture the external shim path before candidate activation, then run
  `python3 -m browser_fetch_router doctor --global-install --global-shim
  <external-shim> --json` from the reviewed checkout or candidate environment;
- one authenticated Jina smoke test only after the local checks pass, with no
  header, key, substring, or key-length output.

## Rollout and Failure Handling

The registry remains the single 1Password reference source. Atomic replacement
means the cache is always either the complete old state or the complete new
state. A failure before replacement leaves the old cache, while a failure
reported after replacement can leave the complete new cache installed. Any
nonzero refresh result is therefore ambiguous for rollout purposes: stop and
retry, and do not treat registry exposure as changed until a refresh exits
successfully.

The CLI change is backward-compatible: existing invocations remain anonymous.
Operators opt into account-backed Jina only by adding
`--allow-jina-auth`. Failures distinguish authentication, the combined
account-access-or-quota class, and rate limiting without pretending the account
has already been validated.

Roll out the default-anonymous CLI capability before enabling the registry
change broadly. Before either draft PR is marked ready, synchronize its body
with this design and require both repositories' checks to pass. Rollback is the
reverse whenever the target router build has not independently proven the
default-anonymous capability: first disable the registry exposure, successfully
refresh the generated environment, and restart or unset inherited agent
environments; only then downgrade the router. Stop and retry on any refresh
failure because the previous cache may remain; do not restart agents or
downgrade until refresh succeeds. Released pre-feature routers ignore
`JINA_API_KEY`, but this conservative rule also covers custom or intermediate
builds.
