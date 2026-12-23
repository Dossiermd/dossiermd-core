---
title: "ADR-0041: Cloud connections take precedence over phone data for the kinds they cover"
sidebar_label: "0041: Cloud over device precedence"
sidebar_position: 41
sidebar_custom_props:
  area: "Health data"
description: Why a cloud connection takes precedence over phone health-store data for the kinds and dates it covers.
---

# ADR-0041: Cloud connections take precedence over phone data for the kinds they cover

- **Status:** Accepted
- **Date:** 2026-10-09
- **Deciders:** Project maintainers

## Context

After [ADR-0040](/adr/0040-direct-wearable-connectors), a reading can reach DossierMD by two
routes. An Oura ring's resting heart rate can arrive through the Oura cloud connector, and the
same value can arrive again from the phone, because the Oura app also writes it into Health
Connect or Apple Health. Deduplication is scoped to each source, so it never matches a phone
row against a cloud row. Without a rule, the same reading, sleep night or workout could be
stored twice.

The phones stamp each upload with a `source_app` taken from the platform's record of which app
wrote the data (the Android data-origin package, the iOS source bundle identifier). That gives
the server enough to recognise "this phone row came from Oura's app".

A blanket rule ("drop every phone row from a provider that has a cloud connection") would lose
data. The cloud connector may not fetch that data type at all, may lack the scope for it, may
not reach back far enough, or may have stopped syncing.

## Options considered

### Accept both and deduplicate on read

Keep every row and hide near-duplicates when charting. Every reader (charts, rollups, exports,
the offline viewer, reports) would need the same fuzzy rule, and stored totals would still be
double.

### Turn device sync off on the phone for connected providers

Each client would filter before upload. That is three implementations to keep identical, and
an older phone build would keep uploading.

### Decide on the server, scoped by data kind and time

The server skips a phone row only when a live cloud connection for the same provider covers
that kind of data for that period. Everything else is accepted.

## Decision

We enforce precedence on the server. A phone upload (`source="health_app"`) is skipped only
when all of these hold:

1. Its `source_app` is the label of a cloud provider the person has a connection for, and that
   provider is available, enabled and configured on this server. A disabled or discontinued
   connection suppresses nothing.
2. Its data kind is one the connector fetches for this grant. Each registry entry lists these
   in `cloud_covers`; a kind whose endpoint the last complete pull found unavailable is not
   covered.
3. The connection has completed a pull, and recently enough to backfill the gap.
4. The row's time is on or after that kind's coverage start. That is the connection time minus
   the kind's backfill window. For a kind the fetcher only started emitting later, the start is
   the later of the connection time and that date. For a kind the vendor serves only after a
   confirmed registration (Polar workouts), it is never before that confirmation.

Labels come only from known writer ids (plus one documented vendor prefix), never from a
display name. A covered measurement
in a batch is skipped, and counted in `skipped_cloud` for phones that ask for the count; a
covered sleep night or workout answers
`409` with `detail.code="cloud_precedence"`, which the phones settle as skipped, not failed.

When in doubt, the rule accepts the phone row. A duplicate is a nuisance; a lost reading is not
recoverable.

## Consequences

- One reading per real measurement for connected providers, with no change to how readers work.
- The registry must stay honest. Listing a kind in `cloud_covers` that the fetcher does not
  emit would drop real phone data, so a test checks the lists against what each fetcher
  produces.
- Existing rows are never removed. A phone re-import restores history older than the coverage
  start and any kind the cloud does not cover.
- A known limit: after an outage longer than a kind's backfill window, coverage can resume from
  the old connection time even though the cloud could not fetch every row in the gap. The
  documented recovery is to reconnect the cloud account, then re-import on the phone.
- The provider labels the phones stamp, and the kinds each connector covers, are pinned against
  the server registry by `tests/test_device_precedence.py`, so a new phone build can't quietly
  change which uploads match.

## Where it lives

- [`app/services/device_precedence.py`](gh:app/services/device_precedence.py): coverage rules, [`upload_is_cloud_covered`](gh:app/services/device_precedence.py#upload_is_cloud_covered)
- [`app/services/integration_registry.py`](gh:app/services/integration_registry.py#IntegrationDef): `device_origins`, `cloud_covers`, `endpoint_kinds`
- [`app/api/measurement.py`](gh:app/api/measurement.py), [`app/api/sleep.py`](gh:app/api/sleep.py), [`app/api/exercise.py`](gh:app/api/exercise.py): the three upload routes that apply it
- Android [`HealthConnectManager.kt`](gh:android/app/src/main/java/com/dossiermd/health/HealthConnectManager.kt), iOS [`HealthKitManager.swift`](gh:ios/DossierMD/Health/HealthKitManager.swift): `source_app` labels
- [`tests/test_device_precedence.py`](gh:tests/test_device_precedence.py)
