# Browser Fetch Router Interactive Browser Contract

`interactive-browser` is the shared CLI surface for browser tasks that need a
live browser provider. Provider routing, approvals, hosted-browser opt-in, and
cost ledgering stay in the CLI.

## Provider Capability Truth

- `--provider cloud` is live when `BROWSER_USE_API_KEY` is present,
  `--allow-hosted-browser` is supplied and the caller's `BFR_SESSION_ID` is
  set.
- `--provider browserbase` is live when `BROWSERBASE_API_KEY` is present,
  `--allow-hosted-browser` is supplied and the caller's `BFR_SESSION_ID` is
  set. `BROWSERBASE_PROJECT_ID` is optional account configuration and is
  passed through when present.
- Local interactive mode is not a daily-use provider choice unless it gains an
  end-to-end implementation without additional secret sprawl.

## Browser Use Cloud

Browser Use Cloud requests require explicit hosted-browser opt-in and a cost cap:

```bash
browser-fetch-router interactive-browser \
  "Open https://example.com and report the page title" \
  --provider cloud \
  --allow-hosted-browser \
  --max-steps 10 \
  --max-cost-usd 0.25 \
  --json
```

Hosted providers (`browserbase`, `cloud`) require the caller's
`BFR_SESSION_ID`, one id per task, reused for every call in that task. When it
is unset the CLI would generate an id for its own process, which would give
every call a fresh session cap, so the hosted call is refused instead with
`usage_error / hosted_session_id_missing` (`error.env` is `BFR_SESSION_ID`,
exit code 64) before the cost ledger is touched.

The CLI applies `--max-cost-usd` as the per-call and per-session cap. Daily
hosted-browser spend is capped separately by
`BFR_HOSTED_BROWSER_DAILY_COST_CAP_USD`, defaulting to `5.0`, so one successful
hosted call does not block later fresh sessions for the rest of the day. Both
caps are kept in the cost store under the state directory
(`$HOME/.local/state/browser-fetch-router/cost.db`), not per machine:
processes with a different `HOME` each get their own. A session locked out of
hosted browsers can still make read-web's Parallel calls, which have their own
budget. Browser
Use Cloud does not expose a create-session `maxSteps` field; the CLI enforces
`--max-steps` by polling provider `stepCount` and stopping a nonterminal session
when the cap is reached.

Browser Use Cloud records provider-reported `total_cost_usd` when available.
Browserbase Stagehand does not currently report USD cost, so successful
Browserbase runs keep the conservative preflight reservation equal to
`--max-cost-usd`; this keeps session and daily hosted-browser caps enforceable.
If that reservation cannot be recorded (the cost ledger cannot be opened, or
its `cost.jsonl` audit mirror cannot be written or locked in time), no hosted
call is made: `tool_setup_failed / hosted_cost_controls_unavailable`.
`evidence.reason` says why:

- `mirror_lock_timeout`: another writer held the `cost.jsonl` lock for more
  than about 2 seconds. Retry later.
- `ledger_busy`: another process held the `cost.db` write lock, or the cost
  store's initialization lock, past its timeout. Retry later.
- `mirror_io_error`: `cost.jsonl` could not be written. Repair the state
  directory.
- `ledger_unavailable`: `cost.db` could not be opened, read or written.
  Repair the state directory.

If the ledger fails after a hosted call was dispatched (the reservation cannot
be released or settled to the reported cost), the session's paid calls are
disabled and the call returns `cost_cap_exceeded` with evidence
`reason: cost_record_failed`, `ledger_operation: release | settle` and
`ledger_failure_reason` (one of the four values above), or
`reservation_missing: true` when `settle` found no reservation row. For a
provider-reported overrun the session is disabled before its reservation is
released, so a failed release still leaves the session disabled and records
`reservation_release_failed: true` with `ledger_failure_reason` (the
reservation remains in SQLite if `release` failed before `COMMIT`, whereas a
post-`COMMIT` `cost.jsonl` mirror failure occurs after the SQLite row was
deleted). If the session cannot be disabled either, the call returns
`tool_setup_failed / hosted_cost_controls_unavailable` with evidence
`paid_call_dispatched: true`, `session_disabled: false`, `reason` (why the
disable failed, one of the four values above), `cost_cap_reason`
(`cost_record_failed` or `provider_reported_overrun`), plus either
`ledger_operation` and `ledger_failure_reason` / `reservation_missing` (for
`cost_record_failed`) or `reported_total_cost_usd` and `provider_evidence`
(for `provider_reported_overrun`).
Any reservation that was not released keeps counting against the session and
daily caps.

Secrets must come from documented environment variables or the user's local key
registry. They must not be stored in docs, adapters, tests, or plugin files.
