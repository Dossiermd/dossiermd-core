---
title: "ADR-0023: Wide chart windows read hourly and daily rollup buckets"
sidebar_label: "0023: Rollup buckets for wide charts"
sidebar_position: 23
sidebar_custom_props:
  area: "Health data"
description: "Why wide chart windows read encrypted hourly and daily rollup buckets instead of sampled raw readings."
---

# ADR-0023: Wide chart windows read hourly and daily rollup buckets

- **Status:** Accepted
- **Date:** 2026-07-06
- **Deciders:** Project maintainers

## Context

Every measurement value is Tier-1 data, encrypted under the family's key
([ADR-0004](/adr/0004-per-family-envelope-encryption)). The server can't index or sum the
values in SQL. To chart a series it must read the rows and decrypt each one.

That is fine for a weight log. It is not fine for a continuous glucose monitor, which
writes a reading every five minutes: about 26,000 readings in 90 days, and ten times that in
a few years. Opening a 90-day chart meant decrypting all of them. The first fix was to
sample: the server reduced a long series to about 1,000 points before sending it. Sampling
has a second cost. The method used (LTTB) keeps one point per bucket, chosen for shape, and
it does not guarantee that a bucket's highest or lowest value survives. On realistic noisy
series it dropped the series' maximum. A chart that hides a hypo or a spike is wrong, not
only slow.

The first rollups landed on 2026-07-06 as encrypted per-day
aggregates and `GET /measurements/daily`, so wide-window analytics no longer decrypted raw
readings. On 2026-08-12 they gained an hour grain, exact minimum and
maximum per bucket, and the client routing that decides which grain a chart reads.

## Options considered

### Keep reading raw rows, and sample on the server

No new tables. Slow for dense series, and sampling can hide the extremes that matter
clinically.

### Store aggregates in plaintext

SQL could compute them on the fly. But a bucket's mean, minimum and maximum are health data
and would leak the series to anyone with database access. That breaks the encryption model.

### Encrypted rollup buckets, maintained on every write

Each bucket holds count, sum, extremes and spread, encrypted like any other Tier-1 value.
Reads stay small; writes do a little more work; the buckets are a cache that can be rebuilt.

## Decision

We maintain encrypted rollup buckets and route wide chart windows to them.

- `measurement_daily_rollups` holds one row per member, metric, custom metric and UTC day
  (`grain="day"`) and per UTC hour that has readings (`grain="hour"`). Only the identity of
  the bucket is Tier-0. The aggregate (count, sum, exact min and max with their instants,
  first and last, a two-pass sum of squares, and unit and source provenance) is encrypted
  under the family key and bound to `measurement_rollup:<id>`.
- Both grains are refreshed on every write for the days it touched, so buckets are never
  stale for normal writes.
- The clients choose the grain from the window. Up to 14 days reads raw readings, up to
  90 days reads hour buckets, and anything wider reads day buckets, to a limit of 3,660
  days per request. The constants are a twin across web, Android, iOS and the hub
  resolver on the server ([ADR-0017](/adr/0017-shared-logic-twins)).
- A bucketed chart draws each bucket's exact min–max band, breaks the band over gaps with
  no readings, and says what grain it shows. It does not compute reading-level statistics
  from bucket means. A sparse window with 1 to 1,000 readings is fetched raw instead.

The rollups are a derived cache. They are excluded from backups and archives, and raw
readings stay at full resolution for export, sharing and the archive.

## Consequences

- A 90-day CGM chart reads about 2,160 hour buckets instead of about 26,000 readings, and no
  bucket can lose its extreme.
- Every write does extra work to refresh its days. Bulk imports and device syncs pay that
  cost.
- The buckets must stay consistent with the rows. A coverage envelope reports when buckets
  are being rebuilt, and the clients fall back to raw reads, with a labelled note, rather
  than show partial buckets.
- Statistics that need individual readings (spread, outliers, time in range) come from
  `GET /measurements/summary` or raw reads, never from buckets. Contributors have to know
  which question each source can answer.
- Rollups are separate from compaction ([ADR-0026](/adr/0026-measurement-compaction)),
  which packs old rows into chunks. A rebuild reads both.
- **Revisit if** a client needs a grain the buckets can't compose to, such as local-time
  days. Buckets are cut in UTC; time-of-day views like the glucose profile read raw readings
  in the person's own timezone.

## Where it lives

- [app/models/measurement.py](gh:app/models/measurement.py): `MeasurementDailyRollup` and
  `MeasurementRollupState`
- [app/services/measurement.py](gh:app/services/measurement.py): rollup refresh and reads
- [app/api/measurement.py](gh:app/api/measurement.py): `GET /measurements/daily` and
  `GET /measurements/summary`
- [web/src/lib/rollup.ts](gh:web/src/lib/rollup.ts),
  [android/app/src/main/java/com/dossiermd/ui/Rollup.kt](gh:android/app/src/main/java/com/dossiermd/ui/Rollup.kt),
  [ios/DossierMD/UI/Rollup.swift](gh:ios/DossierMD/UI/Rollup.swift) and
  [app/services/hubs/grain.py](gh:app/services/hubs/grain.py): grain routing twins
- [tests/test_rollup_fidelity.py](gh:tests/test_rollup_fidelity.py),
  [tests/test_scaling_rollups.py](gh:tests/test_scaling_rollups.py) and
  [tests/test_rollup_coverage.py](gh:tests/test_rollup_coverage.py)
- [How measurements are stored and charted](../explanation/design/measurements.md)
