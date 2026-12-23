---
title: "ADR-0045: Canonical values are stored beside originals, with a versioned unit registry"
sidebar_label: "0045: Canonical measurement values"
sidebar_position: 45
sidebar_custom_props:
  area: "Health data"
description: Why measurements store a canonical value beside the original, with a versioned registry of units.
---

# ADR-0045: Canonical values are stored beside originals, with a versioned unit registry

- **Status:** Accepted (the stored canonical value superseded by [ADR-0077](/adr/0077-canonical-values-are-derived-on-read))
- **Date:** 2026-10-19
- **Deciders:** Project maintainers

## Context

A measurement series can hold readings in more than one unit. Glucose arrives as mmol/L from
one meter and mg/dL from another; weight as kg, lb or stone; temperature as °C or °F. Each
reading is stored with the unit it was entered in, and the value is Tier-1, so the server sees
it only through the crypto boundary.

Every consumer had to convert before doing arithmetic, and not every one did. An aggregate
over a mixed glucose series could combine readings in different units and produce a number
that belonged to neither. Each client also kept its own conversion code and its
own idea of plausible values, and an unconvertible unit could pass straight through as if it
were the canonical one.

We wanted the server and the four client surfaces to agree on three things: which units a
known metric accepts, how to convert between them, and the canonical value to compute with.
We also wanted to keep what the person entered, exactly as they entered it.

## Options considered

### Convert on every read

Keep only the original value and convert wherever arithmetic happens. Every reader (summaries,
rollups, compaction, exports, hubs, the offline viewer) carries the conversion, and one that
forgets produces a wrong number with no error.

### Rewrite stored values into the canonical unit

Convert once at write time and discard the original. Arithmetic becomes uniform, but the
person's entry is lost: a value typed as 180 lb would come back as 81.6466 kg, and edits would
round-trip through two conversions.

### Store both, and version the conversion rules

Keep the original value and unit as entered. Add an encrypted canonical value, its canonical
unit, and the version of the registry that produced it. Arithmetic uses the canonical value;
display and editing use the original.

## Decision

We store a canonical value beside every original, produced by one versioned registry.

- [`app/services/measurement_units.py`](gh:app/services/measurement_units.py) holds the
  registry (`MEASUREMENT_REGISTRY_VERSION`). For each known metric it records the canonical
  unit, the allowed units and their aliases, affine coefficients (scale and offset, so
  temperature converts exactly), and hard and soft plausibility bounds. Glucose uses 18.0182
  everywhere. `GET /measurement-reference` publishes it to clients.
- Conversion is checked. [`to_canonical`](gh:app/services/measurement_units.py#to_canonical)
  returns no canonical value when a unit can't be converted; it never passes an unconverted
  number through.
- Writers refuse a known metric in an unsupported unit (`422 measurement_unit_unsupported`) or
  outside its hard bounds (`422 measurement_value_out_of_bounds`). The refusal names the
  allowed units and limits and never echoes the value.
- Each measurement row gains `canonical_value_ciphertext` (Tier-1, with its own associated data
  `measurement_canonical:<id>`), plus Tier-0 `canonical_unit`, `canonical_version` and
  `canonical_status` (`pending`, `ready`, `unconvertible` or `custom`). Compacted chunks carry
  the version too ([ADR-0026](/adr/0026-measurement-compaction)).
- A custom series keeps arithmetic in its own unit, and two different custom units are never
  combined.

## Consequences

- Rollups, summaries, hubs and exports aggregate canonical values, converting each observation
  before summing. An unconvertible reading is counted as excluded and never enters the
  arithmetic ([ADR-0023](/adr/0023-rollup-buckets-for-charts)).
- The original value and unit are still what the person sees and edits.
- The clients carry the same descriptor in their unit twins (`web/src/lib/units.ts`, Android
  `Metrics.kt`, iOS `Metrics.swift`; [ADR-0017](/adr/0017-shared-logic-twins)).
- Existing rows needed a backfill. `python -m app.cli backfill-measurement-canonical` runs a
  resumable repair that records only ids and counts in its checkpoints and marks the affected
  rollups for rebuild.
- Changing a conversion factor or bound means a new registry version and a repair run over the
  rows stamped with the old one.
- Every encrypted measurement now holds two ciphertexts, which costs storage.

## Where it lives

- [`app/services/measurement_units.py`](gh:app/services/measurement_units.py): the registry, [`prepare_measurement_value`](gh:app/services/measurement_units.py#prepare_measurement_value)
- [`app/models/measurement.py`](gh:app/models/measurement.py): the canonical columns
- [`migrations/versions/0001_core_baseline.py`](gh:migrations/versions/0001_core_baseline.py): the canonical columns (migration 0180 is squashed into the core baseline)
- `app/services/measurement_canonical_repair.py`: the backfill (removed by ADR-0077)
- [`tests/test_measurement_canonical_storage.py`](gh:tests/test_measurement_canonical_storage.py), [`tests/test_measurement_canonical_writers.py`](gh:tests/test_measurement_canonical_writers.py), [`tests/test_measurement_canonical_readers.py`](gh:tests/test_measurement_canonical_readers.py)
