---
title: "ADR-0059: A custody mode with no standing family key on the server"
sidebar_label: "0059: No standing family key"
sidebar_position: 59
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why a family's keys can be held by its members' devices and reach the server only on their own requests, what that protects, and the limits we accept."
---

# ADR-0059: A custody mode with no standing family key on the server

- **Status:** Accepted (it is the only custody, and `DM_TNO_MODE` is gone, since [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-11-30
- **Deciders:** Project owner and maintainers

## Context

Under [ADR-0004](/adr/0004-per-family-envelope-encryption),
[ADR-0005](/adr/0005-server-held-keys-not-end-to-end) and
[ADR-0032](/adr/0032-kms-sidecar), every family's data key is stored wrapped under the
installation's master key. The key service limits and logs unwraps, but it will perform
one for any family when the API or worker asks. Someone who can run code in the API can
therefore ask for the key of a family that is not signed in, slowly enough to stay under
the alarms. A stolen database also held password hashes that can be attacked offline, and
some clinical labels in plain text (analyte names, panel types, file names).

The other extreme, moving all data and computation to the client, would discard the
server features that need to read data: rollups, search, reports, emergency access, the
public API and the portable archive. It would also need a second implementation of every
feature on each client.

## Options considered

### Option A: keep standing wrapped keys and tighten detection

The least work. It leaves one request away from every family's key anyone who controls
the API, including families nobody is using.

### Option B: full client-side storage and computation

The strongest isolation for a signed-in session. It removes or rewrites most server
features and makes every client hold and sync the whole data set.

### Option C: no standing family key; keys arrive with the member's request (chosen)

Keep the one audited path to plaintext
([`open_family_cipher`](gh:app/security/boundary.py)) and the relational schema. Remove
the server's standing copy of the family key. A member's device holds the keys and sends
the one a request needs, sealed to a short-lived server key. Work that runs with nobody
signed in encrypts to the family's public key and cannot read back.

## Decision

We add a custody mode, `tno_v3`, for families created under `DM_TNO_MODE=enforce`, and
require that setting in production and staging. A family created under the custody of
ADR-0005 cannot be opened while `enforce` is set, and there is no conversion from one
custody to the other yet: an installation that holds such families runs `compat`, which
production and staging refuse.

1. **Sign-in does not send the password.** Sign-in follows the structure of OPAQUE
   (RFC 9807) with P-256 and SHA-256: the key service evaluates a per-user oblivious
   function, and the client stretches the result with Argon2id (19,456 KiB of memory, 2
   passes, 1 lane) to derive the key that unwraps its vault keys. Our implementation
   uses its own label in one hashing step of the oblivious function, so it does not
   interoperate with other RFC 9807 or RFC 9497 implementations and has not been run
   against those RFCs' published test vectors. It is checked against our own
   cross-platform vectors
   ([`tests/fixtures/tno_crypto_vectors_v1.json`](gh:tests/fixtures/tno_crypto_vectors_v1.json)).
2. **Keys come with the request.** A request from a signed-in member carries the
   family's standard key, sealed to an hourly key pair that the key service generates in
   memory and signs. The key for private records is sent only when a request needs it.
   The server holds the key in memory for that request. A personal access token or an
   AI-assistant connector token carries its own copy of the standard key, wrapped under a
   key derived from the token.
3. **The key service refuses family keys.** With `DM_TNO_MODE=enforce` it will not wrap
   or unwrap in the `family` namespace. It still serves authenticator-app secrets, Email
   in address tokens and connector credentials, which are not family keys.
4. **Background writers hold no read key for stored records.** Email in, connector syncs
   and write-only API tokens encrypt to the family's public key (X-Wing: ML-KEM-768 with
   X25519). The batches are folded into the family's records the next time a member
   unlocks. They still see what they write: a connector sees the readings it pulls, and
   the worker opens forwarded mail staged for it. A keyless write cannot replace stored
   readings, except that a connector may replace its own earlier readings when the
   provider corrects them.
5. **Claimed diary text is encrypted on the device.** The server refuses it in plain
   text and cannot restore it through any recovery path.
6. **Recovery is on by default where a recovery service runs.** With the 72-hour
   recovery service configured, a recovery copy of the family's standard keys is sealed
   to that service's public key. The service times the waiting period on its own clock
   and store, emails the owner a cancel link over its own mail connection, and in
   production refuses to start a hold it cannot announce. The key for private records
   and the diary key are never escrowed. A person can turn the escrow off (strict mode).
7. **Clients check the server's keys, on first use for now.** Each client can hold pins
   for the key that signs the hourly keys and for the recovery service's key. The
   shipped pin file ([`shared/tno-pins.json`](gh:shared/tno-pins.json)) has no values
   yet, so a client accepts the keys it first sees and asks the person to confirm a
   change. A pin protects only once it is filled in.
8. **No hardware-attestation claim.** An earlier attestation badge was removed. Nothing
   here verifies what hardware or software the server runs.

## Consequences

What becomes better:

- A copy of the database, the file store or a backup holds no key that opens a `tno_v3`
  family's standard or private records, and no conventional password hash. It does hold
  each login's sign-in record, which supports offline password guessing for anyone who
  also has the key service's per-user key. The first point holds for standard records
  only where no recovery escrow exists; see below.
- Someone who controls the API cannot ask the key service for the key of a family that
  is not making requests. A family's records are readable to them only while a key for it
  is in reach: a member's request, a personal access token or assistant connector token
  in use, a worker ticket (up to 30 minutes old), or the recovery escrow. Metadata is
  readable at any time.
- Server-computed features keep working, because the server still reads data during a
  member's request.

Limits we accept:

- **Signed-in sessions are exposed to a compromised API.** A request carries its key
  into the API's memory. Someone who controls the API while a member is using it can
  read what that key opens, and can keep the key.
- **The default recovery escrow is a standing key for standard records.** Whoever holds
  the recovery service's seed and a family's escrow blob can open that family's standard
  keys without waiting. The waiting period and the warning email protect against a
  compromised API, not against the recovery service's own operator. Strict mode removes
  the escrow, and with it this way back in.
- **Much metadata stays readable.** Clinical labels listed in the context above, file
  names and member names are now encrypted. Dates, record types, units, counts, sizes
  and relationships between rows are not.
- **Row-level security is defence in depth, and not yet in force.** Policies restrict a
  database role that does not own the tables to the families named in a transaction
  setting. No shipped configuration runs the application under such a role, and a role
  that can run its own SQL can set that list itself.
- **The outbound connection guard only logs by default** and runs inside the process it
  watches. Outbound limits belong at the network.
- **The host can read memory.** A compromised host or hypervisor sees every key a
  request brings.
- **Worker tickets need separate key-service tokens.** The worker's ticket keys go to
  the worker's own token only, so an installation with one shared token cannot run
  background work on `tno_v3` families.

Work this leaves open: a conversion for families under the older custody, moving the
remaining metadata into ciphertext, a separate decryption service so the API never holds
a key, filled-in key pins, and running the application under the restricted database
role.
