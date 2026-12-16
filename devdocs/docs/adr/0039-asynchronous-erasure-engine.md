---
title: "ADR-0039: Erasure cuts access at once, deletes asynchronously, and survives a restore"
sidebar_label: "0039: Asynchronous erasure engine"
sidebar_position: 39
sidebar_custom_props:
  area: "Backup, export and erasure"
description: Why erasure removes access at once, deletes data in the background, and is applied again after a restore.
---

# ADR-0039: Erasure cuts access at once, deletes asynchronously, and survives a restore

- **Status:** Accepted
- **Date:** 2026-10-06
- **Deciders:** Project maintainers

## Context

People must be able to delete their data: a whole family, one person in it, or their own
login. Before October 2026, deletion ran inside the request that asked for it. That had
three problems.

- Size. A family with years of CGM readings, documents and stored files can't be
  deleted reliably inside one HTTP request. A timeout half-way leaves some data gone and
  some not, with no record of what remains.
- Side effects outside the database. Erasure also has to remove files from blob storage,
  cancel a billing subscription and disconnect device feeds. Those calls can fail and need
  retrying.
- Restores. Backups are a core feature ([ADR-0013](/adr/0013-backup-and-export-are-first-class)).
  If an operator restores the database from a backup taken before an erasure, the erased
  data comes back. Nothing in the restored database remembers that it was supposed to be
  gone.

The engine landed on 2026-10-06, together with self-service leaving of a shared family with a
choice of what stays (building on [ADR-0024](/adr/0024-leaving-a-family-with-a-copy)) and a
retention registry for personal data outside families.

## Options considered

### Synchronous deletion, made more careful

Simple to reason about. It still can't finish a large family inside a request, and it does
nothing about restores.

### Soft delete with a flag

Fast, and restores keep the flag. The data is still there, which is not erasure.

### An immediate access cut, an asynchronous sweep, and a record kept outside the database

Make the data unreachable straight away, delete it in the background with retries, and
write the fact of the erasure somewhere a database restore can't roll back.

## Decision

We run erasure as a request-driven engine with three parts.

- The cut is synchronous. Accepting an erasure request (scope `family`, `person` or
  `login`) commits, in the same transaction, the changes that end access. For a family
  that means deleting its data key and memberships, deleting its share links and other
  capability tokens, disabling forwarding addresses, removing device connectors and
  queueing external side effects such as a subscription cancellation. Once the key is gone
  the remaining ciphertext can't be read. `families.erasure_requested_at` stops
  family-iterating crons from touching it, and a person pending erasure reads as gone (404)
  everywhere. The API answers 202 with a request id, and
  `GET /erasure-requests/{id}` reports `accepted`, `running`, `retrying`, `completed` or
  `stuck`.
- The sweep is asynchronous. Worker jobs claim due requests in order, delete the rows and
  stored blobs, and record counts. Side effects go through a durable outbox with backoff, and
  a request that keeps failing is marked `stuck` for an operator to retry from the console.
  Closing an account hard-deletes the login after its families' requests complete.
- The record survives a restore. Each accepted request is also written to an
  off-database erasure ledger: one JSON object with opaque ids, a timestamp and any recorded
  retention choice, never names or health content. It lives in the blob store under
  `erasure-ledger/`, or, with database blob storage, in `DM_ERASURE_LEDGER_DIR`, which should
  be its own volume, apart from PostgreSQL. A restore refuses a family that the ledger says
  was erased. After any restore, ordinary database transactions are refused until the
  ledger has been replayed against the restored data (`python -m app.cli reapply-erasures`).
  The API refuses to start when the ledger can't be verified and, in production, while
  replayed requests are still unfinished.

## Consequences

- Erasure is reliable for large families, and access ends at the moment of the request, not
  when the last row is deleted.
- An erasure can't be undone by restoring an old backup, as long as the ledger is kept
  separately from the database. An operator who loses both loses that protection; the
  documentation says to store the ledger on its own volume.
- Deletion is no longer instant on disk. Encrypted rows can remain for a while after the
  cut, unreadable without the deleted key, until the sweep finishes.
- The restore fence is a concurrency control on PostgreSQL. SQLite, used for tests and
  development, refuses restore and replay outside the test harness.
- Every new family-scoped table, blob type or capability must be covered by the sweep. Drift
  tests fail when one isn't, which is a rule every feature author meets.
- Operators gain a queue to watch: stuck requests show in the console and need attention.
- Revisit if erasure must also reach copies outside the installation's control, such as
  archives a person has already downloaded. Those are theirs and out of reach by design.

## Where it lives

- [app/services/erasure/](gh:app/services/erasure/): `cut.py` (the synchronous cut),
  `engine.py` and `sweep.py` (the worker), `outbox.py`, `ledger.py`, `restore.py` (the replay
  fence)
- [app/models/erasure.py](gh:app/models/erasure.py): `ErasureRequest` and side effects
- [app/api/erasure.py](gh:app/api/erasure.py) and
  [app/api/family_erase.py](gh:app/api/family_erase.py): leave, close-account preview,
  family erase and request status
- [app/backup/archive.py](gh:app/backup/archive.py): restore refuses erased families
- [app/cli.py](gh:app/cli.py): `reapply-erasures`
- [tests/test_erasure_engine.py](gh:tests/test_erasure_engine.py),
  [tests/test_erasure_restore.py](gh:tests/test_erasure_restore.py) and
  [tests/test_erasure_ledger.py](gh:tests/test_erasure_ledger.py)
- [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md)
