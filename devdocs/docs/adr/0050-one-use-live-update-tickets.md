---
title: "ADR-0050: Live updates authenticate with one-use tickets"
sidebar_label: "0050: One-use live-update tickets"
sidebar_position: 50
sidebar_custom_props:
  area: "Accounts and access"
description: Why live-update connections authenticate with tickets that can be used only once.
---

# ADR-0050: Live updates authenticate with one-use tickets

- **Status:** Accepted
- **Date:** 2026-10-26
- **Deciders:** Project maintainers

## Context

The clients keep their screens current through one Server-Sent Events stream, `GET /events`.
The server sends short "this resource changed, refetch it" hints for the account and its
families; it never sends record content on the stream.

The browser's `EventSource` API can't set an `Authorization` header, so the stream's credential
has to travel in the query string, and query strings end up in proxy and server access logs.
Since July 2026 the client had therefore minted a separate stream ticket with an authenticated
`POST /events/ticket` and passed that instead of its access token. That ticket was a signed
token valid for 60 seconds and scoped to the stream.

A 60-second signed token is still a bearer credential. It carried the account's version and
device, so a password change or a device sign-out ended it, but anyone who read it from a log
within that minute could open their own stream with it, as many times as they liked. The server
kept no record of the ticket, so it couldn't refuse a second use. Once server-side sessions
existed ([ADR-0046](/adr/0046-server-side-sessions)), the stream could be tied to one live
session and one use.

## Options considered

### Keep the short-lived signed ticket

No storage, and the exposure window is short. It stays reusable within that window.

### Switch to WebSockets

A WebSocket handshake can't carry custom headers from a browser either, so the credential
problem is the same, with a heavier protocol for one-way hints.

### A one-use opaque ticket, stored as a hash and bound to the session

The server stores only a hash of a random ticket, with the session it was issued for. Opening
the stream consumes it. A logged ticket is useless once the real client has used it.

## Decision

We admit the live-update stream only with a one-use, session-bound ticket.

- [`POST /events/ticket`](gh:app/api/events.py#events_ticket), authenticated with the normal bearer,
  returns a random ticket (`secrets.token_urlsafe(32)`). The server stores only its hash and the
  session authority it was issued under, and commits before answering.
- `GET /events?ticket=…` consumes the ticket at most once, within 60 seconds of issue, and only
  while that session is still current
  ([`consume_ticket`](gh:app/services/sse_tickets.py#consume_ticket)). Every reconnect mints a new ticket.
- A stream ticket can't be anything else, and nothing else can open a stream: `?token=` and every
  JWT are refused with one fixed answer, which is never treated as a sign-out.
- An open stream repeats the session check before forwarding a hint and on every 20-second
  heartbeat, and intersects the families it was admitted for with the account's current
  memberships. A family the account has left stops at once; a family it has joined closes the
  stream after a `profile` hint, so the client reconnects with the new scope.
- No database connection is held while the stream waits or sends.

## Consequences

- A ticket copied from a log can't open a stream once the client has used it, and can't outlive
  the session it came from.
- The ticket table is small and short-lived; rows are deleted once they are well past expiry.
- Live updates need a server-side session. In `DM_SESSION_MODE=prepare`, and for personal access
  tokens, minting answers `503` and there are no live hints; screens still load and refetch
  through the ordinary API.
- Each reconnect costs one extra authenticated request.

Related: [ADR-0009](/adr/0009-capability-tokens-stored-hashed) (tokens stored only as hashes).

## Where it lives

- [`app/api/events.py`](gh:app/api/events.py): the ticket route and the stream
- [`app/services/sse_tickets.py`](gh:app/services/sse_tickets.py): issue, consume and re-check
- [`app/models/sse_ticket.py`](gh:app/models/sse_ticket.py)
- [`tests/test_sse_tickets.py`](gh:tests/test_sse_tickets.py), [`tests/test_sse_tickets_pg.py`](gh:tests/test_sse_tickets_pg.py)
