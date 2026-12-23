---
title: "ADR-0009: Capability tokens are stored only as hashes"
sidebar_label: "0009: Hashed capability tokens"
sidebar_position: 9
sidebar_custom_props:
  area: "Accounts and access"
description: "Why share links, invitations and other capability tokens are stored only as SHA-256 digests."
---

# ADR-0009: Capability tokens are stored only as hashes

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

Some DossierMD features hand out a link that works without signing in: a document or
collection share link, a physician report link, an invitation to join a family. Whoever holds
the link holds the access. These are **capability tokens**: the secret in the URL is the
credential.

If those tokens sit in the database as issued, anyone who reads the database (a leaked dump, a
backup copied to the wrong place, an operator browsing a table, a SQL injection) can open every
live link. The first commit's `app/services/share_link.py` already avoided that: `hash_token`
"Store[s] only a one-way hash of a capability token, so a DB leak yields no working links. The
raw token (shown to the creator once) is never persisted." Physician report links used the same
function from the start. Invitation tokens were still stored as issued and moved to hashes on
2026-07-07.

## Options considered

### Store the raw token

Lets the app show the link again later and makes lookup trivial. A read of the database is then
equivalent to holding every link.

### Encrypt the token under a server key

Keeps the link recoverable for display while protecting a database dump. But anyone with the
key and the database recovers every token, and display of an old link is a convenience, not a
need: the creator can make a new one.

### Store a hash, return the raw token once (chosen)

The server keeps only a digest. A request presents the raw token, the server hashes it and
looks the digest up. Nothing in the database can be turned back into a working link.

## Decision

We generate capability tokens from the operating system's secure random source, usually
`secrets.token_urlsafe(32)` (256 bits), and store **only their SHA-256 digest** (hex). The raw
token is returned once, in the response that creates it, and the client shows it to the
creator. Later lookups hash the presented value and match the digest.

A fast hash is enough because the input has 256 bits of entropy: there is nothing to brute
force. Where a human-chosen or short secret sits beside a token, it gets a slow or keyed hash
instead. An optional share-link password is hashed with salted Argon2id, and email
verification codes are matched with an HMAC under a server key.

The rule now covers every token that grants access by possession: document and collection
share links, report links, invitations and their resends, intake links, personal access
tokens for the public API (prefixed `dmk_`), MCP connector tokens, live-update tickets, and
others. It is one of the security invariants in the repository's root guidance.

## Consequences

- **A database dump opens no links.** Digests cannot be turned into working URLs.
- **A lost link cannot be shown again.** The creator makes a new link and revokes the old one.
- **Lookup stays cheap.** One equality match on the digest, with no slow hash per request.
- **Public responses need care beyond the hash.** Because a capability URL can be forwarded,
  the unauthenticated endpoints that serve it send `cache-control: no-store`, serve only a safe
  list of inline types and refuse to trust the uploaded MIME type for active content.
- **One deliberate exception.** An Email-in forwarding address contains a token, and the user
  needs to see their address again. Its lookup still uses a SHA-256 digest, but the token is also
  kept KMS-wrapped (AAD `inbound_address:<id>`) so the app can display it. A database dump
  alone does not reveal it. The address only lets mail be staged for review, never read or
  filed ([ADR-0037](/adr/0037-email-in)).
- **Revisit if** a token type needs to be shown again routinely. The Email-in pattern is the
  model: hash for lookup, KMS-wrap for display, and document why.

## Where it lives

- [`app/services/share_link.py`](gh:app/services/share_link.py#hash_token): `hash_token` and the
  Argon2id share-link password
- [`app/services/report_share.py`](gh:app/services/report_share.py): report links
- [`app/api/units.py`](gh:app/api/units.py#invite_member): invitations store only the hash
- [`app/services/api_key.py`](gh:app/services/api_key.py#hash_token): personal access tokens
- [`app/services/inbound_mail/addresses.py`](gh:app/services/inbound_mail/addresses.py): the
  Email-in address exception
- [`tests/test_share_links.py`](gh:tests/test_share_links.py): link lifecycle, expiry and
  unknown tokens
