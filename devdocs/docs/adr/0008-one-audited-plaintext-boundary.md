---
title: "ADR-0008: Plaintext only through open_family_cipher"
sidebar_label: "0008: One audited plaintext boundary"
sidebar_position: 8
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why plaintext is reachable only through one audited, locked, per-family boundary function."
---

# ADR-0008: Plaintext only through `open_family_cipher`

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

The server holds the keys ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)), so the
question that matters for privacy is not whether the server can decrypt but **when**, **for
whom** and **on whose behalf**. If any module could unwrap a family's data key, nobody could
say which code reads medical data, a background job could read everything by accident, and an
audit trail would be optional.

The first commit created `app/security/boundary.py` with the docstring "This is the ONLY
sanctioned path to plaintext family data", and `app/security/principal.py`, which attributes
every unwrap to a user or to a named background worker "under explicit, audited grants rather
than an ambient 'the app can read anything' capability".

## Options considered

### Unwrap wherever it is needed

Each service asks the KMS for a key when it needs one. This is the least code, and it makes
decryption impossible to inventory or audit consistently.

### Decrypt in the data layer, transparently

An ORM type that encrypts on write and decrypts on read hides cryptography from feature code.
It also hides decryption from reviewers: every query that loads a row decrypts it, including
background jobs that never needed the content, and there is no natural place to record why.

### One explicit, scoped, audited boundary (chosen)

A single function that unwraps one family's key for one block of work, records the access,
and destroys the key when the block ends. Feature code must ask for it by name and give a
reason.

## Decision

We allow plaintext only inside **`open_family_cipher(session, family_id, principal, reason=…)`**,
an async context manager. Opening it:

1. takes the family's crypto lock: exclusive for writers, shared for read-only leases
   (`for_write=False`), so a rotation or compaction never interleaves with a reader or writer
2. loads the family's wrapped DEK and asks the KMS to unwrap it with the AAD
   `family:<family_id>`
3. writes a **`key_unwrap` audit row** with the principal's type and id and the family. The
   caller's `reason` is not stored: the audit writer keeps a fixed text, or the number of unwraps
   when several in one request are folded into one row, so the row says which principal, which
   family and when, not why
4. yields a `FamilyCipher` bound to that session and transaction

When the block exits, the cipher zeroes its copy of the DEK and becomes unusable. A commit,
a rollback or closing the session also invalidates it. `family_cipher_scope` lets a caller
that already holds the right family's open cipher pass it down instead of opening a second
one, and refuses another family's cipher.

Principals are either a user (from an authenticated session) or a named worker such as
`reminders`, `document-parser`, `measurement-compaction` or `integrations`. Code must not
return the cipher out of the block or store it on long-lived state. The `FamilyCipher`
docstring forbids constructing one outside the boundary; the one exception is the per-share
content key described below.

## Consequences

- **Decryption is reviewable.** A search for `open_family_cipher` and `family_cipher_scope`
  lists every place that reads medical content. New code that reads or writes medical fields
  goes through the boundary.
- **Every access leaves an audit row.** A live request opens the boundary many times, so the
  per-request `key_unwrap` rows are folded into one aggregated row for that request. Worker
  jobs write their own rows under their worker names.
- **Keys live briefly.** The DEK exists in process memory only for the block. Python cannot
  promise no copy survives (OpenSSL keeps its own while a cipher object exists), but the
  long-lived copy is overwritten.
- **The boundary grew locks.** The first version unwrapped, audited and yielded. Per-family
  crypto locks arrived with measurement compaction on 2026-07-07
  ([ADR-0026](/adr/0026-measurement-compaction)), and read leases later moved to a shared
  mode ([ADR-0054](/adr/0054-shared-crypto-read-locks)). Because a shared lock is never
  upgraded, a transaction that reads and then writes must open its write lease first. Slow work (scanning, parsing, embedding,
  model calls, password and recovery key derivation) runs outside family crypto locks, then
  the result is applied under the lock after re-checking that nothing changed.
- **Some key handling sits beside the boundary.** Operator key commands in the security
  package unwrap DEKs directly: `rewrap-master` re-wraps them under a new master key without
  decrypting any field, and backup restore reconstructs a DEK from the recovery phrase
  ([ADR-0010](/adr/0010-recovery-phrase-for-backups)), audited as `key_rewrap_recovery`.
  Cross-family sharing encrypts a shared record under a one-time content key, which is
  wrapped under each family's DEK and unwrapped only inside the boundary.
- **The boundary is a convention enforced by review and tests, not by the language.** Python
  cannot stop a module from importing the KMS. The design principles allow no exception
  without an update to the security notes.
- **Revisit if** per-request unwrap grants (the KMS refusing unwraps that no live request
  asked for) become feasible. That would turn part of this convention into an enforced limit.

## Where it lives

- [`app/security/boundary.py`](gh:app/security/boundary.py#open_family_cipher): `open_family_cipher`,
  `family_cipher_scope` and `validate_family_cipher`
- [`app/security/envelope.py`](gh:app/security/envelope.py#FamilyCipher): `FamilyCipher`, its lease
  and `close`
- [`app/security/principal.py`](gh:app/security/principal.py): user and worker principals
- [`app/security/locks.py`](gh:app/security/locks.py): the exclusive and shared family
  crypto locks
- [`app/audit/log.py`](gh:app/audit/log.py): `record_audit`
- [`tests/test_family_crypto_read_locks_pg.py`](gh:tests/test_family_crypto_read_locks_pg.py)
  and [`tests/test_family_crypto_transactions.py`](gh:tests/test_family_crypto_transactions.py)
