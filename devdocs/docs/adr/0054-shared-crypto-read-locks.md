---
title: "ADR-0054: Family reads take the shared mode of the family crypto lock"
sidebar_label: "0054: Shared crypto read locks"
sidebar_position: 54
sidebar_custom_props:
  area: "Encryption and privacy"
description: Why reads of family data take the shared mode of the family crypto lock, so readers no longer block each other.
---

# ADR-0054: Family reads take the shared mode of the family crypto lock

- **Status:** Accepted
- **Date:** 2026-11-13
- **Deciders:** Project maintainers

## Context

Some operations rewrite a family's whole body of ciphertext: rotating the family's data key,
compacting measurements into chunks ([ADR-0026](/adr/0026-measurement-compaction)), rewrapping
under a new master key, restoring, and cutting a person out of a family. If two of them
interleave, data can be lost for good. For example, a chunk encrypted under a key that a
rotation is retiring, after its source rows were deleted, can't be decrypted again. From July
2026, starting with measurement compaction, these writers took the same per-family PostgreSQL
advisory transaction lock (`dm_family_crypto:<family id>`), so at most one runs per family at a
time.

In October 2026 each decrypting handle returned by
[`open_family_cipher`](gh:app/security/boundary.py#open_family_cipher) became a lease tied to its transaction
and to that lock, so that no write could race a rotation. The function's default was
`for_write=True`, which takes the lock exclusively and holds it until commit. Most read paths
used the default; a read lease opened with `for_write=False` took no lock at all. A shared-mode
helper, `acquire_family_crypto_read_lock`, already existed from October 2026 for code that
needed a stable read-only snapshot of a family, but the cipher's read leases did not use it.

The effect showed up on the Home screen, which loads several tiles in parallel. Each tile's
read took the family's exclusive lock, so the reads ran one after another. In a two-CPU
comparison, one wave of Home requests took about 1,240 ms with exclusive reads and about 580 ms
with shared ones.

## Options considered

### Reads take no lock

Fast, and what a `for_write=False` lease already did. A read could then decrypt a half-rotated corpus,
or observe chunk rows that a compaction is replacing.

### Reads keep the exclusive lock

Correct, and slow under any parallel load from one family.

### Reads take the shared mode of the same lock

PostgreSQL advisory locks have a shared mode. Readers of one family run together; a writer
still excludes them and waits for them to finish.

## Decision

Read leases take the shared mode of the family crypto lock, and writers keep the exclusive
mode of the same key.

- `open_family_cipher(..., for_write=False)` calls
  [`acquire_family_crypto_read_lock`](gh:app/security/locks.py#acquire_family_crypto_read_lock), which takes
  `pg_advisory_xact_lock_shared` on the writer's key. Pure-read routes pass `for_write=False`.
- Writers, key rotation, rewrap, compaction, restore and family cuts take the exclusive lock as
  before, so reader/writer exclusion is unchanged. The only new behaviour is that readers no
  longer exclude each other.
- A shared lock is never upgraded. A transaction that reads and then writes must open its write
  lease first; trying to take the exclusive lock while holding the shared one raises an error,
  because two readers upgrading at once would deadlock.
- Locks for several families are always taken in sorted order, for both modes.
- Work that must not run under a lock (password hashing, Redis, calls to a provider, document
  parsing) refuses to start while a read lock is held, as it already did for the write lock.

## Consequences

- Parallel reads of one family no longer queue behind each other; Home's load time roughly
  halved in the comparison above.
- A long read still delays a writer. Rotation and compaction already try the lock without
  waiting and retry later, so they skip a busy family rather than queue.
- Every read site has to choose its mode deliberately, and a test harness that read several
  families in one transaction had to commit between families to keep the sorted order.
- SQLite, used in tests, has no advisory locks, so the lock is a no-op there. PostgreSQL race
  tests cover the real behaviour.

Related: [ADR-0008](/adr/0008-one-audited-plaintext-boundary),
[ADR-0004](/adr/0004-per-family-envelope-encryption).

## Where it lives

- [`app/security/locks.py`](gh:app/security/locks.py): exclusive and shared family crypto locks
- [`app/security/boundary.py`](gh:app/security/boundary.py): `open_family_cipher` and its `for_write` lease
- [`tests/test_family_crypto_read_locks_pg.py`](gh:tests/test_family_crypto_read_locks_pg.py)
