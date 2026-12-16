---
title: "ADR-0029: A public /api/v1 with personal access tokens"
sidebar_label: "0029: Public API with personal access tokens"
sidebar_position: 29
sidebar_custom_props:
  area: "Accounts and access"
description: Why DossierMD offers a separate, versioned /api/v1 for scripts and integrations, authenticated with personal access tokens.
---

# ADR-0029: A public `/api/v1` with personal access tokens

- **Status:** Accepted
- **Date:** 2026-07-14
- **Deciders:** Project maintainers

## Context

The backend is API-first ([ADR-0001](/adr/0001-api-first-fastapi-backend)), but that API
is the internal contract of DossierMD's own clients. It changes whenever a screen changes,
it authenticates with interactive sessions, and its shape is tuned for the apps. Patients
who run their own scripts, dashboards or home-automation setups wanted a way to read their
own data and push readings from their own devices.

Handing them a session token, or telling them to call the internal routes, would have
three problems. A session carries every permission the person has, in every family they
belong to. Internal routes change without notice. And a script that holds a session is
indistinguishable from the person's phone, so it can't be limited or revoked on its own.

## Options considered

### Document the internal API and let scripts use sessions

No new code. No stability promise, no narrow permissions, and a leaked script credential is
a full account takeover until the person signs out everywhere.

### OAuth 2.0 for third-party apps first

The standard for delegating access to other people's apps. It needs client registration,
consent screens and redirect handling, which is a lot of machinery for a person automating
their own data. (An OAuth flow was added later for the assistant connector; see
[ADR-0055](/adr/0055-mcp-servers-behind-flags).)

### A separate, curated API with personal access tokens

A small, versioned surface, authenticated by tokens the person mints for themselves, each
limited to one family and a set of scopes.

## Decision

We publish a separate developer API at `/api/v1`, authenticated with personal access
tokens (PATs).

- **A separate sub-app.** `/api/v1` is its own FastAPI application, mounted in
  `app/main.py`, with its own OpenAPI document. Its contract is decoupled from the internal
  `openapi.json` the clients are generated from
  ([ADR-0016](/adr/0016-openapi-contract-and-codegen)), so internal changes don't break
  integrations.
- **Thin adapters, one write path.** Each v1 handler authenticates the token, then calls
  the same endpoint function the session routers use, so encryption, audit and live updates
  are reused rather than duplicated. Where Tier-2 filtering must differ from the in-app
  view (records and supplements), v1 has its own small read path that leaves out
  `exclude_from_processing` items ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)).
  Document lists leave private documents out too, and a private document can't be
  downloaded through v1.
- **Personal access tokens.** A token is `dmk_` followed by 32 random bytes, URL-safe
  encoded. Only its SHA-256 hash
  is stored, with the last four characters for display; the raw value is shown once
  ([ADR-0009](/adr/0009-capability-tokens-stored-hashed)). Each token is bound to one
  family, chosen at mint time, and the API resolves the family from the token, never from a
  caller-supplied id. Tokens carry scopes from one registry (`profile:read`,
  `measurements:read`, `measurements:write`, `documents:read` and so on), can be marked
  read-only, can expire, and are rate-limited per token.
- **Revocation follows account security, not sessions.** PATs are meant to outlive a
  sign-in, so "sign out everywhere" keeps them. Password change or reset, account recovery,
  email change and account closure revoke them all.
- **Behind a flag.** The whole surface sits behind the `public_api` operator flag
  ([ADR-0015](/adr/0015-operator-feature-flags)).

## Consequences

- People can automate their own data with a credential that can do much less than their
  account, and that they can revoke on its own. The Home Assistant integration in
  `integrations/` is built entirely on this surface.
- Every new resource on `/api/v1` needs a scope in `API_SCOPES`, a thin adapter, and a
  decision about Tier-2. Scopes are coarse (per domain) on purpose.
- Two API documents exist. Contributors must remember that the public one carries a
  stability promise the internal one does not.
- Because the API has its own app, request state on the parent app is not available to v1
  handlers; shared state lives in `app/api/v1/state.py`.
- PAT tables are credentials and metadata, not health data, so they are excluded from
  backups and archives. A restored family needs new tokens.
- **Revisit if** third parties start building apps for other people's data. That is a
  delegation problem, better served by OAuth with consent, than by personal tokens.

## Where it lives

- [app/api/v1/](gh:app/api/v1/): the sub-app and its adapters
- [app/main.py](gh:app/main.py): where `/api/v1` is mounted
- [app/models/api_key.py](gh:app/models/api_key.py): `PersonalAccessToken` and usage rows
- [app/services/api_key.py](gh:app/services/api_key.py): mint, resolve, revoke, rate limits
- [app/services/api_scopes.py](gh:app/services/api_scopes.py): the scope registry
- [app/deps.py](gh:app/deps.py): `resolve_api_caller` and `require_scope`
- [tests/test_api_keys.py](gh:tests/test_api_keys.py)
- [integrations/](gh:integrations/): the Home Assistant plugin, a pure `/api/v1` client
- [The public API and MCP servers](../explanation/architecture/public-api-and-mcp.md)
