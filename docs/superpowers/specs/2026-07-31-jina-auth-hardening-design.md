# Jina Authentication and Read-Web Hardening Design

**Date:** 2026-07-31

**Status:** Approved

**Issue:** [#67 — Jina route fails with HTTP 401](https://github.com/seungpyoson/browser-fetch-router/issues/67)

## Problem

The generic `read-web` route sends requests to Jina Reader without credentials.
The provider adapter assumes anonymous Reader access will remain available and
maps every non-success response to the same provider-unavailable error. A Jina
401 therefore looks like a transient outage rather than an authentication
failure, and the router cannot use a configured Jina credential.

This remained latent because the Jina adapter has only a success-path test.
There are no tests for credential injection, authentication failures, or rate
limits.

## Goals

- Resolve `JINA_API_KEY` through the existing 1Password registry and
  `load-env` pipeline.
- Use authenticated Jina Reader requests automatically when the credential is
  configured, while preserving anonymous Reader access when it is absent.
- Classify authentication and rate-limit failures accurately.
- Report the local Jina credential state without exposing the credential.
- Prevent Jina credentials from appearing in audit evidence or diagnostics.
- Keep credential, transport, routing, audit, and lifecycle concerns in their
  existing shared modules.

## Non-goals

- Adding a second Jina-specific credential loader.
- Changing Jina account billing, auto-top-up, or token limits.
- Validating the Jina credential over the network during every `doctor` run.
- Adding a direct unauthenticated origin-fetch fallback to the router.
- Changing the routing order for X, Reddit, or interactive-browser providers.

## Credential Registry and Loading

The canonical registry remains `lib/key_registry.sh` in the sibling
`agent-config` repository.

Add one AI-provider entry beside the existing browser-provider credentials:

```text
JINA_API_KEY=ai:op://${__CLAUDE_KEYREG_VAULT_NAME}/jina-api/api-key
```

The 1Password item shown by the user is in the `Development` vault, is named
`jina-api`, and uses the field label `api-key`. The registry reference must use
that literal hyphenated field label. Existing `access-key` and `secret-key`
entries demonstrate that this is supported.

The registry requires callers to supply a vault explicitly. The loader's
registry adapter supplies `Development` by default, making the effective
reference `op://Development/jina-api/api-key`. Keeping the variable matches
existing entries and preserves the supported vault override.

`load_env.py` requires no provider-specific code. It:

1. Enumerates all names and references from `key_registry.sh`.
2. Validates references with a generic `op://` path grammar that permits
   hyphens.
3. Gives the resulting reference file to one atomic `op run` transaction.
4. Validates and replaces the credential cache without printing values.

The registry test fixture will include the exact Jina mapping. After the
canonical source is tested, it will be synchronized to the runtime registry
under `~/.claude/lib/key_registry.sh`, and `load-env` will refresh the cache.
Verification will inspect only whether `JINA_API_KEY` is present, never its
value.

## Credential-Use Policy

Jina Reader supports anonymous access, while authenticated requests consume
Jina account tokens and receive higher limits. A configured key represents the
operator's decision to use that account's free or prepaid token balance.

The router will therefore:

- send `Authorization: Bearer <credential>` when `JINA_API_KEY` is valid;
- continue anonymously when the variable is absent;
- treat blank or structurally invalid values as malformed configuration;
- not require the router-wide `--allow-paid` flag for Jina Reader.

It will not retry an authenticated failure anonymously. Such a retry could hide
an invalid or exhausted account configuration and produce inconsistent
behavior.

## Provider and Transport Behavior

The Jina adapter obtains the credential through the shared environment
allowlist and passes an optional authorization header to `SafeHttpClient`.
Credential handling does not move into the routing layer.

The existing transport guarantee remains in force: authorization is stripped
if a redirect crosses to a different host.

Response classification:

- `200`–`299`: return the Reader content.
- `401` or `403`: return a structured `quota_or_key_missing` failure with a
  Jina authentication error code and actionable message.
- `429`: return a structured `rate_limited` failure.
- Other `400`–`599`: retain the provider-unavailable classification.
- Transport and safety failures: retain their existing structured mappings.

No error evidence, message, log, or audit record may include the credential or
the complete Authorization header.

## Diagnostics

`doctor --json` will report an offline Jina credential state:

- `authenticated`: a structurally valid `JINA_API_KEY` is available;
- `anonymous`: the variable is absent;
- `malformed`: the variable exists but fails credential validation.

This describes local configuration, not remote validity. `doctor` will not make
a billable Reader request solely to validate the key.

## Audit Redaction

The audit redactor will recognize the current Jina credential prefix and
replace matching values in free text and modern-token scans. Synthetic
credential fixtures will exercise the redactor; tests and documentation will
never contain the real credential.

## Test Strategy

Implementation follows red-green-refactor:

1. Add failing registry tests for the exact Jina secret reference.
2. Add failing provider tests for authenticated and anonymous requests.
3. Add failing tests for malformed credentials and 401/403/429 mappings.
4. Add failing `doctor` tests for authenticated, anonymous, and malformed
   states.
5. Add failing audit-redaction tests for synthetic Jina credentials.
6. Implement the smallest changes that make each group pass.

Regression verification:

- targeted provider, diagnostics, audit, and registry tests;
- `python3 -m pytest tests/browser_fetch_router`;
- package installation into a temporary environment;
- `browser-fetch-router --help` outside the repository;
- a credential-presence-only cache check after `load-env`;
- one authenticated Reader smoke test, without printing request headers or the
  credential.

## Rollout and Failure Handling

The source registry is changed and tested before the runtime mirror. If
1Password or `load-env` is unavailable, the existing cache remains untouched
because refresh is atomic. Router changes can still be tested with synthetic
environment values, but live credential verification remains incomplete until
the 1Password desktop CLI integration is available.

If authenticated Jina requests still return 401 after refresh, the error will
now identify the problem as credential/account authentication rather than a
generic provider outage. The credential should then be rotated or inspected in
Jina's key manager; it must not be logged for diagnosis.
