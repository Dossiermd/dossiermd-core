---
title: "ADR-0026: Old device measurements are compacted into encrypted day chunks"
sidebar_label: "0026: Measurement compaction"
sidebar_position: 26
sidebar_custom_props:
  area: "Health data"
description: "Why old device readings are packed into encrypted, compressed day chunks, and how that stays lossless."
---

# ADR-0026: Old device measurements are compacted into encrypted day chunks

- **Status:** Accepted
- **Date:** 2026-07-07
- **Deciders:** Project maintainers

## Context

Measurements were stored as one row per reading, with the value encrypted in its own AES-GCM
envelope ([ADR-0004](/adr/0004-per-family-envelope-encryption)). For a blood-pressure cuff
used twice a day that is fine. For device series it is not: a continuous glucose monitor
writes every five minutes, and a wearable may record heart rate every minute.

The design document for this change measured the cost against the real schema. With ten
indexes on the measurements table, the crypto framing and PostgreSQL's per-row overhead, one
reading cost about 400 to 550 bytes. A minute-level heart-rate wearable came to roughly 0.6 to
0.8 MB per person per day, and rendering a 90-day glucose chart decrypted about 26,000 blobs.
Over decades and many people, both storage and read cost grow without limit. Bounded reads
([ADR-0021](/adr/0021-bounded-reads-by-default)) limit what one request decrypts, but not what
is stored.

## Options considered

### Keep one row per reading

Simplest, and every reading stays individually editable. The cost above is permanent.

### Downsample or delete old raw data

Keep hourly or daily aggregates and drop the readings. Cheap, but it destroys the record.
A clinician or the user may need the actual night-time glucose curve from three years ago, and
an export would no longer be the full data.

### A time-series database or extension

TimescaleDB-style compression would solve storage, but it compresses plaintext. Values here
are encrypted, so the database cannot compress or aggregate them.

### Pack closed days into encrypted chunks (chosen)

Once a day of device readings is old enough that nothing should change it, pack the whole day
of one series into a single compressed, encrypted object and delete the rows. Every reading is
kept, at a fraction of the cost.

## Decision

A nightly worker job packs **closed UTC days of device and health-app readings** older than a
watermark into one immutable **`MeasurementChunk`** per series and day, where a series is
(person, metric, custom metric, unit, source, source id), then deletes the packed rows.

- **What compacts.** Only readings from the `device` and `health_app` sources. Manual entries,
  home tests and lab imports stay rows for ever. Readings with notes, mirrored readings and demo
  families are excluded.
- **What a chunk reveals.** Its Tier-0 columns are identity, time window and count only, never
  minima, maxima or averages, because values are medical data even in aggregate. Per-reading
  timestamps move into the ciphertext, so a chunk reveals less than the rows it replaces. The
  payload is a delta-encoded, zstd-compressed columnar document, encrypted with AAD
  `measurement_chunk:<id>`.
- **Reading is transparent.** The shared reader `read_series` merges rows and chunks. If a row
  and a chunk sample share a series and an exact timestamp, the row wins.
- **Safety.** Each group is claimed with `FOR UPDATE SKIP LOCKED` under the full candidate
  rules, then the new chunk is decrypted and compared sample by sample against the source rows
  before anything is deleted. A mismatch rolls the group back. Each group holds the family's
  crypto lock, which DEK rotation also takes, so no chunk is committed under a retiring key. The
  `key_unwrap` audit row commits before any group runs.
- **Off by default.** `DM_MEASUREMENT_COMPACTION` is `off`, `shadow` (run the full pipeline,
  then roll back and log counts) or `on`. `DM_MEASUREMENT_COMPACT_AFTER_DAYS` sets the
  watermark, 30 days by default with a floor of 7. `dossiermd compact` runs it on demand.

## Consequences

- **Storage and read cost drop sharply.** The design estimated 50 to 100 times less storage per
  reading and about 100 times fewer decryptions on long reads.
- **Chunks are primary data.** Once the rows are deleted, the chunk is the only copy. Chunks
  ride the encrypted backup with their ids ([ADR-0022](/adr/0022-zip-backup-format-v2)) and the
  DEK-rotation registry, and the readable archive explodes them back into ordinary readings.
- **Every reader must use `read_series`.** Code that queries the measurements table directly
  misses packed history. This is a standing rule for new measurement features.
- **Editing old readings is a rewrite.** Chunks are immutable: editing or deleting a packed
  reading writes a new chunk with a new id. Syncs that re-read older periods match against
  packed samples so they do not create duplicates.
- **The family crypto lock was born here.** Per-family advisory locks were added for this
  change, and the crypto boundary now uses them for every writer
  ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)).
- **The watermark moved.** It shipped at 90 days and was lowered to 30 on 2026-10-05, still
  behind every routine connector and phone re-sync window.
- **Revisit if** a feature needs to edit device readings older than the watermark routinely,
  or if the encrypted payload format needs a new version.

## Where it lives

- [`app/services/measurement_compaction.py`](gh:app/services/measurement_compaction.py):
  the packer, its candidate rules and verification
- [`app/services/measurement_codec.py`](gh:app/services/measurement_codec.py): the chunk
  payload format
- [`app/models/measurement.py`](gh:app/models/measurement.py#MeasurementChunk): `MeasurementChunk`
- [`app/services/measurement.py`](gh:app/services/measurement.py#read_series): `read_series`
- [`app/config.py`](gh:app/config.py#Settings.measurement_compaction): the compaction settings
- [`app/security/locks.py`](gh:app/security/locks.py): the per-family crypto lock
- [`tests/test_measurement_compaction.py`](gh:tests/test_measurement_compaction.py) and
  [`tests/test_pg_compaction.py`](gh:tests/test_pg_compaction.py): lossless round trips,
  idempotency and the concurrency claims on PostgreSQL
