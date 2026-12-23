---
title: "ADR-0021: List reads are bounded by default"
sidebar_label: "0021: Bounded reads by default"
sidebar_position: 21
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why list endpoints apply a default window when the caller gives no bounds."
---

# ADR-0021: List reads are bounded by default

- **Status:** Accepted
- **Date:** 2026-07-06
- **Deciders:** Project maintainers

## Context

In most applications an unbounded list query is slow. In DossierMD it is also expensive in a
way that grows without limit: every Tier-1 field in every returned row has to be decrypted
([ADR-0004](/adr/0004-per-family-envelope-encryption)), one AES-GCM operation per field.
Health data accumulates for decades, and some of it arrives fast. A continuous glucose monitor
writes a reading every five minutes and a wearable may write heart rate every minute, so a
single person can build up millions of rows.

Early list endpoints returned everything they matched when the caller gave no range. On
2026-07-06 a scaling review ("users × data-per-user × decades") found that this
"decrypt-everything" pattern was the dominant cost, and the fix landed in the same change.

## Options considered

### Leave it to the clients

Keep endpoints unbounded and trust every client to pass a range. One forgotten parameter, an
old client, or a third-party script then decrypts a whole history, and the server has no
defence.

### Require explicit bounds on every call

Reject a list request without a range. Safe, but it breaks simple clients and scripts, and many
lists (a person's allergies, their conditions) are naturally small.

### Server-side defaults, with explicit bounds always winning (chosen)

When the caller gives no range, the server applies a window that fits the data type. A caller
that wants more asks for it explicitly. High-volume series also get a hard cap and a
pre-aggregated alternative.

## Decision

Lists that can grow without limit are **bounded by default**. When a request gives no bounds,
the server applies a window chosen for the data:

| List | Default when no bounds are given |
| --- | --- |
| Measurements | the last 90 days |
| Calendar events | all future events plus the last 366 days |
| Sleep, food diary, supplement and medication intakes | the last 366 days |
| Journal | the last 90 days |
| Cycle logs | the last 730 days |
| Notifications | the last 30 days, at most 200 rows |

Explicit bounds win, so a client can still ask for all of history (for example with a
`start` far in the past). Which parameters count as bounds depends on the list: for
measurements and calendar events any of `start`, `end` or `limit` turns the default off, while
the intake list keeps its default start unless `start` is given. Other lists that grow over
time (records, assessments, workout sessions, lab panels) accept a `limit`, and
some deliberately have no default window: workout sessions must find a years-old session to
fill in the "previous set".

## Consequences

- **An accidental call stays cheap.** A client that forgets a range decrypts at most a window,
  not a lifetime.
- **Clients must ask for what they show.** Charts request the visible window. The window logic
  is shared across the web, Android and iOS clients, so the same range fetches the same data on
  every platform ([ADR-0017](/adr/0017-shared-logic-twins)).
- **Wide windows need another path.** Raw reads are refused with 422 `raw_window_too_large`
  when a window holds more than 100,000 readings. Long charts read hourly and daily rollup
  buckets instead ([ADR-0023](/adr/0023-rollup-buckets-for-charts)), and statistics come from a
  server summary rather than from a decimated payload. Old device readings are also packed into
  daily chunks ([ADR-0026](/adr/0026-measurement-compaction)).
- **Defaults are part of the API contract.** Changing a default window changes what an
  unparameterised call returns. The defaults are pinned by tests.
- **Dense decryption leaves the event loop.** The same change moved large decrypt loops into
  worker threads, so one big read does not stall other requests.
- **Not every list has a default window.** Lists that are naturally small, or that a feature
  needs whole, rely on a `limit` or on nothing. Each new list endpoint needs the same decision.
- **Revisit if** a client needs complete history routinely. The answer then is a paged or
  aggregated endpoint, not a larger default.

## Where it lives

- [`app/api/measurement.py`](gh:app/api/measurement.py#get_measurements): `get_measurements` and
  its 90-day default
- [`app/api/schedule.py`](gh:app/api/schedule.py#_EVENTS_DEFAULT_LOOKBACK_DAYS): the events and notifications
  bounds
- [`app/services/sleep.py`](gh:app/services/sleep.py),
  [`app/services/journal.py`](gh:app/services/journal.py),
  [`app/services/cycle.py`](gh:app/services/cycle.py) and
  [`app/services/nutrition.py`](gh:app/services/nutrition.py): `DEFAULT_WINDOW_DAYS`
- [`tests/test_scaling_measurements.py`](gh:tests/test_scaling_measurements.py),
  [`tests/test_scaling_schedule.py`](gh:tests/test_scaling_schedule.py) and
  [`tests/test_scaling_series.py`](gh:tests/test_scaling_series.py): the default windows and
  limits
