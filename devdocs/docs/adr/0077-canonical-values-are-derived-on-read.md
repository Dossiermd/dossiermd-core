---
title: "ADR-0077: Canonical measurement values are derived on read, not stored"
sidebar_label: "0077: Canonical values derived on read"
sidebar_position: 77
sidebar_custom_props:
  area: "Health data"
description: Why a measurement stores only the value as entered, and the shared reader converts it.
---

# ADR-0077: Canonical measurement values are derived on read, not stored

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0045](/adr/0045-canonical-measurement-values) stored an encrypted canonical value beside
every original, so that no consumer could forget to convert before doing arithmetic. In practice
that protection came from somewhere else. Every consumer now reads through one shared reader,
which converts the entered value itself with the unit registry and never served the stored copy.

The copy still cost something on every path. A read decrypted two values per reading and used one.
A save encrypted two. Compaction, key rotation, backup and restore all carried the copy, and a
background repair job kept it in step with the registry. It protected nothing: authenticated
encryption already refuses an entered value that was altered or moved from another reading.

## Options considered

### Keep the copy and stop opening it on reads

Reads get faster, but saves, compaction, rotation, backups and the repair job still maintain a
value nobody reads.

### Serve the stored copy instead of converting

One decryption is enough for arithmetic, but display and editing need the entered value too, so
most reads would still open both. A registry change would need every row rewritten before its
answers were right.

### Store only the entered value

The shared reader converts it each time. Conversion is one multiplication and one addition, far
cheaper than a decryption.

## Decision

A measurement stores one value: what was entered, in the unit it was entered in. The canonical
value is derived on every read.

- [`derive_canonical`](gh:app/services/measurement.py) is the one place that converts. Rows and
  packed readings both pass through it, so a consumer cannot receive an unconverted number by
  mistake. A reading that can't be converted has no canonical value and stays out of arithmetic.
- `canonical_value`, `canonical_value2`, `canonical_unit`, `canonical_status` and
  `canonical_version` remain in the API and in portable archives, with the same meaning.
- The stored canonical columns and the canonical repair job are removed.
- The unit registry, its checks on writes and its version stay as ADR-0045 describes them.

## Consequences

- Reading, saving, packing and key rotation each handle one ciphertext per reading.
- A change to a conversion factor applies to every reading at once. The hour and day buckets hold
  sums of converted values, so they must be rebuilt after such a change.
- There is no second copy to fall back on if an entered value can't be decrypted. There was none
  before either: the reader refused such a reading.
- An encrypted backup made before this change is not guaranteed to restore after it.

## Where it lives

- [`app/services/measurement.py`](gh:app/services/measurement.py): `derive_canonical`, `decrypt_measurement`, `explode_chunk`
- [`app/services/measurement_units.py`](gh:app/services/measurement_units.py): the registry
- [`migrations/versions/0018_one_stored_reading_value.py`](gh:migrations/versions/0018_one_stored_reading_value.py): drops the columns
- [`tests/test_measurement_canonical_storage.py`](gh:tests/test_measurement_canonical_storage.py), [`tests/test_measurement_canonical_readers.py`](gh:tests/test_measurement_canonical_readers.py)
