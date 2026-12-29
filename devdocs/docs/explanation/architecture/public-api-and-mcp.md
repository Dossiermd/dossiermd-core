---
title: "The public API and MCP servers"
sidebar_label: "Public API and MCP"
sidebar_position: 9
description: "The token-authenticated /api/v1 for people's own scripts and tools, the MCP server for AI assistants, and the Home Assistant integration that uses them."
---

# The public API and MCP servers

Besides its own apps, DossierMD offers two ways for other software to reach a person's data with
their permission: the public developer API at `/api/v1`, and a Model Context Protocol (MCP) server
for AI assistants. This page explains how both are built on top of the internal API, what limits
them, and how the Home Assistant integration uses the public API. It is for integrators, for
self-hosters deciding whether to turn these on, and for reviewers checking what an outside tool
can reach.

The endpoint-by-endpoint reference for `/api/v1` is the public API reference on the DossierMD
website. This page covers the architecture behind it.

## Two APIs over one core

```mermaid
flowchart LR
  apps["DossierMD apps"]
  tools["Scripts and Home Assistant"]
  assistant["AI assistant"]
  internal["Internal API: session auth"]
  v1["/api/v1: token auth"]
  mcp["/api/v1/mcp: patient MCP"]
  services["Shared endpoint code and services"]
  apps --> internal
  tools --> v1
  assistant --> mcp
  internal --> services
  v1 --> services
  mcp --> services
```

The internal API is what the web, Android and iOS apps use. Its contract is `openapi.json` at
the repository root, and it can change whenever all the clients change with it
([the API contract](../design/api-contract.md)).

The public API is a **separate FastAPI application** mounted at `/api/v1`
([`app/api/v1/`](gh:app/api/v1/)). It has its own OpenAPI document, versioned on its own, so
internal changes do not break integrators. Its handlers are thin adapters: each authenticates
the caller and then calls the same endpoint function or service the internal routes use. There is
no second write path, so encryption, audit and live updates behave exactly as they do for the
apps. Where the public view must differ, mainly to keep private (Tier 2) rows out, the adapter
uses a small dedicated read path instead ([ADR-0029](/adr/0029-public-api-with-personal-access-tokens)).

## The public developer API

### What it exposes

The surface is deliberately small: who am I (`/whoami`), the family's people, measurements
(including bulk writes and a "latest reading of every series" read), records, documents (list,
download and upload), labs, supplements and medications (including logging a dose), and calendar
events. A document download that is a photo leaves without its location and device metadata,
and an image that cannot be cleaned answers `409` instead of being sent with it (see
[shared photos](../security/sharing-and-links.md#shared-photos-carry-no-location-or-device-metadata)).
Errors use one stable shape, `{"error": {"code": "...", "message": "..."}}`. Every
operation, with its fields and the scope it needs, is in the
[HTTP API reference](/reference/api/dossiermd-api).

### Personal access tokens

A person mints a token in the web app under Settings → Advanced → Developer, or under
Settings → Advanced → API keys on Android and iOS. The token:

- starts with `dmk_` and is sent as `Authorization: Bearer dmk_...`
- is shown once, and stored only as a SHA-256 hash
  ([`app/services/api_key.py`](gh:app/services/api_key.py))
- is bound to **one family**, chosen when it is minted
- carries **scopes** from the registry in
  [`app/services/api_scopes.py`](gh:app/services/api_scopes.py): `profile:read`, and read or
  write scopes for measurements, records, documents, labs, supplements and events. `read` and
  `write` are shortcuts, and `write` includes `read`.

Minting asks the person to prove their current password, plus their second factor (an
authenticator code or a passkey) if the account has one. A `viewer` in the family can only ever
hold read scopes.

The server has no key of its own to serve a script with. The request that mints the token carries
the family's standard key, and the server stores a copy of it wrapped under a key derived from
the token. Each API call opens that copy with the token it presents. The token never carries the
key for private items, and revoking it deletes the wrapped copy. While the token exists, whoever
holds it, and the server whenever it is used, can open the family's standard records
([the encryption model](../security/encryption-model.md#how-a-key-reaches-the-server)). The mint
request can also ask for a write-only token (`dmk_wo_...`). It carries no key: what it writes is
encrypted to the family's public key, it cannot read anything back, and the next request that
carries a key folds its writes into the family's records.

Every call goes through `resolve_api_caller` and `require_scope` in
[`app/deps.py`](gh:app/deps.py). Three things must hold: the token's family still has the
`public_api` flag on, the feature behind the scope (measurements, documents, labs) is on for that
family, and the token holds the scope. Tokens deliberately survive "sign out everywhere", because
they belong to scripts rather than devices. A password change or reset, account recovery, an
email change and closing the account revoke them all. A revocation never waits for reads: a
read that has already passed its token check still gets its answer, and every later request is refused.

Per-token rate limits apply, and the worker rolls usage counters into a daily table each night so
the operator console can show API use.

## The MCP servers

MCP is a protocol that lets an AI assistant call tools on a server. DossierMD runs one MCP
server for patients, off by default and without a model of its own: the assistant brings its own
model, and DossierMD only answers tool calls ([ADR-0055](/adr/0055-mcp-servers-behind-flags)).

### The shared core

[`app/mcp/`](gh:app/mcp/) is a small in-house implementation of the stateless part of MCP's
Streamable HTTP transport. It is not built on the MCP SDK, so the usual route policy, rate limits
and access log apply to it like any other route.

- **Transport.** JSON-RPC 2.0 over `POST` only, with JSON responses; no server-sent events and no
  sessions. Batches are refused, and bodies are capped at 256 KiB.
- **Tools and prompts carry a scope.** A client sees only the tools its credential's scopes
  allow. A hidden tool answers "Unknown tool", the same as one that does not exist.
- **Each tool call runs in a database savepoint.** A refusal or an error rolls it back, and its
  text is never returned; refusals use a closed list of codes.
- **User text is fenced.** Every string a person or an attacker could have written (names, titles,
  notes, document names) is wrapped in fixed markers on the way out, so an assistant can tell
  data from instructions.
- **Writes are two-step.** A write tool first returns a preview, signed with a key derived from
  the server's secret. The assistant must send the same entry back, with the signature and an
  idempotency key, within ten minutes to confirm it. Once an entry is saved, sending it again with
  the same key answers that it is already saved, however old the preview is, and writes nothing. An entry
  sent without a time counts as the same one for an hour.

[`tests/test_mcp_realm_guard.py`](gh:tests/test_mcp_realm_guard.py) checks the imports: the
shared core and the patient server import nothing from the operator console or the
security-operations code. The patient server's credential is refused everywhere else.

### The patient connector

The patient server ([`app/mcp_patient/`](gh:app/mcp_patient/)) answers `POST /api/v1/mcp`.
It is enabled per family by the `mcp_connector` flag, which defaults to off, together with
`public_api`. When it is off, the endpoint and its OAuth routes answer 404.

An assistant connects in one of two ways:

- **A connector token** (`dmc_...`) that the person mints on the AI assistants page, valid for 30,
  90 or 365 days.
- **OAuth 2.1** with PKCE, dynamic client registration and discovery documents under
  `/.well-known/`. The person approves the connection on a consent page in the web app, which
  names the assistant and the host the data will go to.

Each approval makes its own connection. If two accounts of the same assistant sign in for the same
family, or one account signs in again, each sign-in has the access approved for it. Removing a
connection, disconnecting in the assistant or using a refresh token twice ends that sign-in only.
The AI assistants page lists every sign-in with the time it was made, and the consent page says
when the family is already connected to the same host. A sign-in whose tokens have all ended is no
longer listed and does not count towards the limit of 25 connections.

Minting and approving both ask the person to confirm their identity again. Tokens are stored as
digests, and revoking access ends the grant. The connection
carries its own wrapped copy of the standard key, as a personal access token does, and never the
key for private items; turning on strict mode revokes it. The same events that revoke personal access tokens
end every assistant grant. The daily retention job deletes a token 30 days after it was revoked,
replaced or expired, a revoked grant 30 days after revocation, and a grant left with no token once it
is 30 days old.

The tools read people, measurements (summaries and series), labs, records, medications, events,
sleep, exercise and document metadata, and offer search. Three write tools (`log_measurement`,
`log_dose` and `add_event`) use the preview-and-confirm handshake and go through the same
quick-log services the apps use. Readings an assistant writes are labelled with the source
`assistant` and the assistant's name. Some areas are never exposed: cycle and reproductive data,
the journal, genetics, insurance, intake forms, the inbox, support and document contents.

Private data never leaves. The patient tools use the same private-filtered reads as `/api/v1`,
which drop Tier 2 and `exclude_from_processing` rows in SQL before any count, limit, search hit
or decryption ([AI and data egress](../security/ai-and-data-egress.md)). Every tool call and
prompt writes one `mcp_tool` audit row with the tool name and the outcome.

### The bridge for desktop assistants

Some assistants only start local programs and cannot call an HTTP endpoint.
[`integrations/mcp/dossiermd_mcp_bridge.py`](gh:integrations/mcp/dossiermd_mcp_bridge.py) is a
standard-library Python relay for them: it reads one JSON-RPC message per line from standard
input and posts it to `DOSSIERMD_MCP_URL` with the token in `DOSSIERMD_MCP_TOKEN`. It holds
exactly one credential, refuses plain `http` except to the local machine, and never follows a
redirect, so the token is never sent to another host.

## Example client: Home Assistant

[`integrations/home-assistant/`](gh:integrations/home-assistant/) is a custom integration that
brings a family into Home Assistant: the latest readings as sensors, appointments as a calendar,
and today's medication doses as a to-do list. With a write-scoped token it also pushes readings
from the scales, cuffs and thermometers that Home Assistant already talks to into the record. It
is a plain client of `/api/v1` and adds no new authentication path or trust model:

- It authenticates with a personal access token, and calls `/api/v1/whoami` to learn the token's
  scopes. It hides any entity the token cannot serve, rather than showing controls that fail.
- It polls `GET /api/v1/measurements/latest`, which returns the newest reading of every series in
  one call. A windowed read would decrypt a dense series' whole history on every poll.
- It sends an `Idempotency-Key` on writes, because automations can fire twice.
- It treats a 401 as a dead token that needs re-authentication, and a 403 as a token without that
  scope, which it skips. It backs off on 429.

Its metric map in `custom_components/dossiermd/const.py` mirrors the backend's metric types, and
[`tests/test_home_assistant_integration.py`](gh:tests/test_home_assistant_integration.py) fails
when the backend gains a metric the integration cannot label.

## Related

- [Make your first API call](../../tutorials/first-api-call.mdx): create a token and read and write one reading
- [Find your API address](../../how-to/integrating/find-your-api-address.md)
- [Handle errors and status codes](../../how-to/integrating/handle-errors.mdx), [Work within rate limits](../../how-to/integrating/stay-within-rate-limits.mdx), [Read long lists](../../how-to/integrating/read-long-lists.mdx) and [Make writes safe to retry](../../how-to/integrating/retry-writes-safely.mdx)
- [Connect an AI assistant](../../how-to/integrating/connect-an-ai-assistant.md)
- [Set up the Home Assistant integration](../../how-to/integrating/set-up-home-assistant.md)
