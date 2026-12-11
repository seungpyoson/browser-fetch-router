# Browser Fetch Router read-web Contract

`browser-fetch-router read-web <url> --json` reads public HTTP(S) pages through
the shared CLI provider router. Agent adapters must call this CLI and must not
duplicate provider routing, quality gates, paid fallback policy, cache, or
credential handling.

The two Jina invocation modes are:

```text
browser-fetch-router read-web <url> --json
browser-fetch-router read-web <url> --allow-jina-auth --json
```

## Public Page Quality

`read-web` returns `status: ok` when the provider returns usable public page
content. Usable content includes concise public pages when all of these are
true:

- the extracted text has enough visible content to be useful;
- no login, captcha, JavaScript challenge, or other blocked signal is detected;
- the extraction is not dominated by boilerplate;
- the provider result includes the quality evidence that made the decision.

Short valid pages are not rejected solely because they have fewer than 80 words.
For these pages, the envelope includes:

```json
{
  "quality": {
    "is_short_valid_content": true,
    "passes_quality_gate": true
  }
}
```

## Structured Failures

The router must keep explicit non-OK statuses for cases that are not readable
public content:

- `unsafe_url_blocked` for blocked schemes, private addresses, embedded
  credentials, disallowed ports, or redirect safety failures;
- `auth_required` for login walls;
- `blocked_needs_browser` for captcha or JavaScript challenge pages;
- `insufficient_content` for true empty or low-value extraction results;
- `quota_or_key_missing` when paid fallback would be required but the caller did
  not opt in or no provider key is configured;
- `rate_limited / parallel_local_rate_limited` and
  `cost_cap_exceeded / parallel_cost_cap_exceeded` when the local Parallel
  limits refuse a paid call (see Paid Fallback);
- `provider_unavailable` and `rate_limited` for provider-side failures.

Browser-required statuses must point to `interactive-browser` through
`next_path` when that is the correct next surface.

## Jina Reader Authentication

The default is anonymous, whether or not `JINA_API_KEY` exists in the ambient
environment. Without `--allow-jina-auth`, the router does not retrieve,
validate, or send the value. An anonymous 401 returns
`auth_required / jina_auth_required`, `next_path: read-web`, and the retry flag
`--allow-jina-auth`.

Authenticated Jina may consume free or prepaid account tokens. The opt-in is
per invocation. `--allow-paid` controls only a new Parallel fallback; it never
authorizes Jina authentication. An adapter must not read or embed the
credential. The shared routing boundary owns consent, and only the Jina
provider boundary receives validated credential material for request
construction.

Local validation requires the `jina_` prefix, a total length in the
forward-compatible 20–256 range, and RFC 6750 Bearer-token syntax. Current
provider response prose mentions a 65-character shape, but the router does not
treat that response prose as a durable key-format contract.

An opted-in request fails locally before network or limiter consumption when
the credential is missing or malformed. Jina HTTP outcomes remain distinct:

- anonymous 401: `auth_required / jina_auth_required`;
- authenticated 401: `quota_or_key_missing / jina_auth_failed`;
- 403: `quota_or_key_missing / jina_access_or_quota_denied`, without claiming
  whether access policy, balance, or resource limits caused it;
- upstream 429: `rate_limited / jina_rate_limited`;
- local burst guard: `rate_limited / jina_local_rate_limited`;
- other provider errors: `provider_unavailable`.

Jina-produced anonymous and authenticated results use separate versioned cache
namespaces, and both miss legacy mode-blind entries. Successful Parallel
fallback results use one shared namespace. A cached Parallel result may be
reused without `--allow-paid` because no new paid request occurs; a new
Parallel request still requires that flag.

`doctor --json` reports only local Jina state (`missing`, `malformed`, or
`configured`) and `authenticated_opt_in_required: true`. It does not make a
Reader request, expose credential metadata, or claim that the remote
credential works.

## Paid Fallback

Parallel Extract is a paid fallback only for generic public web reads whose
free provider result is `insufficient_content`. It must not run unless the user
passes `--allow-paid` and the configured cost policy allows the request. API
keys must be supplied through documented environment variables only; they must
not appear in docs, adapters, tests, logs, or issues.

The cost policy is enforced in the shared CLI before any paid request:

- The caller's session id is checked first: `BFR_SESSION_ID` must be set,
  one id per task, reused for every call in that task. When it is unset the
  CLI would generate an id for its own process, which would give every call
  a fresh session cap, so the paid call is refused instead with
  `usage_error / parallel_session_id_missing` (`error.env` is
  `BFR_SESSION_ID`, exit code 64) without touching the key, the rate limit
  or the ledger. Free routes do not need it.
- `PARALLEL_API_KEY` is checked next. A missing or malformed key returns
  `quota_or_key_missing / parallel_key_missing` without touching the rate
  limit or the ledger.
- A rate limit shared by every process that uses the same state directory,
  `$HOME/.local/state/browser-fetch-router` (the `parallel` token bucket in
  the cost store there). It is not machine-wide: processes with a different
  `HOME` each get their own bucket, and their own caps below. The bucket
  holds 10 tokens and refills continuously at one token every 6 seconds, so
  a full bucket allows a burst of 10 calls and then one call every 6
  seconds: up to about 20 calls in the first minute, then about 10 per
  minute. An empty bucket returns `rate_limited / parallel_local_rate_limited`
  with `retry_after_seconds`.
- Each call is recorded in the cost ledger at $0.001 against the caller's
  session id: one URL at Parallel's listed $1 per 1,000 URLs (the Extract
  row of https://docs.parallel.ai/getting-started/pricing, checked
  2026-12-11; not checked against a bill). Caps: $0.05 per session and $0.50 per UTC day across all sessions
  in the same state directory. At the recorded price these are in effect
  call-count caps, exactly 50 calls per session and 500 calls per day,
  whatever Parallel actually bills. A refused reservation returns
  `cost_cap_exceeded / parallel_cost_cap_exceeded`.
- The daily cap counts calls by the UTC day they are approved, not the day
  their request goes out. The ledger approves a call, then the request is
  sent; a call approved just before 00:00 UTC and sent just after it counts
  against the earlier day. No approval day exceeds 500 calls, but the
  requests sent within one calendar day can exceed 500 by the previous
  day's calls approved but not yet sent at midnight. This is inherent to
  approving before sending and is not prevented.
- Parallel's ledger rows form their own budget: hosted-browser spend does not
  count toward them, and reaching the Parallel cap does not lock the session
  out of hosted browsers.
- Parallel does not honour hosted-browser lockouts. A session that hosted
  browsers have locked out of paid calls (after a hosted session-cap breach,
  a provider overrun or a failed cost record) can still make Parallel calls,
  up to Parallel's own caps.
- The rate token and the ledger row are taken in one transaction, caps first.
  An attempt refused by either control spends no token and writes no row.
- A dispatched call keeps its ledger row even when it fails, because whether a
  failed request is billed is unknown.
- If the rate limiter or ledger cannot be read, or the `cost.jsonl` audit
  mirror cannot be written (including when another writer holds its lock for
  more than about 2 seconds), the reservation is rolled back and no paid call
  is made: `tool_setup_failed / parallel_cost_controls_unavailable`.
  `error.reason` is `mirror_lock_timeout` or `ledger_busy` when another
  process held a lock, including the cost store's initialization lock
  (retry later), and `mirror_io_error` or `ledger_unavailable` when local
  state needs repair, as for interactive-browser's
  `hosted_cost_controls_unavailable`.
- A rate-limit refusal keeps the bucket's refill state, so after a clock
  correction the returned `retry_after_seconds` is accurate.
- A cached Parallel result makes no new call and records nothing.

The Parallel call uses the current Extract API contract:

- `POST https://api.parallel.ai/v1/extract`
- `x-api-key: $PARALLEL_API_KEY`
- JSON body with `urls: [target_url]` and an extraction `objective`
- success content from `results[].full_content` or joined `results[].excerpts`
- structured failures for HTTP errors, rate limits, invalid JSON, empty
  results, missing keys, and URL-specific `errors[]` entries

## Verification

Minimum verification for this contract:

```bash
python3 -m pytest tests/browser_fetch_router/test_browser_reliability_providers.py tests/browser_fetch_router/test_quality.py
BFR_TEST_HOME="$(mktemp -d)"
HOME="$BFR_TEST_HOME" python3 -m browser_fetch_router read-web https://example.com --json --no-cache
HOME="$BFR_TEST_HOME" python3 -m browser_fetch_router test-acceptance --include-network --json
```
