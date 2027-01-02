# Architecture: measurements (time-series)

`app/models/measurement.py` (`Measurement`, `MetricType`), `app/services/
measurement.py`, `app/api/measurement.py`. Per-person readings over time (weight,
height, BP, glucose, …). Tier-0: `metric_type` + `unit` + `measured_at` (so a
series can be ordered/filtered without a key). **Tier-1: the value(s)** — encrypted
as JSON `{value, value2}` under the family DEK (`value2` = diastolic for blood
pressure); decrypted through the audited boundary so the client charts them
(`MeasurementChart`, dependency-free SVG). `MetricType` is stored
`native_enum=False` (varchar) so new metrics never need a migration. **Reminders
reuse the calendar** and are **decoupled from logging (same living-schedule model as
supplements)**: a "take this measurement" reminder is a recurring `CalendarEvent`
with `event_type=measurement` + a `metric_type` (and the `day` recurrence unit for
daily). Logging a reading **never** completes/advances the reminder; instead a
measurement reminder's per-day doneness is computed from the readings
(`satisfied_measurement_days` — any reading of that metric for that member on the
day, cut in the reminder's own `timezone`, else the UTC day), `list_notifications` suppresses it once satisfied (or past), and the recurring
row rolls itself forward via `app.services.schedule.advance_due_reminders`
(`SELF_LOG_REMINDER_TYPES` = measurement + supplement + sleep + cycle + assessment +
checkin + journal, plus a custom reminder: an `other` event with `is_reminder`; ask
`is_reminder_event` / `reminder_event_sql`) from the cron + lazy gen. The "log your sleep" reminder (`event_type=sleep`)
is decoupled the same way
(`satisfied_sleep_days` — a sleep entry whose `night_of` == the reminder day).
Completing a measurement reminder from the calendar (`_resolve`) just rolls the row
forward (no reading is logged — readings need a value; use the notification's "log a
reading" deep-link). Shared roll-forward/advance live in `services/schedule.py`
(`roll_reminder_forward`, `advance_due_reminders`); the satisfied-day helpers are
per-domain (`satisfied_measurement_days`, `satisfied_supplement_days`). BMI is derived client-side from latest
weight+height (`computeBmi`) but can also be logged directly. Frontend:
`MeasurementsCard` on the person page (metric picker + chart + recent list +
`AddMeasurementDialog`, whose `MeasurementPicker` shows the opened series and the last ones the person
typed in as tiles, and the rest in a searchable list); `AddEventDialog` gains a metric selector + daily repeat.

**Charts scale + interpret (built).** `GET /measurements` takes `start`/`end`/`limit`/
`offset`/`max_points`/`custom_metric` (the last narrows `metric_type=other` to one custom series —
see "Sparse series" below); `max_points` **min/max-decimates** each metric series after decryption
(values are Tier-1) so years of dense data (CGM) don't ship in full — clients request
`max_points=1000`. **Decimation emits BOTH extremes of every bucket** (`_minmax_decimate`),
never one representative point: it replaced LTTB, which chose one point per bucket by triangle
area and — despite its docstring — gave no guarantee the bucket's extreme survived (measured on
noisy series it dropped the global maximum outright; `tests/test_measurement_downsample.py`
pins the replacement). A paired series (blood pressure) keeps each bucket's `value2` extremes too, in the
same budget. Whole readings are emitted, so `value2` stays paired with its own
systolic and per-reading id/unit/provenance stay truthful. Note `max_points` bounds the
PAYLOAD, not the server's work — the window is read and decrypted in full before decimation,
which is why wide charts should use the rollup grains below instead
(ADR-0023 and `devdocs/docs/explanation/design/measurements.md`; the binding contract: hourly + daily buckets carrying
each bucket's EXACT min/max, the coverage envelope that stops a client rendering an unbuilt
cache, and the list of statistics — time-in-range, histograms, order statistics, time-of-day
bars — that may NEVER be computed from a bucket). **The endpoint DEFAULTS to the last 90 days** when `start`, `end` and
`limit` are all absent (an explicit `start` far in the past = the all-time escape hatch), so
an unbounded call never decrypts a decade of CGM; the per-row decrypt loop runs off the event
loop via `asyncio.to_thread`, and `offset` gives server-side pagination (bounded `le=1_000_000_000`
on the internal AND `/api/v1` routes — v1 calls the internal function directly, so its own `Query`
must carry the bound — so an absurd value is a 422, not an overflow 500 once `offset + limit`
reaches SQL `LIMIT`; `MeasurementUpdate.unit` is `max_length=20` like create, since the column is
`String(20)`). The shared chart
(`web/src/components/MeasurementChart.tsx` ↔ Android `PersonScreen.kt` `MeasurementChart` ↔ iOS
`UI/MeasurementChart.swift`) has **preset windows (7D/14D/30D/90D/1Y/All) + custom range**, a
**reference band** (built-in `metricNormalRange`, or explicit `refLow`/`refHigh` for lab analyte
ranges) + optional **target** line, and a **trend insight** (newer-half vs older-half mean).
Android uses one pointer to scrub the nearest visible point continuously and two pointers to
pinch-zoom; web and iOS temporarily retain drag-to-select-a-span zoom (web also has mouse hover
and iOS tap inspection). The gesture parity gap is tracked as an issue.
`showControls=false` where a parent owns its own window selector (Sleep). **The visible window
now drives a server-side refetch** (so 7D/30D presets show that window's dense data, not a
slice of one all-time downsample): the parent owns a controlled range and refetches with
`start`/`end` per selection — web `rangeFetchBounds` (`web/src/lib/timeRange.ts`) ↔ Android
`TimeRangeSel` (`ui/TimeRange.kt`) ↔ iOS `UI/TimeRange.swift` — rather than the `onRangeChange`
callback (the parent, not the chart, knows the preset→date mapping incl. "All"→`1900-01-01`). Most other time-series list endpoints are
bounded the same way: `events`/`sleep-entries`/
`doses` default to a 366-day lookback (events keep all future), `notifications` to 30 days,
and `workout-sessions`/`records`/`assessments`/`lab-panels`/`supplement-intakes` take a
`limit`; clients pass explicit windows for lifetime views (PR boards fetch all-time).

**Measurement chunk compaction (built — ADR-0026).**
Device/health_app readings older than a watermark (`DM_MEASUREMENT_COMPACT_AFTER_DAYS`, default
30 — beyond the connectors' 2-day incremental overlap; a full-lookback pull dedups against chunks
too — direct OAuth connectors via the source-scoped
`connector_ingest.persist_pulled_samples`, `/measurements/batch` `overwrite` via
`overwrite_chunk_readings` — so neither re-inserts a packed reading, unless the packed day can't be
read: that day is never rewritten, and what a phone, LibreView or cloud sync brings is stored as rows
beside it (if the day ever becomes readable, the row wins over a packed reading of the same source, unit and instant); a non-overwrite batch item
dedups, against rows and chunks, only in a batch with `keep_stored`: `stored_already` leaves out what an `overwrite`
would replace, for a phone's first full year) are packed during chart reads
(`pack_on_read` below, only with `DM_MEASUREMENT_COMPACTION=on`,
default off in code, `on` in the hosted deployment and `.env.example`) into one immutable **`MeasurementChunk`** per (member, metric, custom_metric, unit,
source, source_id, UTC day): a delta-encoded, zstd-compressed, encrypted document
(`app/services/measurement_codec.py`; AAD `measurement_chunk:<id>`; Tier-0 = identity + window +
`count`, NEVER value aggregates) — ~50-100× less storage and ~100× fewer GCM ops for wearable/CGM
history. The packed rows are then deleted; recent data always stays as editable rows.
**One shared reader** (`read_series` in `app/services/measurement.py`) merges rows + exploded
chunks for `GET /measurements`, the trigger engine, and the physician report (the latter two
inject their already-open cipher — one unwrap preserved); on an exact-timestamp collision the
ROW wins, the same dedup rule rollup maintenance applies (`_refresh_rollups`/`backfill_rollups`
are chunk-aware — the rollup always equals the merged view; a day with a reading that can't be
read is never summed without it: the write goes ahead, the day's buckets are dropped and the
family's cache is marked stale, while the rebuild still stops there). The
worker holds no family key, so `rebuild_sealed_rollups` rebuilds a stale cache inside a keyed
`GET /measurements/daily`: a bounded slice per read, only for a login that may write, committed
window by window before the request takes a lock. When readings stored without keys wait and the
grant left out the ingest seed, that read (and a save of a typed series name) answers the 428
`vault_pending_batches`, and the client sends it again with the seed. A write whose first day is known passes `since`
to `mark_rollups_stale`, so the days before it stay trusted. Exploded readings carry
**synthetic resolvable ids** (chunk-id prefix + sample index): `PATCH`/`DELETE
/measurements/{id}` fall back to chunk rewrite (delete = new chunk without the sample; edit =
extract to an ordinary row), so per-reading affordances and GDPR erasure keep working with
**zero client changes and zero contract changes**. Scope rules (binding): only device/health_app
sources pack; noted rows, mirrors (`origin_id`), primaries with live mirrors, demo families, and
groups < 24 readings never pack. The compactor (`app/services/measurement_compaction.py`)
verifies every chunk in memory before commit, takes the per-family advisory crypto lock that
`rotate_tno_family_keys` also takes (`app/security/locks.py` — never interleave chunking with a
key change), and opens a fresh lease for each group, committing that group's `key_unwrap` audit
through an independent Session BEFORE decrypting. `pack_on_read` packs a family inside a keyed
`GET /measurements/daily` whose cache is complete, for about a second at most once a minute, for a
login that may write, under the same worker principal and audit rows. A group too small to pack is
left out at discovery. Chunks are **primary data**: in `BACKUP_TABLES` (ciphertext
verbatim, ids preserved), in `ENCRYPTED_MODELS` (the key change), and the portable archive
**explodes them into plain readings** (import recreates rows; the compactor re-packs). Bulk
`DELETE /measurements?source=` deletes matching chunks too. When adding a new raw-row reader
over measurements, go through `read_series` or it silently misses compacted history.
(`read_series` also backs `GET /api/v1/measurements/latest` — the Home Assistant
plugin's polling primitive; see `integrations/CLAUDE.md` — and its session twin
`GET /families/{id}/measurements/latest`, the web tiles' headline read, which carries its own
closed per-family budget `measurements.latest.family` rather than cost debt.)

**The 90-day index names series without reading them in full** (`GET /families/{id}/measurements/index?member_id=`,
`app/services/measurement_index.py`; web `measurementIndexQuery`). The Measurements page, the person card and the
tiles share it. A window of at most 1,000 readings comes back whole (`complete`). A larger one comes back as the
first and newest nine readings of every series, the newest in each unit, and every weight, height, waist or hip
reading left out of calculations, so the picker, the latest figures, the person card's list and the body
composition come out as they would from the whole window. Every weight, height, waist, hip and
custom reading is still opened, because only opening a reading tells whether it needs review or which
name it carries. A new use of the index must be added to `_part_of` first: `tests/test_measurement_index.py`
compares it with the full read. Both phones use it too: the Measurements screen for a window inside the 90 days,
and the person page through `personReadings` (Android `ui/TileSeries.kt` ↔ iOS `UI/TileSeries.swift`), with day
buckets for the lines of a dense series and the raw read only when the buckets cannot draw. Offline, the saved
measurements answer as a complete index.

**Window summaries are computed SERVER-SIDE (`GET .../measurements/summary`).** A client may
not derive a statistic from the series it was handed to plot: `max_points` min/max-decimation
keeps both extremes of each bucket and throws the middle away, so CV taken from a 90-day CGM
payload read **25.3% against a true 16.5%** and "readings" reported the payload size (999) rather
than the window's 8,640 — and because the error scales with how hard decimation bites, widening
14D→90D made glycaemic variability appear to worsen when nothing had changed
`app/services/measurement_summary.py` therefore aggregates
once, over every reading, inside the same boundary open that already decrypts the window:
mean/min/max/median/IQR, **both** spreads (`sd` sample + `sd_population` — the consensus %CV is
defined against the latter), a histogram, by-hour/by-weekday breakdowns cut in the caller's `tz`,
optional time-in-range `bands` (integrated BETWEEN consecutive readings, never interpolated across
a gap over `TIR_MAX_GAP_SECONDS` = 30 min), and an optional **AGP day-overlay `profile`**
(`agp_slots=N`: every day collapsed onto one 24-hour axis as a p5/p25/p50/p75/p95 envelope, slots
cut in the caller's timezone, **empty slots omitted rather than interpolated** so a gap reads as a
gap). Each slot also counts `days_observed`, the distinct dates in `tz` with a reading in it, and every
client draws the pattern only where `agpPattern` allows it: a slot needs 3 readings on 3 days, and
usable slots must fill half the day with 3 in a row somewhere. Otherwise it says there are not enough
readings. These thresholds describe coverage; they are not a clinical standard. A paired metric's second value (`value2`, `PairedSummary`) carries its own `histogram`,
`by_hour` and `by_weekday` (same `hist_bins` and `tz`, over the readings that HAVE a `value2`, so
its histogram sums to `value2.n`), so a BP panel never reduces a decimated payload for its
diastolic charts; `bands`/`profile` are deliberately not paired (time-weighted TIR and AGP mean
nothing for spot BP readings). The same rule as the rollup contract applies one level up: reading-level statistics may come
neither from a bucket nor from a `max_points` response. Siblings on the same router:
`GET /measurement-bounds` (the plausibility table the clients validate against — hard bounds
reject, soft bounds only flag) and `GET .../measurements/outliers` (readings outside their metric's
*soft* band, honouring a personal `MetricRange` override). Clients: web `MetricAnalyticsPanel` /
`GlucoseAnalyticsCard` / `AgpChart` ↔ Android `ui/Analytics.kt` / `ui/GlucoseAnalytics.kt` / `ui/AgpChart.kt` ↔ iOS
`UI/Analytics.swift` / `UI/GlucoseAnalytics.swift` / `UI/AgpChart.swift`. The phones read it for the exact window on
screen on the Measurements screen, the person page's glucose card and the hub glucose panel, with 48 AGP slots for
glucose. They work out no reading-level figure themselves: while it loads, when it fails (with **Try again**) or
offline, a message stands in place of the figures.

**Dedicated Measurements page + per-person reference ranges (built).** A standalone
**Measurements** page/screen (web `pages/MeasurementsPage.tsx` + nav; Android
`ui/MeasurementsScreen.kt` + `Dest.Measurements`; iOS `Screens/MeasurementsScreen.swift`) is the one place to pick a person +
metric, chart the series (shared chart with the 7D/…/Custom selector), and edit the
metric's reference band inline; the person-page `MeasurementsCard` is a compact summary
that deep-links here (`/measurements?member=&metric=` / `measurements/{memberId}`). The
band a chart shades is the **person's own range** (user-owned ranges, 2026-11-05): `MetricRange`
(`app/models/metric_range.py`, **Tier-0** — thresholds aren't PHI) stores one
`{low, high, target}` per `(member, metric_type, custom_metric)`. A reading is judged ONLY against a range
the person set or accepted — a stored bound IS the acceptance (audited `metric_range_set`), so there is no
extra column. `resolve_measurement_policy` returns `resolved_range` with PERSONAL components only (label
`Personal target`, else `No reference`: no verdict, shaded band, range share or hub `in_range`), and a
separate `suggested_range` (condition-based, else the general adult reference, which nobody known to be under 18 gets: `minor`) that is NEVER judged
against: it only pre-fills the editor / the **Choose a range** offer and is nulled for reports, non-app
hub modes and the archive (a condition-based suggestion would disclose a condition). A within/normal
verdict needs BOTH edges personal (one edge reports only high/low; a paired BP verdict needs both pairs).
The built-in numbers (`_GENERAL`, client `metricNormalRange`) survive only as that suggestion and the
editor's offline fallback; DELETE removes the row (and the star), "Remove my range" PUTs null bounds for a
favourite. Fixed-limit judgements (BP staging, urgency, glucose consensus bands) are
NOT gated yet — an open decision (tracked as an issue); the lab panic
thresholds were removed 2026-11-13. **The log dialog offers the range** (2026-11-13): while the person has no
personal bound for the series being logged (and it is not a per-day total), the capture line reads "No range
set yet" with **Choose a range**, opening the canonical `EditRangeDialog` pre-filled from the delivered
`suggested_range`; it never gates Save, is disabled while the reading saves, and is not shown when the policy
is unavailable (offline/failed) or in compact review rows (`offersRangeChoice` twin: web `lib/ranges.ts` ↔
Android `ui/Ranges.kt` ↔ iOS `UI/Metrics.swift`). `GET/PUT/DELETE
.../metric-ranges` (`app/api/measurement.py`, realtime resource `metric-ranges`,
audited `metric_range_set`/`_delete`). The row also carries the diastolic band
(`value2_low`/`value2_high`), and **PUT REPLACES it** — a body that omits `value2_*` clears a stored
diastolic band — so every client's editor sends the diastolic pair for blood pressure (Android/iOS
since 2026-09-27; an inverted band is a 422 and an inline error). Pinned by
`tests/test_metric_range.py`. The override→default resolution + the shared
`EditRangeDialog` live in one place per client (web `lib/schedule.ts` `effectiveRange`/
`findRangeOverride` + `components/EditRangeDialog.tsx`; Android `ui/Metrics.kt`
`effectiveRange`/`metricNormalRange` + `MeasurementsScreen.kt` `EditRangeDialog`; iOS
`UI/Metrics.swift` + `Screens/MeasurementsScreen.swift` `EditRangeDialog`) and are
reused by both the page and the person-page card. The page's range row captions the band " · your range" (all clients; there is no default to be "custom" against) for a
personal target — an unset metric reads "none set" with a **Choose a range** button (writers only) that
opens the editor pre-filled from `suggested_range`; the editor offers **Use suggested range** (fills only the
sides the person has not set, keeps `target`) and **Remove my range**. A stored override carries the `unit` it
was entered in; `effectiveRange` **auto-converts** it into the unit the series is currently
shown in (and `EditRangeDialog` prefills converted, saving in the current unit), so a glucose
band saved in mmol/L still reads right if readings switch to mg/dL — via the
`convertMetricValue` twin (`web/src/lib/units.ts` ↔ `ui/Metrics.kt`; glucose/temperature/
mass/length, unknown units pass through unchanged). Defaults are already unit-aware in
`metricNormalRange`, so only overrides need conversion.

**At-a-glance sparklines (built).** `MeasurementSparklines` (web `components/MeasurementSparklines.tsx`
↔ Android `ui/MeasurementsScreen.kt` `MeasurementSparklines` ↔ iOS `Screens/MeasurementsScreen.swift`
`MeasurementSparklines`) shows a tile per metric for the **5
most recently-updated series** — latest value + a mini sparkline (a tile with fewer than 2 values
shows a text line instead — see "Sparse series" below). Shown above the person-page
`MeasurementsCard` (tiles link to the detailed Measurements page) and atop the Measurements page/screen
(tiles switch the active metric in place via an `onPick` callback). The full measurements section + chart
stay; the snapshot is an overview. **Web reads a dense person's tiles without decrypting their window**
(`web/src/lib/tileSeries.ts`): day buckets draw the line and `GET .../measurements/latest` supplies the
headline, since a bucket has no reading identity, timestamp or systolic/diastolic pair. A daily total's
headline comes from the one-day policy summary's `daily_totals.total` (the account day, never a UTC bucket):
it reads "—" until that lands and says the total is unavailable if it fails, while a raw tile keeps its own
sum only when no summary answers. A window holding at most
`RAW_PROMOTE_MAX_READINGS`, a custom series on two scales (which `/measurements/daily` splits into ordinary
rows) and a failed read take the shared index, which holds a sparse window whole. Only a dense window whose
buckets cannot draw (an unbuilt, rebuilding or truncated cache, or mixed units) keeps the raw 90-day read. A dense tile's line is therefore
one daily mean per day. On both phones the person page, and Android's Me page, draw the same way from `personReadings`;
iOS's Measurements screen reads its tiles' lines apart from the chart, by the same rule. iOS's Me page still reads raw, because its readiness card needs every reading (tracked
as an issue).

**Per-metric analytics panel (built).** Below the chart on the Measurements page each metric shows an
analytics panel: **blood_glucose** renders the richer `GlucoseAnalyticsCard` (Time-in-Range/eA1c); every
other **preset** gets a bespoke insight block (blood_pressure → paired avg + ACC/AHA category +
"Below 130/80", the stage-1 share of readings with BOTH values, both adults' cut-points: someone known
to be under 18 (at death for the deceased) gets the average alone. The server summary withholds them
(`is_known_minor`: `bp_below_stage1` null, no stage verdict, only the person's own range judges;
twin `isKnownMinor` in `web/src/lib/analytics.ts` (web and viewer) and both phone apps), so web, shared reports and the AI connector
follow it, and the phones pass `minor` to `metricInsightTiles`;
weight → net change; bmi → category (adult cut-points, so only for an adult or an unknown age —
a known child under 18 — aged at death for the deceased — gets `BMI_CHILD_NOTE` pointing to Growth instead, here and on the body-composition
tile; `bmiCategory(bmi, minor)` twin in `web/src/lib/analytics.ts` ↔ Android `ui/Analytics.kt` ↔ iOS
`UI/Analytics.swift`. The tile card's `whtrCategory`/`whrCategory`/`briCategory` take the same `minor`
(`isKnownMinor`; phones `minorIfRead`, null while the row is unread: no category and no note) and return none for a known child, with one `SHAPE_CHILD_NOTE` under the figures); heart_rate,
temperature and oxygen_saturation → none, the average, latest and range say it; inr → share in the person's own range); **custom**
metrics (and presets without a block) get generic stats + reference-range adherence. **Panel layout is
progressive-disclosure (all three clients, kept in lockstep; tiered by how many readings the window holds —
see "Sparse series" below):** it **leads with one figure** (the average; for a cumulative metric the daily
average), the reading or day count beside the title, then **rows** with the plain-language insight (category / % in
range / TTR), the latest value and the range, each figure once (`panelFigures`), and a **semantically-toned recent-trend
pill** via the `metricGoodDirection`/`trendTone` twin — a rise in steps/HRV is sage-good, a rise in resting HR
ochre-concerning, a direction-neutral metric steel-informational; the chart-header trend pill uses the same
tone), then the **time-in-range bar** always visible; the **raw statistics** (median/**middle-50% (IQR)**/**spread
(SD)**/**consistency (CV)** — plainer labels with hover/`title` explanations) collapse under a **"More
statistics"** disclosure (no CV for a temperature: `isIntervalScale`, since 0° is an arbitrary point and the
percentage would depend on the unit), and the **value-distribution histogram** + **time-of-day/weekday pattern bars** (one
named row per bucket; a cumulative metric shows its weekday averages without a tap) +
population-percentile block collapse under **"Distribution & patterns"** (web `Disclosure` ↔ Android
`ExpandSection`, collapsed by default). Charts carry axis labels + a text alternative (the histogram sets
`role="img"`/`contentDescription`; each pattern bar has its value as text). Shared math is a twin: web `lib/analytics.ts` +
`components/MetricAnalyticsPanel.tsx` ↔ Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` (`bpCategory`,
`bmiCategory`, the `*FromSummary` mappers; `sparseStatsHint` on the phones) wired in `MeasurementsScreen`. **Blood
pressure is a pair:** paired key figures (Latest "120/80 mmHg" from one reading, and Range;
the average shows once, as the "Average BP" insight), a range bar judged on both bands with a caption, six titled
systolic/diastolic distribution and pattern charts (the diastolic ones from `summary.value2`), " (systolic)" on the
"More statistics" labels. A generic panel (not BP,
cumulative, bucketed or sparse) notes when extreme readings pull the average (C4 fences), and the
shared chart offers "Focus on usual readings" on raw non-cumulative charts — see the root
CLAUDE.md twins.

**Chart gap-breaking + cumulative snapshot (built).** The line chart (`MeasurementChart` web ↔ Android
`PersonScreen.kt` ↔ iOS `UI/MeasurementChart.swift`) **breaks the line across long gaps** (threshold = max(2h,
4× the typical inter-reading gap)) so a watch taken off overnight doesn't draw a misleading straight jump
between clusters — dots still render. `MeasurementSparklines` (all three clients) is **cumulative-aware**:
for steps/distance/calories the tile headline + sparkline use **daily totals** (matching the chart's daily
bars), not the last partial reading.

**One source per day (ADR-0076).** The phone's merged total and a cloud wearable's report the same day,
so every sum of a cumulative day goes through `day_total_sources.counted_in_day_total` (twins in the root
CLAUDE.md list): the summary's `daily_totals`, rollup buckets (chosen per UTC day before the hours are
cut, so hour totals add up to the day), hub tiles, triggers, the doctor report's rows, the archive's
buckets and the viewer. A bucket whose readings were all left out has `total: null` while its count and
extremes stay.

**Sparse series (built 2026-09-26).** One mood reading logged 32 days ago rendered as a broken
dashboard: a "Latest" headline over an empty 14-day plot, a lone dot in a ±12-hour void at 30D,
"hourly mean · n = 1 hour" at 90D, and "Range 4–4 · Spread ±0 · Consistency 0%". Everything below is on
web, Android and iOS and is derived from data the clients already
fetch, plus one additive filter. The constants are twins — `SPARSE_READINGS = 5` and
`RAW_PROMOTE_MAX_READINGS = 1000` in `rollup.ts` ↔ `Rollup.kt` ↔ `Rollup.swift`:
- **`custom_metric` filter.** `GET /measurements` and `GET /measurements/summary` take an optional
  `custom_metric` (Tier-0, filtered in SQL through `read_series`). Every custom series shares
  `metric_type=other`, so without it a denser sibling (hydration logs several a day) crowded a mood reading
  out of "the newest 50", an exact total was unknowable, and a promoted `other:*` window decrypted every
  custom reading the person ever logged. Clients pass it whenever the active series is `other:<name>`;
  `/api/v1` passes `custom_metric=None` explicitly (it calls the internal endpoint function directly, so every
  param must be passed). Pinned by `tests/test_measurement_custom_filter.py`.
- **Auto-fit** (`autoFitPreset`, `timeRange.ts` ↔ `TimeRange.kt` ↔ `TimeRange.swift`). The window becomes the
  narrowest of 14D/30D/90D/1Y/All, at or above the platform's own default (`floor`: web `"14d"`,
  Android/iOS `"90d"`), that holds the series' newest reading. A preset holds it only if the reading is at
  least one day inside its edge, because the fetch floor is a local date the server reads in its own zone.
  It fits ONCE per (person, series) scope, and only after that scope's newest-reading source has answered
  (web: the 90-day index and the probe; Android/iOS: the member-wide fetch and the probe — until the
  member-wide fetch lands the active series is only the `"weight"` placeholder). A newer reading in the same
  scope (e.g. one logged from the nudge) never re-fits or snaps the window back. The newest reading comes
  from ONE all-time probe per series — `GET /measurements?member_id&metric_type[&custom_metric]&limit=50`,
  no start/end (limit-only reads all-time; the 50 is web `RECENT_LIMIT` in `MeasurementsPage` ↔ Android
  `SERIES_PROBE_LIMIT` ↔ iOS `seriesProbeLimit`) — keyed on member + series (plus the refresh tick), never
  on the window, or auto-fit loops. Web's newest is the later of the index's and the probe's. A pick (a
  chip, a custom range, the empty-window button, the glucose card's range control) is visit-scoped: it
  stops auto-fit for the rest of the visit and survives metric changes. On a person change web keeps the
  window, while Android (`remember(memberId)`) and iOS (`onChange(of: memberId)`) reset it to 90D — and
  after a pick that next person is not auto-fitted either. setRange runs only when the preset changes.
- **Empty window.** Shown only when the newest reading PREDATES the CHOSEN window's own fetch floor (it
  lies outside the window) — never because a coverage-fallback clamp emptied the fetch, where the reading
  may sit inside the chosen window and "no readings in the last year" would be false. A newest reading
  AFTER a custom range's end proves nothing (older readings can still sit inside the range), so it
  doesn't count. The gate is a twin: Android `ui/TimeRange.kt` ↔ iOS `UI/TimeRange.swift`
  `newestPredatesWindow` (web inlines it as `emptyWindow` in `MeasurementsPage`). The plot reads
  "No {series} readings {`windowPhrase`} · latest {reading} on {date}" with a
  `showWindowLabel(autoFitPreset(latest))` button that sets that window (mobile hides the button when
  that preset is already the window). The nudge still shows under this line — the total is about the
  series, not the window.
- **Sparse → raw promotion.** After a USABLE bucket fetch (coverage gate passed, no mixed units, and NOT
  `coverage.truncated` — a truncated response didn't count the whole window), a window
  whose buckets hold 1…`RAW_PROMOTE_MAX_READINGS` readings (`shouldPromoteToRaw`) is re-fetched raw and
  reported as `grain = "raw"`. It is decided in the SAME load as the bucket fetch that counted it (a
  separate load reads the previous window's count and can fire a decade-wide raw fetch for a dense series).
  The raw fetch starts at the bucket fetch's clamped start with NO `end` for presets/All (an end DATE is read
  as midnight and drops today); a custom range keeps its own bounds — what was counted is what is fetched.
  The page's analytics (raw query AND, on web, the summary) then use exactly that window instead of
  `RAW_ANALYTICS_DAYS`, and the "Analytics cover the last 30 days" note is suppressed. The coverage
  fallback, its clamp and "Show anyway" are unchanged. Why this is safe: a promoted window holds at
  most 1000 readings, the raw fetch's `max_points`, so it is never decimated.
- **Sparse chart domain.** The chart takes an optional `domain`: the window the series fetcher ACTUALLY
  fetched, `{ startMs: number | null, endMs }` — never the selected range, because in a coverage fallback the
  data is a bounded raw window while the range says 1Y/All. It is
  passed only to a RAW-grain chart: a few buckets can hold thousands of readings (after promotion a
  bucketed chart always holds > 1000), so they are not sparse. Live apps pass `startMs: null` for All (the
  chart then starts at the first reading, not at a clamp years earlier). Below `SPARSE_READINGS` points the
  x-window is `[min(startMs ?? first, first), max(endMs, last)]` — the `min` because a fetch floor is a local
  DATE, so a reading from the morning of the first day can precede a precise `startMs`, and cutting it
  would re-create the one-reading "No readings in this range" bug — then a zero span widens to ±½ day and
  the plot is padded 3 % each side. The x-axis dates and the text alternative name the UNPADDED window;
  only the plot is padded. Zoom still wins; a caller that passes no domain (Sleep, Labs, Nutrition,
  Exercise, Assessments, …) keeps its data-extent x-axis. Regimen-lane detail (`DOT_MAX_DAYS`) is decided
  from the widened window. With a domain, Android/iOS draw one reading as a dot instead of "Add another
  reading to see a trend." The pure window maths is a twin — Android `ui/PersonScreen.kt`
  `chartWindow`/`ChartWindow` ↔ iOS `UI/MeasurementChart.swift` `chartWindow`/`ChartWindow` (web inlines it
  in `MeasurementChart.tsx`'s `view` memo), pinned by `SparseSeriesTest.kt` ↔ `SparseSeriesTests.swift`. A
  unitless custom series now gets a Y-axis title (`seriesLabel`) — it had none, against the binding
  axis-label rule. A sparse chart also **marks every reading** with the marker the `discrete` mode draws,
  not only the newest: one to four markers ARE the data, and a bare line through three readings with
  only the newest marked reads as a trajectory. The connector width and the area fill still follow
  `discrete` alone, and a dense chart keeps its latest-only marker. Twin: Android `PersonScreen.kt` ↔ iOS
  `MeasurementChart.swift` `appliesSparseDomain(count, domain)` (the condition `chartWindow` spans the
  domain on) + `markEveryReading(discrete, sparse)`; web inlines them as `sparse`/`markEvery` (plus a
  `grain === "raw"` check the mobile callers make by passing the domain only to a raw-grain chart), and a
  web `discrete` chart (Assessments) now draws exactly one marker per reading — it used to stack a second
  titled one on the newest. iOS has no `discrete` mode, so it passes `false`.
- **Withheld below `SPARSE_READINGS` points:** the 7-day moving-average switch AND its `trendLine` prop (a
  persisted "on" would otherwise still draw it), and the chart-header trend pill on the web page and
  person card (it showed at 4 while the panel said patterns start at 5). On Android and iOS the trend
  caption lives INSIDE the shared chart (`trendInsight` in `PersonScreen.kt` ↔ `trendInsightValues` in
  `MeasurementChart.swift`), so the ≥ 5 gate applies to every caller: Labs, Exercise, Assessments and the
  rest lose that caption at exactly 4 points even though they pass no domain. A temperature never shows
  it (`isIntervalScale`), nor does a custom series kept in °C or °F. The web chart's
  accessible-direction text ("steady" / "trending up/down") likewise needs 5 points on every caller.
  The analytics twins' own `< 4` trend guard is unchanged.
- **Person-page card.** Web `MeasurementsCard` is today-anchored, so it auto-fits too (floor 14D, from its
  own 90-day index) and passes its fetched `domain`. The Android and iOS cards (`MeasurementsBody` in
  `PersonScreen.kt` / `PersonSections.swift`) are uncontrolled charts whose presets anchor on the latest
  reading and clamp to the first, so they never open empty; they get no domain, so one reading there
  still reads "Add another reading to see a trend." (tracked as an issue).
- **Analytics tiers** (the summary's `analytics_tier`, from its `analytics_count`: readings, or DAYS for a
  cumulative metric). `hidden` (n < 2): the panel renders nothing and
  the page renders no analytics column at all (no stray disclaimer or window note). `sparse` (2 ≤ n < 5):
  header count, insight block, key figures and the `sparseStatsHint` line; the trend pill, time-in-range
  bar, "More statistics" and "Distribution & patterns" are hidden, and the insight block keeps its
  categories, counts, extremes and ratios but drops every percentage-of-readings share — BP "Below
  130/80", INR "In range" and the generic
  "Within range" — because "100% · Within range" of three readings is the claim the hidden time-in-range
  bar avoids; a block left with nothing renders nothing. Twin: web `MetricAnalyticsPanel` `metricInsights` ↔ Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` `metricInsightTiles`, pinned by
  `MetricAnalyticsPanel.test.tsx` ↔ `AnalyticsPanelTest.kt` ↔ `AnalyticsPanelTests.swift`. `full`: everything.
  The tier is the same whether the chart draws readings or buckets. The clinician report (`ReportView` —
  share link, print, PDF) passes `sparseHint={false}`: the tiers apply there too, but "appear once there
  are 5 readings in this window" means nothing in a report.
- **Single-reading tile.** A sparkline tile with fewer than 2 values shows a muted
  `1 reading · {short date}` — or `Latest · {short date}` when the tile's data holds more than one reading
  (one day of step readings folds to one value; a sparkline-days preference can leave fewer than 2) — and
  no trend row. The count is the series' readings in the tile's data, never `values.length`; a
  reference-band status still shows. The date is the newest reading's, in the account's format and timezone. This lives in
  `MeasurementSparklines`, NOT the `Sparkline` primitive — the Home briefing and the digest use that. The
  line is a twin: Android `ui/MeasurementsScreen.kt` `singleReadingTileLine` ↔ iOS
  `Screens/MeasurementsScreen.swift` `singleReadingTileLine` (web inlines it in `MeasurementSparklines`);
  mobile formats the date with `fmtDay` (`DateFormat.kt` ↔ `DateFormat.swift`, the full date format).
- **Nudge.** Below the chart (and under the empty-window line), whenever `sparseNudge(total)` is non-null:
  "1 reading so far · log another to start a trend" /
  "{n} readings so far · statistics and patterns appear at 5". `total` is passed only when known EXACTLY
  (the all-time probe returned fewer than its 50-row limit) and only from a LIVE response — a vault-served
  one ignores `limit` and holds 90 days, so mobile skips it (and promotion) while offline. The whole line is
  write-gated (web `WriteGate`, Android `editable`, iOS its equivalent); its `+ Log {series}` button opens
  the add dialog pre-set to the series (web: `defaultMetric="other"` + the RAW custom name, never the
  humanised label, with `key={activeKey}` because the dialog's state is initial-only). Not on the person
  card, not in the viewer.
- **`isCumulativeMetric`** (`schedule.ts` ↔ `Metrics.kt` ↔ `Metrics.swift`): a bare `energy` is a
  self-rated score (the check-in writes 0–10), not a tally — only `(active|total|basal|resting) energy` and
  `energy burned|expended` sum as kilocalories.
- **Viewer** (read-only): the shared chart + panel carry the tiers and the sparse domain; it promotes by the
  same predicate over the window's day buckets, passes the domain to a raw-grain chart only (as live), and
  its domain is the UNCLAMPED preset window anchored on the
  series' last reading (the archive, never the wall clock, is its "now"; All starts at the series' first
  UTC day, `seriesDomain` in `viewer/src/data/series.ts`). That is safe offline because the archive is
  complete on disk, so an empty stretch really is empty. Until every shard of a promoted window has
  arrived (`rangeDelivered`) it keeps drawing the day buckets it counted, as web's fetcher keeps its
  bucket points while the promoted raw read is in flight. No auto-fit, no nudge, no empty-window line.

**Extended analytics (built).** The Measurements analytics also show **time-of-day** + **day-of-week**
pattern bars (`partOfDayFromSummary`/`weekdayFromSummary`), an optional **7-day moving-average overlay** on the
chart (`trendLine` prop + a toggle; trailing window, dashed line; both withheld below `SPARSE_READINGS` points),
and a **workout-type breakdown** (`ActivityBreakdownCard` — sessions per `activity_type` over 90 days).
(**Not built:** a general cross-metric correlations card. The primitives exist and are twinned —
`pearson`/`dailySeriesMap`/`alignByDay`/`correlationLabel` in `lib/analytics.ts` ↔ `ui/Analytics.kt` —
but they are wired ONLY into the episode-trigger path (`lib/episodes.ts`). A general "what affects my
X" sweep needs a pairing heuristic first, or it dredges noise out of every metric pair — tracked
as an issue.) The
**Nutrition** page shows a **calorie-balance** card (intake from the diary vs expended from synced
`other:calories_burned` readings vs net) — web `pages/NutritionPage.tsx` `CalorieBalance` ↔ Android
`NutritionScreen.kt` `CalorieBalanceCard`.

**Wearable vitals are first-class metrics (built).** HRV, resting heart rate, VO₂ max and the
calorie tallies used to arrive from connectors as CUSTOM series (`metric_type='other'` +
`custom_metric='hrv'`), which meant no reference band, no semantic trend direction and no
bespoke analytics. They are now `MetricType` values: **`hrv`** (RMSSD), **`hrv_sdnn`** (Apple's
SDNN — kept SEPARATE on purpose, the two statistics are not interchangeable and conflating them
invents trends), **`resting_heart_rate`**, **`vo2max`**, **`calories_burned`**, **`active_calories`**.
`MetricType` is `native_enum=False`, so adding them needed no enum migration. **Legacy rows keep
the old spelling**, so the series key normalises: `promotedMetricFor` +
`measurementSeriesKey` (web `lib/schedule.ts`) ↔ `promotedMetricFor` + `seriesKeyOf`
(Android `ui/Metrics.kt` / `MeasurementsScreen.kt`) fold `other:hrv` onto `hrv` — correctness does
NOT depend on the stored rows having been relabelled. Deliberate calls: **no
population band for hrv/hrv_sdnn/vo2max** (they vary too much with age/sex/method for a fixed band
to mean anything — only a personal baseline does, same reasoning as `peak_flow`), and
`resting_heart_rate` bands **50–90** rather than the clinical 60–100 so a trained person isn't
flagged. When you add a promoted name, update BOTH `PROMOTED_CUSTOM_METRICS` twins and the
migration's `PROMOTED` map.

**Readiness score (built — `web/src/lib/readiness.ts`).** The daily "how recovered are you"
number, built to the `holisticSleepQuality` contract: weighted 0-100, **every sub-signal returned
alongside the score** (`contributors[]` with a plain-language `detail`), `null` rather than a guess
when the signal isn't there. Explicitly NOT a black box — the UI can always answer "why 72?".
Two scoring strategies, on purpose: **HRV and resting HR are z-scored against the person's own
trailing baseline** (`BASELINE_WINDOW_DAYS` 30, `BASELINE_MIN_DAYS` 7 — below the minimum the
signal is SKIPPED, not scored against a noisy mean; readings are **collapsed to one value per
day before averaging**, so a day that synced twenty readings can't outvote twenty ordinary
days), while **sleep duration uses an absolute curve** because there IS a valid population
sleep need and a personal baseline would award a chronic five-hour sleeper full marks for
sleeping five hours. `zToScore(0) = 70` — being normal
for you is "ready", not a mediocre 50. The subjective `readiness_checkin` questionnaire is folded
in at low weight but **can never produce a score alone** (that would just be the questionnaire
wearing a readiness badge). All on-device. **Twins: `web/src/lib/readiness.ts` ↔ Android `ui/Readiness.kt` ↔ iOS
`UI/Readiness.swift`** — keep the weights, z→score mapping, sleep curve and band thresholds
byte-identical (the twin tests pin the blended score at **82** for a specific input; if that
number moves on one client only, the twin has drifted).

The same module carries **`computeResilience`** — a 7-night HRV **coefficient of variation**
(SD/mean of nightly RMSSD, ≥5 valid nights else null). CV is the right statistic precisely
because absolute HRV isn't comparable between people: dividing by the person's own mean makes
it self-normalising, so a 20ms-HRV and a 90ms-HRV person with equal relative spread score the
same. The 0-100 mapping (CV 3% → 100, 20% → 0) is **ours and stated as invented** — no
published consumer-HRV CV bands exist, so it is never implied to be clinical.

Surfaced by `components/ReadinessCard.tsx` at the top of the **Me** briefing, above "what
needs you" (that's about everyone; this is about you). The score is a button that expands into
`contributors[]` — **if that expansion is ever dropped, the feature has lost its point**, since
inspectability is the whole differentiator against closed recovery scores.

**Anything that REFERS to a promoted metric by name must use the first-class key.** This is
the sharp edge of the promotion: a stale `other:hrv` reference doesn't error, it silently
matches nothing. Three places were caught this way and all are now guarded —
condition-hub `pinnedMetrics` (test in `tests/test_hub_templates.py`), condition-pack
`Feature.metric` in the trigger engine (test in `tests/test_triggers_engine.py`; the server-side
fold lives in `promoted_metric_for`, `app/models/measurement.py`), and the demo seeder's
`WEARABLES`. Add a new reference → use the promoted spelling, and prefer folding through
`promoted_metric_for` / `promotedMetricFor` over string-matching `other:` yourself.

**Biological age (built — `app/services/phenoage.py`).** Levine 2018 PhenoAge over nine routine
blood markers plus chronological age, computed from the person's own `LabPanel` history through
one boundary open (`lab.phenoage_for_member`) and served by
`GET .../members/{id}/biological-age`. **404 rather than a partial number** when any marker is
missing/stale or the person has no birth date — the model never imputes. "Today" is the reader's
account day (`account_day`), so a lab dated today counts everywhere. The unit trap is CRP:
the catalog stores mg/L, the formula wants mg/dL, and it sits inside a `ln()`. Web
`BiologicalAgeCard` sits beside Labs on the person page and always offers "How?" — the nine
inputs with their individual effects, the Levine citation, and an explicit "not a diagnosis".
This is the most anxiety-inducing number in the product; treat its copy with trigger-finder-grade
care. Android/iOS surfacing is a recorded gap.

**Weekly digest email (built).** `/digest` was in-app only, so it could only be read by
someone who had already opened the app — it could never bring anyone back. `weekly_digest`
(worker cron, Sundays 18:00, no-ops other days like `caregiver_digest`) emails the unit owner
when something is waiting. Opt-in per unit via `Family.digest_email_enabled` (on `UsageOut`, PATCHed via `/units/{id}`, toggled in **Settings → Calendar & care**) — **off by
default**, because unsolicited email is the wrong default here. **The counts are Tier-0 only**
(`app/services/digest.py`: overdue reminders, appointments inside 7 days, unread notifications)
— appointments count only appointment/test/screening/vaccination/treatment/review events,
excluding self-log reminders, medication nudges, fitness classes and unspecified other events.
The rich interpretation in `lib/signals.ts` reads DECRYPTED measurements, so the server can't
run it without opening the crypto boundary for every family every week just to build an email.
**The email carries counts and a link, never a title/reading/diagnosis** — same rule as the
caregiver digest and support-reply pointers, regression-tested in `tests/test_digest.py`. A
family with nothing waiting gets no email at all.

**High-contrast accessibility mode (built).** A Settings → Appearance toggle (web `ThemeProvider`
`highContrast` → `.high-contrast` class + index.css overrides, no-flash script in index.html; Android
`DossierMDTheme(highContrast=)` colorScheme override + `TokenStore`/`MainViewModel` pref) boosts text,
border and focus contrast for low vision / colour-blindness. The Settings → Profile timezone field
auto-fills from the device (`Intl.resolvedOptions().timeZone` / `TimeZone.getDefault()`) when unset.

**Ad-hoc dose log + chart annotations (built).** Two Tier-1 models, endpoints
inlined in `app/api/measurement.py`, all crypto via `open_family_cipher`:
- **`DoseLog`** (`app/models/dose.py`) — a one-off dose taken at a time (insulin units, a
  painkiller, a rescue inhaler), distinct from the supplement regimen. Tier-0: `taken_at`, `kind`
  (insulin/medication/other), `source`. Tier-1 payload `{name, amount, unit, notes}`. `GET/POST/DELETE
  .../doses` (realtime `doses`, audited). `amount` is above zero, or absent: blank means the
  usual dose and is never stored as zero (the form, the voice card and both endpoints agree). The person page **`DosesCard`** (web) / Doses section
  (Android `DosesBody`+`LogDoseDialog`) logs + lists doses and **charts insulin** (kind=insulin,
  amount over time) by mapping into the shared chart. `source` is the seam for a future connected
  insulin-pen / CGM import (insulin pens report to CGM apps) — the insulin chart aggregates *all*
  insulin doses regardless of source; only the manual-entry path is built today.
- **`MeasurementAnnotation`** (`app/models/annotation.py`) — a dated note marker on a metric's chart
  (e.g. "started insulin"). Tier-0: `metric_type`+`custom_metric`+`at`; Tier-1: `note`. `GET/POST/DELETE
  .../measurement-annotations` (realtime `measurement-annotations`, audited). `MeasurementChart` draws
  vertical dashed markers (web `annotations` prop / Android `annotationsAt`); add/remove from the
  Measurements page (web `ChartNotes`) / screen (Android "Chart notes" card).
Both round-trip through the **portable archive** (`app/export/portable.py`, re-encrypted on import).

Every reading also carries an `ObservationSource` (`manual`/`home_test`/`device`/
`lab_import`/`health_app`, Tier-0, `native_enum=False`). `POST .../measurements/
batch` is the **integration seam** for device/wearable/health-platform sync (CGM,
step counters, Apple Health, Google Health / Health Connect): a sync agent
bulk-posts readings stamped with a source. **Inbound health data — file import (built):** a provider-agnostic parser registry
(`app/services/health_import.py`, `IMPORTERS`) ships **seven** parsers — `csv`,
`apple_health`, `google_fit`, `libreview`, `dexcom`, `fitbit`, `garmin` — each turning
file bytes into `ImportedSample`s. Two helpers live beside them and deliberately have
**no client twin** (the format list has drifted 4-vs-7 twice; a heuristic in three
languages is that same mechanism): `FORMAT_LABELS`, the one server-side display map, and
`detect_format()`, which sniffs an upload and answers `certain` / `ask` / `unknown` — a
bare CSV never reaches `certain`, and a bare-JSON Fitbit export splits between the two
(the unambiguous weight shape is `certain`; the resting-heart-rate/steps shape is
genuinely ambiguous without a zip member name, so it's `ask`).
**Import is two-phase.** `POST .../measurements/import/preview` (multipart `member_id` /
`format` / `file`, **no `source_id`**) parses, dedups, rejects implausible rows,
normalises units, caps, and stages the run — an `ImportRun` row in `pending`
(`app/models/import_run.py`) whose staged samples and parser messages are **Tier-1
encrypted**, because parser errors quote raw cell values — then answers
`ImportPreviewOut`: the five counts (`rows` / `staged` / `duplicates` / `skipped` /
`truncated`), the itemised `rejected`, `normalised_units`, the date span, per-series
value ranges **in canonical units** (so a lb/kg mis-parse is visible *before* commit),
and `limits` (`ImportLimits` — `max_import_rows` / `max_parse_rows` / `max_upload_mb`,
carried in the payload so no client hardcodes a ceiling). `POST
.../measurements/import/{run_id}/commit` takes **no body**, writes the staged samples,
clears `staged_ciphertext`, and flips the run to `completed`; the run's `member_id` is
immutable (every displayed figure was deduped against that person, so re-targeting would
leave them all false — changing person re-runs the preview). `GET .../import-runs` is
the **Tier-0** history list (`created_at DESC`, always excludes `pending`, never opens
the crypto boundary). The **legacy one-shot** `POST .../measurements/import` kept its
request/response **shape**, not its behaviour — this branch gave it a feature-flag 404, an
owned `source_id` 404, a `skipped` fix and a post-dedup row cap. It stays a published
`openapi.json` route for older installed app versions, though no first-party client calls
it any more (describe it by that ROLE, never by naming current callers: that phrasing has
already gone stale twice).
The three write paths are gated on the
`integration_file_import` flag; `GET .../import-runs` is **not** (history of imports that
already happened stays readable when an operator switches new imports off).
**Provenance is fixed at the data layer:** commit get-or-creates a
`HealthDataSource(kind=file_import)` per (member, format)
(`app/services/measurement_import.py get_or_create_file_import_source`) and stamps every
row's `source_id`, so the Tier-0 `HealthDataSource` registry (`SourceKind`; `GET/POST/DELETE .../health-sources`) fills in for web, Android **and** iOS
with zero client change — the mobile clients never send a `source_id`. Surfaces:
**Data → "Import data"** (`ImportDataPage` web / `ImportDataScreen` Android + iOS) is the
single home for file-based ingest — drop surface, in-page preview, run history and the
provenance inventory; `/integrations` keeps only live automated connections. The
**mobile companions are built** (Android + iOS): they read Health Connect/HealthKit
**on-device** and POST `/measurements/batch`, which accepts an optional `source_id` and
bumps its `last_synced_at`/`reading_count` — there's no server-side Google pull (Fit REST
is deprecated; Health Connect is on-device only). No external credentials/egress
server-side. (**On-device LibreView CGM** and **on-device screen-time sync** are
Android-client paths — see `android/CLAUDE.md`.)
**The document a reading came from**: the three document-review saves send `document_id`
with `POST …/measurements`, and the reading keeps it (`Measurement.document_id`, Tier-0,
`ON DELETE SET NULL`). The server refuses another person's document (404) and stores no link
for one that is gone, so a reading queued offline still saves; a batch ignores the field, and
profile mirroring never copies it. Rows show "From {document}" under the source: web `ReadingDocument` (its pure `ReadingDocumentLink`
is also the viewer's), Android and iOS `ReadingDocumentLink`. A link to a **private**
document never leaves through a personal access token (`app/api/v1/measurements.py
_without_private_documents`); hubs and reports carry no document id at all. A linked
reading is never compacted (`_candidate_filter`): a chunk has no room for the link.
**A phone's total for a day** (steps, distance, energy, floors, water, Android screen time) goes up
with every sync, today's included, and names its local day in `total_day` (batch rows only, Tier-0).
`measured_at` moves (the sync's time until noon, then noon), so an `overwrite` matches the same
writer's row on the instant OR the day (`_same_time_or_total`): the day keeps one row. Readers place
the row by `measured_at` as ever. Editing the time clears
the day, and packing after 30 days drops it.
**A cloud connection's figure for a day** (HRV, resting heart rate, oxygen, skin temperature; a
`DayFigure`) belongs at `day_stamp`, 10:00 UTC. The dedup ledger and `_key` always use that instant.
A sync before it stores the figure at the sync's own time with `total_day` set, so today's figure
shows at once, on the right local day, and never later than now. After 10:00 UTC the
hourly worker job `settle_day_figures_job` moves it to the stamp and clears `total_day`. It finds the
rows by their cloud label, so a disconnected wearable's figure, a copy in another family and an
imported archive's figure move too. Until then
charts by UTC day can show a New Zealand morning's figure on the day before. Steps and calories
still wait until the day is over.
**Custom metrics**: with
`metric_type=other`, a Tier-0 `custom_metric` name gives the reading a canonical
identity; reusing the same name groups it into one series (the UI keys series by
`other:<custom_metric>`). The measurement time is optional (date-only allowed;
omitted → now).

**Profile mirroring across co-owned units (built — `app/services/profile_sync.py`).**
A person who belongs to >1 unit has a "self" `FamilyMember` (same `user_id`) in
each. Only the real current actor's actual self (`user_id`, never stored `is_self`)
with readable source access and writable destination access may propagate a reading;
caregiver ingestion does not impersonate the subject. An eligible reading is
**mirrored** into their selves in the others, **re-encrypted under each unit's own
DEK** (no key sharing — the per-family boundary holds; the mirror write is audited
in the target family). A mirror carries `Measurement.origin_id` = its primary's id;
only primaries are mirrored (loop guard) and deleting a primary
cascades its mirrors (FK). Whatever deletes primaries takes `mirror_rollup_keys` BEFORE the delete, locks
those families with its own and calls `refresh_mirror_rollups` after it, or the other unit's rollups keep
counting the reading (`tests/test_mirror_rollups_after_delete.py`). An `overwrite` whose
only match is a mirrored copy already holding the same writer's equal reading keeps that copy and
stores nothing (`find_held_copies`): a second primary here would mirror a duplicate back. The unit's
own packed sample at that instant is replaced only when it differs. An API token without
`measurements:read` always overwrites: keeping the copy would tell it that its value is the stored one.
A changed value replaces this unit's rows and is mirrored out like any new reading. When a row a batch would replace
has a copy in a unit the caller may no longer write to, the batch edits that row in place, as an edit by hand does:
that copy keeps its value, the copies in the other units are made again, and no row stops the rest of a phone's
sync (`unwritable_copies`, `create_measurements_bulk` `in_place`). A single `POST` with `overwrite` does the same.
Deleting a reading (one, or a source's in bulk) leaves its copy in a unit the caller may not edit to that unit
(`undeletable_copies`, `leave_copies`), and what that unit lists does not change. `left_at` keeps the copy
from ever being mirrored out, which would bring the deleted reading back. When its original's unit (`left_from`) sends
the reading again, `listed_once()` lists the new copy instead. The old one stays stored, because an upload without keys
may only add. `Measurement.copied` covers both kinds of copy. The unit that logged
the original keeps its own value and lists only that one: **each unit keeps its own reading**, and no write
deletes another unit's original. The extra copy stays stored but is left out by `listed_once()`, which every
query that lists or counts `Measurement` rows for a person applies (reads, rollups, CSV, archive, hubs, RAG,
MCP): a unit's own phone or device reading hides a copy with the same metric, instant and app, and of copies
from different units one unit's are listed, always the same unit's. A hidden copy is listed again when the reading that
hid it is deleted. An encrypted backup leaves hidden copies out, and erasing a unit deletes those hidden by a unit's own reading, because
both turn copies into the unit's own readings. A packed day is inside ciphertext, so the merged readers compare `writer_key` for a unit's own packed
reading; counts from plain columns (hub catalog, MCP series list, data quality) can include both. Readings typed in, spoken or read from a document are never compared
(`tests/test_one_reading_per_unit.py`). ALL ingest paths mirror via `mirror_measurement*` — the three
manual/companion paths (`log`/`batch`/`import`) AND the server-pull connectors
(`oauth_health.sync_oauth_integration`, mirrored on the
stored `Integration.connected_by_user_id` actor, rechecked before credentials/vendor work
and again before persistence); `POST .../profile-sync` copies the caller's history in the family it
names to their other families (idempotent; a request carries the keys of one family, so a client
calls it once per family). **One `measurements` event per family per write:** the mirror
fan-out `publish_member_families(..., skip=family_id)` skips the writing unit, which already got
its own publish (single create, batch, one-shot import, import commit, profile-sync). The web client's own-write echo
coalescing (`web/CLAUDE.md` → `lib/realtime.ts` `ownWrite`) relies on exactly one echo. Pinned by
`tests/test_measurements.py::test_mirrored_create_publishes_once_per_family`. **Scope today: measurements only** — records/
documents/labs/events follow the same shape (tracked as an issue); managed
duplicates (a non-login person tracked in two units) aren't `user_id`-linked so
aren't mirrored. Unknown and restored connector actors require authenticated reconnect;
workers never infer an actor.
