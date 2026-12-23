---
title: "Data storage"
sidebar_label: "Data storage"
sidebar_position: 5
description: "Where DossierMD keeps data: the PostgreSQL schema and its plaintext and encrypted columns, the search index, blob storage, Redis, measurement chunks and rollups, and migrations."
---

# Data storage

This page describes where each kind of data lives and in what form. It is for self-hosters
deciding what to back up, reviewers checking what a database copy would reveal, and
contributors adding a table or column.

PostgreSQL is the store of record. Encrypted file bytes can move to a separate blob store, and
Redis carries short-lived coordination. Two small optional stores live outside the database on
purpose: the erasure ledger and the off-database audit copy.

```mermaid
flowchart LR
  app["api and worker"]
  pg[("PostgreSQL: rows and ciphertext")]
  blobs[("Blob store: db, fs or s3")]
  redis[("Redis: queue, events, counters")]
  ledger[("Erasure ledger")]
  auditsink[("Audit copy, optional")]
  app --> pg
  app --> blobs
  app --> redis
  app --> ledger
  app -.-> auditsink
```

## The shape of the schema

Every piece of health data belongs to one **family**, the unit of tenancy and encryption. The
core entities are few; the many domain tables (labs, sleep, nutrition, exercise, supplements,
journal, calendar and so on) hang off a family member in the same way that records and
measurements do.

```mermaid
erDiagram
  USER ||--o{ MEMBERSHIP : holds
  FAMILY ||--o{ MEMBERSHIP : grants
  FAMILY ||--|| FAMILY_KEY : "is encrypted by"
  FAMILY ||--o{ FAMILY_MEMBER : tracks
  USER |o--o{ FAMILY_MEMBER : "may be"
  FAMILY_MEMBER ||--o{ MEMBER_RELATIONSHIP : relates
  FAMILY_MEMBER ||--o{ MEDICAL_RECORD : has
  FAMILY_MEMBER ||--o{ MEASUREMENT : has
  FAMILY_MEMBER ||--o{ DOCUMENT : has
  FAMILY ||--o{ AUDIT_LOG : records
  MEMBERSHIP {
    uuid user_id
    uuid family_id
    string role
  }
  FAMILY_KEY {
    string custody_mode
    bytes wrapped_dek
    int key_version
    bytes recovery_wrapped_dek
  }
  MEDICAL_RECORD {
    uuid member_id
    string record_type
    date occurred_on
    bytes title_ciphertext
    bytes body_ciphertext
    bool exclude_from_processing
  }
  MEASUREMENT {
    uuid member_id
    string metric_type
    timestamptz measured_at
    bytes value_ciphertext
  }
```

- **`users`** are logins. **`families`** are tenants. **`memberships`** join the two with a
  role: `owner`, `admin`, `member` or `viewer`.
- **`family_members`** are the people a family tracks. A member may have no login (a child, a
  parent who never signs in), so `user_id` is nullable.
- **`member_relationships`** are the edges of the family tree.
- **`family_keys`** holds one row per family, and its `custody_mode` says which kind. For a
  legacy family (`legacy_kms`) it holds the data key wrapped by the master key, the key version,
  and a second wrapping of the same key under the family's recovery phrase, which is what lets a
  backup be restored without the master key
  ([ADR-0010](/adr/0010-recovery-phrase-for-backups)). For a zero-standing-key family
  (`tno_v3`), the kind created under `DM_TNO_MODE=enforce`, `wrapped_dek` is empty. The row
  holds the family's two public keys, the recovery-phrase wrapping of its standard and private
  keys and, where the 72-hour recovery service runs, the escrow copy of the standard keys.
  **`family_member_keys`** holds each login's copy of those keys, wrapped to that login's own key
  pair, and **`vault_batches`** holds the batches written to the public key that no keyed request
  has folded in yet ([ADR-0059](/adr/0059-tno-zero-standing-key)).
- **`audit_logs`** is append-only, apart from the retention prune of old rows. Every
  privileged action and every key unwrap is recorded, with the actor (a user, an operator, a
  named worker or the system), the family and a fixed reason chosen by the audit writer (the
  caller's own reason text is not stored). Key unwraps within one request are folded into one
  row that carries their count.

The [family model](../design/family-model.md) explains families, people and logins in more
depth. The models themselves are in [`app/models/`](gh:app/models/).

## Plaintext and encrypted columns

Each column is either **Tier 0**, stored in plaintext so the server can filter, sort and join on
it, or **Tier 1 or 2**, stored as AES-256-GCM ciphertext under the family's data key (in a
zero-standing-key family, the standard key for Tier 1 and the private key for Tier 2). The
pattern is the same in every table:

- Encrypted columns are `LargeBinary` and end in `_ciphertext`: `title_ciphertext`,
  `value_ciphertext`, `content_ciphertext` and so on.
- Tier 0 columns carry structure: IDs, the person, the record type, dates and timestamps, the
  metric type and unit, the data source, flags such as `exclude_from_processing`.
- Each ciphertext is bound by associated data to its row and column (for example
  `record:<id>|title_ciphertext`), so a blob copied into another row or column fails to decrypt.
- Large encrypted columns are `deferred`, so ordinary queries that only need Tier 0 columns
  never load them.

Tier 0 is a deliberate trade-off. It lets the server show a family roster and a timeline, page a
list and build charts without opening a key. It also means a copy of the database reveals that
structure: people's display names and birth dates, which kinds of record exist, when readings
were taken. A zero-standing-key family stores a person's display name and a document's file name
encrypted, and a few codes as keyed hashes; the rest stays plaintext. The [data tiers](../security/data-tiers.md) page and the
[data tier reference](../../reference/data-tiers.md) set out exactly what is plaintext.

Every encrypted column is registered in `ENCRYPTED_MODELS` in
[`app/security/rotation.py`](gh:app/security/rotation.py), which a family-key rotation walks to
re-encrypt everything. Rotation exists for legacy families only. A test fails if a new
`*_ciphertext` column is not registered.

## The search index

The assistant's semantic search uses two tables, `record_chunks` and `document_chunks`
([`app/models/embedding.py`](gh:app/models/embedding.py)). Each row holds a chunk of text and its
embedding vector, and **both are encrypted** under the family key. There is no plaintext vector
column and no approximate-nearest-neighbour index. At query time,
[`app/rag/retrieval.py`](gh:app/rag/retrieval.py) decrypts the family's candidate vectors inside
the crypto boundary and ranks them in memory
([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)).

This costs speed for privacy: a database copy holds no vector that could be matched back to its
text. Tier 2 records and anything marked `exclude_from_processing` never produce chunks, and
retrieval re-checks the flag in case a record was marked private after it was indexed. Each
chunk records which embedding model made it (`embedder_id`), so a model change is detected and
the chunk is rebuilt.

:::note
The database image is `pgvector/pgvector`, and the baseline migration enables the `vector`
extension, because earlier versions stored plaintext vectors with an approximate-nearest-neighbour
index. An earlier migration replaced them with encrypted vectors, and the
schema has not used the extension since. Both the image and the extension are leftovers. Text search over catalogues and Tier 0 names uses the `pg_trgm` extension.
:::

## Blob storage

Document files, member photos and GPS route tracks are stored as ciphertext.
[`app/services/blobstore.py`](gh:app/services/blobstore.py) decides where those bytes live:

| `DM_BLOB_BACKEND` | Where the ciphertext goes |
| --- | --- |
| `db` (default) | The row's own `*_ciphertext` column in PostgreSQL |
| `fs` | Files under `DM_BLOB_FS_ROOT` |
| `s3` | An S3-compatible bucket, set by the `DM_BLOB_S3_*` settings |

The blob store never sees plaintext: the bytes are encrypted inside the crypto boundary before
they reach it. Each row records its own `storage_backend` and `storage_ref`, so rows written
under an older backend keep working after a change. With `DM_BLOB_COMPRESSION` on (the default),
large blobs are compressed before encryption, because ciphertext does not compress.

Deleting or replacing a document, a photo, a route or a forwarded email also queues its file in
the `blob_deletes` table, in the same transaction
([`blob_mutation.py`](gh:app/services/blob_mutation.py)). The worker deletes queued files every
minute, so a slow blob store does not hold up the family's other changes. If the store cannot be
reached, or the worker stops, the file stays queued and is tried again, at least once an hour,
until it is gone. Each failure is logged with the file's reference (`could not delete the stored
file`), as an error once the file has waited for a day. Each call to an S3 store gives up after 30
seconds without an answer, and is tried at most three times.

A new file goes through the same queue. It is queued for deletion before it is written, and saving
its row takes it off the queue. If the save fails, or the server stops halfway, the worker deletes
the file about an hour later.

Finished export files use the same backends and are ciphertext too. A portable archive or
backup built as a background job, and an uploaded archive waiting to be imported, are encrypted
under the family's key like a document, and decrypted only for the download or the import. The
worker keeps the finished file for 24 hours (its `expires_at`), for an authenticated download,
before a nightly prune deletes it. An uploaded archive is deleted when its import ends.
Erasing the family destroys the key the file needs. Rotating a legacy family's key makes the file
unavailable at once, and the prune then deletes it.

A blob store outside PostgreSQL has to be backed up with it. The
[back up and restore](../../how-to/self-hosting/back-up-and-restore.md) guide covers this.

## Redis

Redis is coordination, not a store of record. It carries:

- the arq job queue, whose messages carry IDs rather than content
  ([background jobs](background-jobs.md))
- the live-update channels, one per family, whose events name only the resource that changed
- rate-limit counters, and short-lived state for step-up checks and similar controls
- for zero-standing-key families, the tickets that carry a family's key to a queued job. Each is
  sealed to a key only the worker can obtain and expires within 30 minutes. A ticket for a parse
  or a record explanation is stored on the job's `ai_jobs` row instead

Durable work is a PostgreSQL row, so losing Redis loses no records. Most rate limits fail open
when Redis is unavailable, so a Redis outage does not lock people out. Some second-factor and
security controls fail closed instead. Staging and production refuse to start without Redis.

## Measurements: rows, chunks and rollups

Measurements are the largest data set. A continuous glucose monitor writes a reading every five
minutes, so a decade of one person's readings is around a million rows. DossierMD stores them in
three forms, with different purposes.

```mermaid
flowchart LR
  write["New reading"]
  rows[("measurements: one row per reading")]
  chunks[("measurement_chunks: one day per row")]
  rollups[("measurement_daily_rollups: hour and day buckets")]
  reader["read_series"]
  charts["Wide chart windows"]
  write --> rows
  rows -->|"nightly compaction, if on"| chunks
  rows -->|"updated on every write"| rollups
  rows --> reader
  chunks --> reader
  rollups --> charts
```

- **`measurements`** holds one row per reading. Who, which metric, the unit, the source and the
  timestamp are Tier 0; the value and notes are ciphertext. Values in a standard unit are
  derived when a reading is read ([ADR-0077](/adr/0077-canonical-values-are-derived-on-read)).
- **`measurement_chunks`** packs a closed UTC day of one device series into one compressed,
  encrypted row. Chunks are primary data: after packing, the raw rows are deleted. Compaction is
  controlled by `DM_MEASUREMENT_COMPACTION` (`off`, `shadow` or `on`) and is off by default
  ([ADR-0026](/adr/0026-measurement-compaction)).
- **`measurement_daily_rollups`** holds hourly and daily aggregates (count, sum, minimum,
  maximum and spread), encrypted under the family key. It is a cache, rebuilt from the readings
  and excluded from backups. Charts over long windows read it instead of decrypting every reading
  ([ADR-0023](/adr/0023-rollup-buckets-for-charts)).

Every reader that needs individual readings goes through `read_series` in
[`app/services/measurement.py`](gh:app/services/measurement.py), which merges rows and chunks so a
caller never has to know which form a reading is in. Exports and shares always ship individual
readings, never buckets. [How measurements are stored and charted](../design/measurements.md)
covers the rules in detail.

## Stores outside the database

Two stores sit outside PostgreSQL so that someone who holds, or restores, the database cannot
quietly rewrite them.

- **The erasure ledger** records each accepted erasure request as a small JSON object holding
  only opaque IDs, a timestamp and the retention choice. If an older backup is restored, the
  ledger tells the system what it must erase again. With the `db` blob backend it lives under
  `DM_ERASURE_LEDGER_DIR`, which the compose file mounts as its own volume; with `fs` or `s3` it
  uses an `erasure-ledger/` prefix in the blob store
  ([backups, restore and erasure](../security/backup-and-erasure-safeguards.md)).
- **The audit copy** is optional. When `DM_AUDIT_SINK_S3_BUCKET` is set, the worker writes new
  audit rows every minute to a bucket with S3 Object Lock, as a hash-chained series of objects,
  so the history that has left the database cannot be edited.

## Migrations

The schema is managed by Alembic. Revisions live in
[`migrations/versions/`](gh:migrations/versions/), starting from the baseline
`0001_core_baseline`, which builds the whole core schema from
[`migrations/baseline/`](gh:migrations/baseline/). Each extension keeps its own chain and version
table; `python -m app.cli migrate` runs the core's chain, then each extension's.

- In development, `DM_AUTO_CREATE_SCHEMA=true` makes the API run the migrations at
  start-up. An older database that has tables but no Alembic version is adopted by stamping it
  at head.
- In production, `DM_AUTO_CREATE_SCHEMA` must be false, and the operator runs
  `python -m app.cli migrate` as part of an upgrade
  ([upgrade to a new release](../../how-to/self-hosting/upgrade.md)).
- Enums that change often, such as the audit action list, are stored as plain strings rather
  than native PostgreSQL enums, so adding a value needs no migration. Alembic does not detect new
  values of native enums, so those need a hand-written migration.

[Write a database migration](../../how-to/contributing/write-a-migration.md) has the steps for a
contributor.
