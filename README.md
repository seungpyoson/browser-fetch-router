# Browser Fetch Router

`browser-fetch-router` is a shared, policy-aware browser and web-fetch CLI for
coding agents. It centralizes provider routing, URL safety, approvals, caching,
cost controls, audit logging, and lifecycle cleanup so individual agents do not
reimplement those rules.

## Install

```bash
python3 -m pip install .
browser-fetch-router --help
```

The package exposes these entry points:

- `browser-fetch-router`
- `read-web`
- `read-user-tabs`
- `interactive-browser`

## Agent Usage

Each agent invocation should set:

- `BFR_AGENT=<agent-name>`
- `BFR_SESSION_ID=<uuid-or-ulid>`, one per task, reused for every call in it

Paid routes (the `read-web --allow-paid` Parallel fallback and hosted
`interactive-browser` providers) cap spend per session, so they refuse to run
without `BFR_SESSION_ID` (`usage_error`, exit code 64). Other routes generate
an id for the process when it is unset.

Then call the shared CLI:

```bash
browser-fetch-router read-web <url> --json
browser-fetch-router read-web <url> --allow-jina-auth --json
browser-fetch-router read-web https://example.com --json
browser-fetch-router read-user-tabs list --json
browser-fetch-router interactive-browser "open example.com and summarize visible text" --json
```

### read-web Provider Credential

Generic public pages use Jina Reader. The default is anonymous: ambient
`JINA_API_KEY` presence alone never authorizes use, and the anonymous path does
not read or validate it. Retry an anonymous `jina_auth_required` result with
`--allow-jina-auth` when authenticated Reader access is intended.

Authenticated Jina may consume free or prepaid account tokens.
`--allow-paid` controls only a new Parallel fallback; it never authorizes Jina
authentication. An adapter must not read or embed the credential. Credential
retrieval, validation, request construction, caching, and rate limiting stay in
the shared CLI.

Even with `--allow-paid`, Parallel calls are rate limited: a burst of 10, then
one call every 6 seconds. Each call is recorded in the cost ledger at $0.001,
Parallel's listed price of $1 per 1,000 URLs (docs.parallel.ai pricing page,
checked 2026-12-11; not checked against a bill), against caps of $0.05 per session and $0.50 per UTC day; in effect the caps are
50 calls per session and 500 calls per day. The daily cap counts calls by the
UTC day they are approved, not the day their request goes out: a call approved
just before 00:00 UTC and sent just after it counts against the earlier day,
so the requests sent within one calendar day can exceed 500 by the previous
day's calls approved but not yet sent at midnight. The rate limit and the caps are
kept per state directory (`$HOME/.local/state/browser-fetch-router`), not per
machine: processes with a different `HOME` each get their own. Parallel does
not honour hosted-browser lockouts: a session that hosted browsers have locked
out of paid calls can still make Parallel calls. See
[the read-web contract](docs/browser-fetch-router-read-web-contract.md#paid-fallback).

`browser-fetch-router doctor --json` reports only the local state
`missing`, `malformed`, or `configured`, plus that authenticated opt-in is
required. It does not make a Reader request or claim that the remote service
accepted the credential.

### read-user-tabs CDP Setup

`read-user-tabs` reads from a loopback Chrome CDP endpoint at
`http://127.0.0.1:9222`. Start a separate temporary profile. Do not use the
normal browser profile for CDP. The required flags are
`--remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir=<temporary-profile>`.

The managed setup helper prints the safe path, and `--launch` starts the
temporary loopback profile:

```bash
browser-fetch-router read-user-tabs setup --json
browser-fetch-router read-user-tabs setup --launch --start-url https://example.com --json
```

```bash
BFR_TMPDIR="${TMPDIR:-/tmp}"
BFR_CDP_PROFILE="$(mktemp -d "${BFR_TMPDIR%/}/bfr-cdp-profile.XXXXXX")"

# macOS:
export CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# Linux:
# export CHROME_BIN="$(command -v google-chrome || command -v chromium || command -v chromium-browser)"

"$CHROME_BIN" \
  --remote-debugging-address=127.0.0.1 \
  --remote-debugging-port=9222 \
  --user-data-dir="$BFR_CDP_PROFILE" \
  --no-first-run \
  --no-default-browser-check
```

### interactive-browser Providers

- `--provider cloud` is live when `BROWSER_USE_API_KEY` is present,
  `--allow-hosted-browser` is supplied and the caller's `BFR_SESSION_ID` is
  set.
- `--provider browserbase` is live when `BROWSERBASE_API_KEY` is present,
  `--allow-hosted-browser` is supplied and the caller's `BFR_SESSION_ID` is
  set. If your Browserbase account requires a project id, also set
  `BROWSERBASE_PROJECT_ID`.
- Local interactive mode is not advertised as a daily-use provider in this
  build because it would require additional model/provider credentials.

## Agent Adapter Install

Install thin agent adapters with the shared CLI:

```bash
browser-fetch-router install-agent --all --json
browser-fetch-router install-agent pi --json
browser-fetch-router install-agent --select codex,gemini,opencode --json
```

The supported/default agent matrix, Pi migration note, Kimi inheritance caveat,
environment override behavior, and `--adapter-path` rules are documented in
[`docs/browser-fetch-router-install-agent-contract.md`](docs/browser-fetch-router-install-agent-contract.md).

To prove an external global command is not stale, capture its path before
activating or prepending the reviewed candidate environment. Then run the
candidate verifier against that absolute target:

```bash
checkout_root="/absolute/path/to/reviewed-browser-fetch-router"
cd "$checkout_root"
external_bfr_shim="$(command -v browser-fetch-router)"
python3 -m browser_fetch_router doctor --global-install --global-shim "$external_bfr_shim" --json
```

The verifier reports candidate and target identities, package roots, schema
defaults, the target's `read-web --help` capability, and doctor health. It
rejects self-verification. If the external command does not match this
package's expected contract it returns `stale_global_install` with a
`pipx install --force "$checkout_root"` reinstall instruction using the
reviewed checkout's captured absolute path.

## Tests

```bash
python3 -m pytest tests/browser_fetch_router
```

For contributor readiness, also verify package installability from outside the
repository:

```bash
python3 -m pip install <checkout-path>
browser-fetch-router --help
```

Generated virtualenvs, caches, bytecode, and package metadata are ignored by the
repository. Keep `git status --short` clean after running the documented flow.
