---
title: "How measurements are stored and charted"
sidebar_label: "Measurements"
sidebar_position: 4
description: "How a reading is stored and encrypted, how units are normalised, how dense history is compacted and rolled up, and how charts stay honest about what they show."
---

# How measurements are stored and charted

Measurements are the densest data in DossierMD. A person may log a weight once a month, while a
continuous glucose monitor sends a reading every five minutes: about 26,000 readings in 90 days.
Both have to be encrypted, both have to chart quickly, and neither chart may misstate what the
data says. This page explains how a reading is stored, how units are handled, how dense history
is compacted and summarised, and the rules that keep charts honest. It is for contributors
working on measurement code and for readers who want to know what a chart is showing.

## From a reading to a chart

The flowchart shows the path a reading takes from the moment it arrives to the chart that draws
it. Each ordinary write updates the reading's rollup buckets at once; compaction, if enabled, packs old
device readings later. When a chart loads, the span of its window decides whether it reads raw
readings through `read_series` or reads buckets. Statistics come from a summary the server
computes over every reading. The sections below explain each step.

```mermaid
flowchart TB
  src["New reading<br/>(app, phone sync, connector, import)"]
  reg["Unit registry"]
  row["Measurement row"]
  roll["Hour and day buckets"]
  chunk["Day chunks (optional)"]
  read["read_series"]
  summ["Window summary"]
  span{"Chart window span"}
  chart["Chart and analytics"]
  src --> reg --> row
  row -->|"same write"| roll
  row -->|"nightly, if enabled"| chunk
  row --> read
  chunk --> read
  read --> summ
  span -->|"14 days or less: raw"| read
  span -->|"longer: buckets"| roll
  read --> chart
  roll --> chart
  summ --> chart
```

## How a reading is stored

A reading is a row in the `measurements` table, defined by
[`Measurement`](gh:app/models/measurement.py#Measurement) in `app/models/measurement.py`. Its columns fall into
the two [data tiers](../security/data-tiers.md) that matter here.

**Tier 0, in plain text**, is the series identity: which family and person, `metric_type`,
`custom_metric` (the person's own name for a custom series), `unit`, `measured_at` and the
reading's provenance (`source`, `source_id`, `source_app` and, for a reading saved from document
review, the `document_id` it was read from). A phone's running total for a day, such as steps, also
has a `total_day`, so that a fuller total replaces the earlier one whenever each was sent. So does a
cloud connection's figure for a day that arrived before 10:00 UTC, the time such figures are stored
at: it has the time of the sync until a later sync moves it. Keeping these readable lets the
database select, order and page a series without a key.

**Tier 1, encrypted** under the family's data key, is everything that says something about the
person's body: the value or values, stored as JSON `{value, value2}` in `value_ciphertext` (the
second value is the diastolic reading for blood pressure), and any note. The server decrypts these
only inside the audited
[encryption boundary](../security/encryption-model.md).

`metric_type` is stored as a plain string column rather than a database enum, so adding a new
metric needs no migration. A custom series uses `metric_type=other` with a `custom_metric` name,
which gives it a stable identity for grouping and trends.

### Original and canonical values

People enter values in the unit they think in. One person logs weight in stones, another in
kilograms; a glucose meter reports mg/dL in one country and mmol/L in the next. Every reading has
two forms, and only the first is stored:

- The **original** value and unit stay as entered. They are what the person sees when they edit
  a reading, and they are never rewritten.
- The **canonical** value is the same reading converted into the metric's one canonical unit. It
  is worked out from the original every time the reading is read, in one shared function
  ([`derive_canonical`](gh:app/services/measurement.py)), so there is no second copy to keep in step.

Arithmetic uses the canonical value, so a series logged partly in pounds and partly in kilograms
still has one correct mean.

The rules live in one versioned **unit registry**, `MEASUREMENT_REGISTRY` in
[`app/services/measurement_units.py`](gh:app/services/measurement_units.py#MEASUREMENT_REGISTRY). For each
known metric it gives the canonical unit (kilograms, centimetres, mmHg, mmol/L, °C and so on),
the accepted units and spellings, an exact scale and offset for each conversion (temperature is
affine, not only scaled), and plausibility bounds. `prepare_measurement_value` applies it on every
write:

- A unit the metric does not accept is refused with a 422 (`measurement_unit_unsupported`).
- A value outside the metric's **hard** bounds is refused with a 422
  (`measurement_value_out_of_bounds`). The bounds are generous; they catch corruption such as a
  negative weight, not unusual bodies.
- A value outside the **soft** bounds is accepted, and the clients ask the person to confirm it.

On a read, each reading is `ready` (converted), `custom` (a custom series, kept in its own unit)
or `unconvertible`, when an older or imported reading has a unit or a value the registry does not
accept. An unconvertible reading is kept and shown but left out of arithmetic. The registry carries
a version, `MEASUREMENT_REGISTRY_VERSION`, which every converted reading reports. The client twins
of the conversion logic are listed in the
[twins reference](../../reference/shared-logic-twins.md#measurements-and-charts). The decisions are
[ADR-0045](/adr/0045-canonical-measurement-values) and
[ADR-0077](/adr/0077-canonical-values-are-derived-on-read).

## Compaction: packing old device history

High-rate device data would mean one encrypted row, and one decryption, per reading for ever.
**Compaction** packs it. During a chart read,
[`pack_on_read`](gh:app/services/measurement_compaction.py#pack_on_read) takes device and health-app
readings older than a watermark and packs each series-day into one immutable
[`MeasurementChunk`](gh:app/models/measurement.py#MeasurementChunk): one chunk per person, metric, custom name,
unit, source, originating app and UTC day. The chunk is a delta-encoded, zstd-compressed sample document
([`app/services/measurement_codec.py`](gh:app/services/measurement_codec.py)), encrypted under the
family key and bound to its own id through associated data. The packed rows are then deleted. This
cuts storage for wearable and glucose-monitor history by roughly 50 to 100 times, and the
decryption work on reads by about 100 times.

Compaction is **off by default**. An operator sets `DM_MEASUREMENT_COMPACTION` to `on`.
The watermark is
`DM_MEASUREMENT_COMPACT_AFTER_DAYS`, 30 days by default. The scope is narrow on purpose:

- only device and health-app sources are packed, so manual entries stay editable rows;
- readings with notes, readings mirrored from or to another family, demo families and groups of
  fewer than 24 readings are never packed;
- recent data is always ordinary rows.

A chunk's plain-text columns hold only its identity, its time window and a reading count. They
never hold a minimum, maximum, average or sum: those are health data even in aggregate.

Every reader goes through one function, [`read_series`](gh:app/services/measurement.py#read_series),
which merges rows and unpacked chunks into one ascending series. If a row and a packed sample
share an exact timestamp, the row wins. Unpacked readings carry synthetic ids made from the
chunk id and sample index, so editing or deleting one still works: the server rewrites the chunk.
New code that reads measurements must use `read_series`, or it silently misses compacted history.

Chunks are primary data. They are in encrypted backups as ciphertext, they are re-encrypted by
key rotation, and the portable archive unpacks them into ordinary readings. The compactor takes
the same per-family lock as key rotation, so the two never interleave. The decision is
[ADR-0026](/adr/0026-measurement-compaction).

The compactor decrypts and re-encrypts, so it needs the family's key, and the server
[holds none](../security/encryption-model.md#zero-standing-key-families). So it packs a family's
days with the keys of a chart read, `GET /measurements/daily`, from a login that may write to the
family. Each such read packs for about one second, oldest days first, and at most one read a minute
does so. A long history is therefore packed over many visits, and a family that opens no wide chart
keeps its old readings as ordinary rows.

## Rollups: hour and day buckets for wide charts

A 90-day chart of glucose-monitor data read raw would decrypt about 26,000 readings. Instead,
wide charts read **rollup buckets** from `measurement_daily_rollups`
([`MeasurementDailyRollup`](gh:app/models/measurement.py#MeasurementDailyRollup)). There are two grains in one table:

| Grain | One row per |
| --- | --- |
| `day` | person × metric × custom name × UTC day |
| `hour` | person × metric × custom name × UTC hour, only for hours with readings |

Each bucket's payload is encrypted and holds composable aggregates: count, sum, exact minimum and
maximum with their times, first and last value, the sum of squared deviations, and the same set
for the second value of a paired metric. These combine without error, so hours roll up into days
exactly. A 90-day view reads about 2,160 hour buckets, each with the true extremes of its hour.

Buckets are maintained synchronously. Every write that changes readings re-aggregates the
affected days inside its own encryption boundary (`_refresh_rollups`), and the computation reads
the merged rows-and-chunks view, so a bucket always matches the data. Buckets are a derived cache:
they are left out of backups and archives, and chart reads rebuild them with the keys of the read.

### Coverage: never draw a confident empty chart

A missing bucket is ambiguous. It could mean "no readings" or "the cache was never built", which
happens after a restore, an archive import or a payload version change. So
`GET /families/{id}/measurements/daily` returns an envelope, `{coverage, days}`, instead of a bare
list. Coverage comes from the family's `MeasurementRollupState` row and says whether the cache is
`complete`, whether a rebuild is running (`rebuilding`), how far it was built, and whether the
response was `truncated` by the row cap. A client draws buckets only when coverage is complete and
no rebuild is running; otherwise it falls back to raw readings over a bounded window and says why.

Buckets are keyed on the UTC day and hour on purpose. A key that depended on each viewer's time
zone could not be cached or shared. The clients label buckets accordingly.

The request bounds are settings: `DM_ROLLUP_DEFAULT_WINDOW_DAYS` (1,825 days when no window is
given), `DM_ROLLUP_MAX_DAYS` (3,660; wider is a 422) and `DM_ROLLUP_MAX_ROWS` (20,000; the oldest
buckets are dropped and the response says so). The decision is
[ADR-0023](/adr/0023-rollup-buckets-for-charts).

## Grain routing

Each chart decides where its points come from by the span of its visible window. The thresholds
are constants shared by every client, in
[`web/src/lib/rollup.ts`](gh:web/src/lib/rollup.ts#RAW_MAX_DAYS) and its Android and iOS twins, and by
the server's hub resolver.

| Constant | Value | Meaning |
| --- | --- | --- |
| `RAW_MAX_DAYS` | 14 | Up to this span, plot raw readings. |
| `HOUR_MAX_DAYS` | 90 | Up to this span, plot hour buckets. Wider spans use day buckets. |
| `BUCKET_MAX_DAYS` | 3660 | The server's widest bucket request; an "All" window is clamped to it. |
| `RAW_ANALYTICS_DAYS` | 30 | The raw window the web chart reads when buckets cannot be drawn. |
| `RAW_TIR_DAYS` | 90 | The widest raw window time-in-range will read. |
| `RAW_ESCAPE_DAYS` | 366 | The widest raw window the "Show anyway" escape will read. |
| `SPARSE_READINGS` | 5 | Below this, a series is sparse. |
| `RAW_PROMOTE_MAX_READINGS` | 1000 | A bucketed window with this many readings or fewer is fetched raw instead. |

A bucketed chart draws each bucket's mean as the line and its exact minimum-to-maximum range as a
band, breaks the band across gaps in the data, and labels itself ("hourly mean, shaded hourly
range"). When a chart cannot use the grain its span asks for, it names the reason: the cache is
rebuilding, has not been built, failed to load or mixes units, or the server refused a raw read as
too large (more than 100,000 candidate readings), in which case the chart uses buckets instead.
"Preparing your full history" appears only while a rebuild is running, and the client then asks
again every few seconds until the cache is complete, because each read builds a bit more of it. Where raw readings would answer the
question, the person can choose "Show anyway" to read up to a year of them.

## Why charts never compute statistics over buckets or sampled data

A bucket can answer some questions exactly: the line, the min–max band, count, sum, mean and
standard deviation. Others it cannot answer at all, at any window:

- time in range, which integrates between consecutive readings;
- histograms, the median, the interquartile range and any other percentile;
- time-of-day and day-of-week patterns;
- anything about an individual reading: its id, its note, its unit, or which diastolic value
  belongs to which systolic.

A client that computed one of these from buckets and labelled it a reading-level figure would be
reporting a different statistic under the same name. So the analytics panels take every
reading-level figure from the server's summary, described below, and show none without it.

The same rule applies to sampled data. `GET /families/{id}/measurements` takes `max_points`, which
thins a long series for plotting. It keeps both the lowest and the highest whole reading in each
slice, and for blood pressure the lowest and highest diastolic too, so no spike is lost (`_minmax_decimate` in
[`app/services/measurement.py`](gh:app/services/measurement.py#_minmax_decimate)). It replaced a common
visual downsampling algorithm that, measured on realistic noisy series, could drop the global
maximum. But a thinned payload is still not the data. Keeping the extremes and discarding the
middle inflates the spread: on one 90-day glucose series, the coefficient of variation computed
from the plotted payload read 25.3% against a true 16.5%, and the "readings" figure reported the
size of the payload instead of the number of readings in the window. Worse, the error grew as the window widened,
so variability seemed to worsen when nothing had changed.

`max_points` also limits only the size of the response. The server still reads and decrypts the
whole window first, which is why wide charts use buckets rather than a large raw read. A raw
request with no window and no limit defaults to the last 90 days.

A page that only needs to know which series a person has, and the latest of each, asks
`GET /families/{id}/measurements/index` instead
([`app/services/measurement_index.py`](gh:app/services/measurement_index.py)). It returns every
reading when the last 90 days hold at most 1,000. Otherwise it returns the first and the newest
readings of each series, without opening the rest of a dense one.

## Summaries are computed on the server

Because a client cannot derive honest statistics from what it plots, the server computes them.
`GET /families/{id}/measurements/summary`
([`app/services/measurement_summary.py`](gh:app/services/measurement_summary.py)) aggregates every
reading in the window, inside the same boundary open that decrypts it. It returns the mean,
minimum, maximum, median and interquartile range, both the sample and population standard
deviation, a histogram, and hour-of-day and weekday breakdowns in the caller's time zone. On
request it adds:

- **time-in-range bands**, integrated between consecutive readings, where a gap between two
  readings counts for at most 30 minutes;
- an **ambulatory glucose profile**: every day folded onto one 24-hour axis as a
  5th/25th/50th/75th/95th percentile envelope, with time slots cut in the caller's time zone.
  A slot with no readings is left out, so a gap reads as a gap.

For a paired metric such as blood pressure, the second value has its own histogram and patterns,
computed over the readings that have one.

## Sparse series

Charts are designed for dense data, and a series with one or two readings used to look broken:
a lone dot in an empty fortnight, or "Range 4–4, spread ±0". A sparse series now has its own
rules, shared by every client:

- **Fewer than `SPARSE_READINGS` (5) readings** in a window: the chart spans the whole window the
  client fetched instead of shrinking around the data, every reading gets a marker, and the
  analytics show key figures only. A median of three readings is noise presented as a finding.
- **Promotion to raw.** If a bucketed window holds between 1 and 1,000 readings, the client
  re-fetches it as raw readings. 1,000 is also the raw request's `max_points`, so a promoted
  window is never thinned and reading-level statistics over it are exact. A window is promoted
  only after the coverage check passes and only if the response was not truncated, so the count
  it relies on is trustworthy.
- **Auto-fit.** When a series is opened, the window becomes the narrowest preset, at or above the
  platform's default window, that contains its newest reading. It fits once per person and
  series, and a window the person picks always wins.
- **Honest totals.** The "N readings so far" nudge appears only when the series' all-time total is
  known exactly. "3 readings so far" over a 400-reading history would be false.

## Reference ranges belong to the person

The band a chart shades, and every "within", "above" or "below" verdict, comes from the
**person's own range**, never from a built-in default. A range is a
[`MetricRange`](gh:app/models/metric_range.py) row: one `low`, `high` and `target` per person,
metric and custom name, with a separate diastolic band (`value2_low`, `value2_high`) for blood
pressure. Ranges are Tier 0, because a threshold is not health data in itself.

The server resolves a policy for each series (`resolve_measurement_policy` in
[`app/services/measurement_policy.py`](gh:app/services/measurement_policy.py)):

- `resolved_range` contains only the bounds the person set or accepted. Setting a bound is the
  acceptance, and it is audited.
- `suggested_range` is a general adult reference, or one appropriate to a recorded condition.
  Someone known to be under 18 is never offered the adult reference. A suggestion only pre-fills
  the range editor and the "Choose a range" offer. Nothing is ever judged against it, and it is
  removed from reports and archives, where a condition-based suggestion would disclose the
  condition.
- A "within your range" verdict needs both edges of the range. With one edge, a reading can only
  be above or below it. A blood-pressure verdict needs both the systolic and the diastolic bands.

A stored range remembers the unit it was entered in, and the clients convert it into the unit the
series is shown in, so a glucose range saved in mmol/L still reads correctly when readings switch
to mg/dL. The decision is [ADR-0051](/adr/0051-reference-ranges-belong-to-the-person).

## Where it lives

- Models: [`app/models/measurement.py`](gh:app/models/measurement.py),
  [`app/models/metric_range.py`](gh:app/models/metric_range.py)
- Writing, reading, rollups and decimation:
  [`app/services/measurement.py`](gh:app/services/measurement.py)
- Unit registry: [`app/services/measurement_units.py`](gh:app/services/measurement_units.py)
- Compaction: [`app/services/measurement_compaction.py`](gh:app/services/measurement_compaction.py),
  [`app/services/measurement_codec.py`](gh:app/services/measurement_codec.py)
- Summaries and ranges: [`app/services/measurement_summary.py`](gh:app/services/measurement_summary.py),
  [`app/services/measurement_policy.py`](gh:app/services/measurement_policy.py)
- Endpoints: [`app/api/measurement.py`](gh:app/api/measurement.py)
- Client grain routing: [`web/src/lib/rollup.ts`](gh:web/src/lib/rollup.ts) and its twins
- The shared chart: [`web/src/components/MeasurementChart.tsx`](gh:web/src/components/MeasurementChart.tsx)
