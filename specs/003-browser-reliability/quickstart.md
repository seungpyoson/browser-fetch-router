# Quickstart: Daily-Use Reliability Verification

Run from the repository root unless a command says otherwise.

## 1. Local Tests

```bash
python3 -m pytest tests/browser_fetch_router
```

## 2. Public read-web

```bash
browser-fetch-router read-web https://example.com --json --no-cache
browser-fetch-router read-web https://www.wikipedia.org --json --max-chars 2000 --no-cache
browser-fetch-router read-web https://www.reddit.com/r/python/ --json --no-cache
browser-fetch-router test-acceptance --include-network --json
```

Expected: all valid public-page commands return `status: ok`. Unsafe, blocked, login-walled, and empty pages remain structured failures.

## 3. Paid Parallel Fallback

Supply the key through the environment. Do not write it to files. A direct
paid call needs the caller's `BFR_SESSION_ID` (`session_id` below: one id per
task, reused for every call in it); without it the call is refused with
`usage_error` (exit code 64).

```bash
BFR_SESSION_ID="$session_id" PARALLEL_API_KEY=... browser-fetch-router read-web https://raw.githubusercontent.com/octocat/Hello-World/master/README --allow-paid --json --no-cache
PARALLEL_API_KEY=... browser-fetch-router test-acceptance --include-network --include-paid --json
```

`test-acceptance` runs every case under the caller's `BFR_SESSION_ID` when it
is set, or under one id it mints for the run when it is not, and reports the
id it used as `session_id`.

Expected: paid fallback returns `status: ok` when eligible and records provider/cost evidence when available.

## 4. Safe CDP Setup For read-user-tabs

Start a separate Chrome profile. Do not use the normal profile.

```bash
browser-fetch-router read-user-tabs setup --json
browser-fetch-router read-user-tabs setup --launch --start-url https://www.wikipedia.org --json
```

Manual equivalent:

```bash
export BFR_TMPDIR="<tmp-dir-outside-repo>"
BFR_CDP_PROFILE="$(mktemp -d "${BFR_TMPDIR%/}/bfr-cdp-profile.XXXXXX")"
BFR_SCREENSHOT="${BFR_TMPDIR%/}/bfr-active.png"

# macOS:
export CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# Linux:
# export CHROME_BIN="$(command -v google-chrome || command -v chromium || command -v chromium-browser)"

"$CHROME_BIN" \
  --remote-debugging-address=127.0.0.1 \
  --remote-debugging-port=9222 \
  --user-data-dir="$BFR_CDP_PROFILE" \
  --no-first-run \
  --no-default-browser-check \
  https://www.wikipedia.org
```

In another terminal:

```bash
curl -sS http://127.0.0.1:9222/json/version
browser-fetch-router read-user-tabs list --json
browser-fetch-router read-user-tabs list --all --approval-scope exact:list-all-tabs --persist-approval --show-all --json
browser-fetch-router read-user-tabs read active --approval-scope hostname:www.wikipedia.org --max-chars 1000 --json
browser-fetch-router read-user-tabs screenshot active --approval-scope hostname:www.wikipedia.org --output "$BFR_SCREENSHOT" --json
```

Expected: all commands return `status: ok` after CDP is reachable and the needed approval scope is supplied.

Close the temporary Chrome window when done.

## 5. Interactive Browser

Hosted providers need the caller's `BFR_SESSION_ID` (`session_id` below: one
id per task, reused for every call in it); without it the call is refused with
`usage_error` (exit code 64).

Browser Use Cloud live smoke:

```bash
BFR_SESSION_ID="$session_id" BROWSER_USE_API_KEY=... browser-fetch-router interactive-browser \
  "Open https://example.com and report the page title" \
  --provider cloud \
  --allow-hosted-browser \
  --max-steps 10 \
  --max-cost-usd 0.25 \
  --json
```

Expected: `status: ok`, provider evidence, content containing the page title, step count within cap, and cost within cap.

Browserbase provider and local-discovery checks:

```bash
BFR_SESSION_ID="$session_id" browser-fetch-router interactive-browser "Open https://example.com and report the page title" --provider browserbase --allow-hosted-browser --json
browser-fetch-router schema --json
```

Expected: Browserbase is live with an end-to-end run; local is absent from daily-use provider choices in schema/help/docs/adapters. If your Browserbase account requires project scoping, set `BROWSERBASE_PROJECT_ID` alongside `BROWSERBASE_API_KEY`.

## 6. Global Install Freshness

Capture the currently external shim before activating or prepending the
candidate environment. Then run the reviewed checkout's verifier against that
absolute target (replace the checkout path explicitly):

```bash
external_bfr_shim="$(command -v browser-fetch-router)"
checkout_root="/absolute/path/to/browser-fetch-router"
cd "$checkout_root"
python3 -m browser_fetch_router doctor \
  --global-install \
  --global-shim "$external_bfr_shim" \
  --json
```

Expected: candidate and target identities are distinct, schema defaults and
`read-web --help` capabilities match, and status is `ok`. A self-target fails
rather than approving itself. If the external command is stale, install the
reviewed absolute checkout and rerun the explicit-shim comparison:

```bash
pipx install --force "$checkout_root"
"$external_bfr_shim" read-web --help
"$external_bfr_shim" read-web https://example.com --json --no-cache
```

## Latest Local Verification Evidence

- `python3 -m pytest tests/browser_fetch_router -q -p no:cacheprovider` -> `909 passed`
- `git diff --check` -> clean
- Tracked-file contributor-path sweep -> no matches
- Outside-repo temporary virtualenv install -> `pip install .`, `browser-fetch-router --help`, `browser-fetch-router schema --json`, and candidate-vs-explicit-shim verification passed
- Candidate `doctor --global-install --global-shim <captured-absolute-path> --json` verifier first detected the stale
  global shim (`interactive-browser.--max-cost-usd` default `0.05`, missing
  provider capability statuses). After `pipx install --force <absolute-checkout>`, the same
  verifier passed from a temporary HOME with `status: ok`, cost default `0.25`,
  and cloud provider status `live`.
- Global controlled-HOME adapter smoke passed: `install-agent --all --force
  --json` returned `ok` with Kimi skipped/default-disabled by design, explicit
  `install-agent kimi --force --json` returned `ok`, and global `read-web
  https://example.com --json --no-cache` returned `ok` via `jina-reader`.
- Registry-backed current-package Parallel paid smoke -> `status: ok`, `provider: parallel`, content `Hello World!`
- Live Reddit listing smoke -> `status: ok`, `provider: reddit-json`
- Current-package managed CDP smoke -> `read-user-tabs setup --launch` waited for loopback CDP readiness, `list --show-all` returned the Example Domain tab, `read active` returned Example Domain content, and the temporary Chrome/profile were removed afterward
- Current-package Browser Use Cloud live smoke -> `status: ok`, `provider: browser-use-cloud`, content contained `"Example Domain"`, `remote_status: stopped`, `step_count: 0`, and `total_cost_usd: 0.004490000000000000067446048746`
- Current-package Browserbase live smoke -> registry-backed `BROWSERBASE_API_KEY`, `status: ok`, `provider: browserbase`, content contained `"Example Domain"`, `completed: true`, `success: true`, `action_count: 3`, model `google/gemini-2.5-flash`; `BROWSERBASE_PROJECT_ID` remains supported as optional account config when present
