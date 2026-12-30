import Foundation

// Twin of `web/src/lib/rollup.ts` ↔ android `ui/Rollup.kt` — the ONE definition of how a call
// site picks its data resolution, and of the vocabulary a bucketed surface must use. Keep the
// thresholds, the coverage gate and the bucket→point mapping byte-identical across the three
// clients: they decide what the user is TOLD, not merely what is fetched.
//
// Routing is a property of the CALL SITE, not of the window:
//
//   RAW   — computations that cannot be derived from ANY aggregate always read raw readings,
//           at any window: time-in-range (it integrates BETWEEN consecutive readings),
//           distribution histograms, median/IQR/percentiles, time-of-day pattern bars, sleep
//           overnight HR/SpO₂, HR zones, per-reading identity (edit/delete by id), per-reading
//           provenance/notes/unit, and pairing a systolic with ITS OWN diastolic.
//   DAY   — computations that already fold to one value per day before doing anything
//           (readiness/resilience, episode day-correlations, calorie day totals) always ask for
//           grain="day": the rollup mean IS their input, exactly.
//   CHART — the plain metric line chart picks its grain from the visible span (below) so it gets
//           roughly one point per pixel and never more work than it needs.
//
// The honesty rule that goes with it: a chart drawn from buckets shows the bucket's EXACT
// min–max band (never a bare mean line, which hides every excursion) and says so via
// `grainLabel`; any statistic that cannot be computed from buckets is hidden rather than
// computed over bucket means and presented as reading-level.

/// The resolution a measurement series is fetched/rendered at. `rawValue` is the query-param
/// spelling the backend accepts (the Kotlin `Grain.param`).
enum Grain: String {
    case raw
    case day
    case hour
}

/// Up to this many days the chart plots RAW readings (a fortnight is still ~1 point/pixel).
let rawMaxDays = 14

/// Bounded Show anyway window. TWIN: web rollup.ts ↔ Android Rollup.kt.
let rawEscapeDays = 366

/// Up to this many days the chart plots HOUR buckets (a 90-day view = ~2160 exact buckets).
let hourMaxDays = 90

/// Server bound on GET /measurements/daily (`Settings.rollup_max_days`) — a wider span 422s, so
/// an "All" window must be clamped to it before fetching buckets.
let bucketMaxDays = 3660

/// Below this many readings in the visible window a series is SPARSE: the chart spans the
/// caller's whole window instead of shrinking to the data (one reading used to render as a dot in
/// a ±12-hour void), the moving-average toggle hides, and the analytics panel shows key figures
/// only — a median, spread or distribution of three readings is noise presented as a finding.
/// A series whose known all-time total is below it also gets the "N readings so far" nudge.
/// Twin: web `SPARSE_READINGS` / android `SPARSE_READINGS`.
let sparseReadings = 5

/// A bucketed window holding at most this many readings is fetched RAW instead.
///
/// Buckets exist to make a DENSE window cheap. A sparse one gains nothing from them and loses a
/// lot: one mood reading at 90D rendered as "hourly mean, shaded hourly range" and the analytics
/// panel called the window "summarised". The figure equals the raw fetch's `maxPoints` cap, so a
/// promoted payload is never decimated and reading-level statistics over it stay exact.
/// Twin: web `RAW_PROMOTE_MAX_READINGS` / android `RAW_PROMOTE_MAX_READINGS`.
let rawPromoteMaxReadings = 1000

/// The chart grain for a visible span in days (≤14 → raw, 15…90 → hour, >90 → day).
func grainForSpan(_ spanDays: Int) -> Grain {
    if spanDays <= rawMaxDays { return .raw }
    if spanDays <= hourMaxDays { return .hour }
    return .day
}

/// The chart grain for a time-range selection ("All" has no start → widest = daily buckets; an
/// unparseable custom range reads the same way, never as raw).
func grainForRange(_ sel: TimeRangeSel, today: String = today()) -> Grain {
    let bounds = rangeBounds(sel, today: today)
    guard let start = bounds.start,
          let s = LocalDate.parse(start),
          let e = LocalDate.parse(bounds.end)
    else { return .day }
    return grainForSpan(e.toEpochDay - s.toEpochDay)
}

/// How a bucketed chart must describe itself (empty for raw readings).
func grainLabel(_ grain: Grain) -> String {
    switch grain {
    case .day: return "daily mean, shaded daily range"
    case .hour: return "hourly mean, shaded hourly range"
    case .raw: return ""
    }
}

/// The bucket's unit noun, for honest counts ("12 days" instead of "12 readings"). The call site
/// pluralises it, exactly as web/Android do.
func grainNoun(_ grain: Grain) -> String { grain == .hour ? "hour" : "day" }

/// The bucket adjective, for relabelled figures ("daily range", "hourly mean"); "" for raw.
func grainAdjective(_ grain: Grain) -> String {
    switch grain {
    case .day: return "daily"
    case .hour: return "hourly"
    case .raw: return ""
    }
}

/// May an aggregate chart be rendered from this coverage? `complete == false` means the rollup
/// cache is missing or being rebuilt (a restored, imported or newly-upgraded family), so the
/// buckets would be wrong or absent — the caller falls back to raw within a bounded window and
/// says "rebuilding history" rather than drawing a hole.
func canRenderBuckets(_ coverage: RollupCoverage?) -> Bool {
    guard let coverage else { return false }
    return coverage.complete && !coverage.rebuilding
}

// GET /measurements refuses a raw window holding more than 100,000 candidate readings with
// 422 `raw_window_too_large` (a fortnight of 5-second heart rate is ~240k). Such a window is charted
// from buckets instead — hour within `hourMaxDays`, else day — under `rawRefusedNote`, and never
// re-asked raw (no "Show anyway": raw is exactly what was refused). Reading-level statistics stay
// hidden over those buckets, as for any bucketed chart.
// TWIN: web rollup.ts `isRawWindowRefusal`/`grainAfterRawRefusal`/`rawRefusedNote` (reason
// "raw-too-large") ↔ Android ui/Rollup.kt ↔ Python app/services/hubs/grain.py.
let rawRefusedReason = "raw-too-large"

/// Is `error` DossierMD's own 422 `raw_window_too_large`?
func isRawWindowRefusal(_ error: Error?) -> Bool {
    guard let api = error as? ApiError, api.status == 422 else { return false }
    return api.structuredDetail?["code"] as? String == "raw_window_too_large"
}

/// The bucket grain a refused raw window is charted at.
func grainAfterRawRefusal(_ spanDays: Int) -> Grain { spanDays <= hourMaxDays ? .hour : .day }

/// Must the ACTIVE series' raw window be read on its own? Only the series' own raw read can be
/// "too many readings" — the all-metric index can be refused because ANOTHER metric is dense (a
/// 5-second heart-rate logger viewing three weights). So a refused index never marks the series
/// refused: where a raw chart is needed (a raw-grain window, or buckets that cannot stand in) the
/// series is read alone, and only THAT refusal routes to `grainAfterRawRefusal`.
/// TWIN: Android ui/Rollup.kt `needsSeriesRawRead` (web reads the series alone already —
/// `rawSeriesQuery` in useMeasurementSeries.ts).
func needsSeriesRawRead(_ indexRefused: Bool, _ grain: Grain, bucketsUsable: Bool) -> Bool {
    indexRefused && (grain == .raw || !bucketsUsable)
}

/// The one line under a chart that fell back from a refused raw window.
func rawRefusedNote(_ grain: Grain) -> String {
    "Too many readings to chart individually — showing \(grainAdjective(grain)) summaries."
}

/// The line under a chart whose buckets can't stand in, so it is drawn from raw readings — or nil when
/// those are every reading of the window: then nothing is missing and there is nothing to say.
/// `clamped`: cut to the last year. `sampled`: thinned. `rebuilding`: the server gets further with each
/// read, so the screen asks again and the line goes by itself. Twin: Android `coverageFallbackNote`;
/// web `fallbackNote` (its fallback is 30 days, with a "Show anyway").
func coverageFallbackNote(rebuilding: Bool, clamped: Bool, sampled: Bool) -> String? {
    guard clamped || sampled else { return nil }
    let shows = clamped ? "the last year" : "a sample of your readings"
    return rebuilding ? "Preparing your full history. Until it's ready, this chart shows \(shows)."
        : "Your full history can't be shown right now. This chart shows \(shows)."
}

/// How long between two reads while the server prepares a history (`RollupCoverage.rebuilding`), and
/// how many before the screen stops asking. Twin: Android `HISTORY_RETRY_MS`/`HISTORY_RETRIES`; web
/// polls while open.
let historyRetrySeconds = 3
let historyRetries = 60

/// Clamp a fetch window to at most `maxDays`, keeping its END. Used for the server-bounded
/// bucket fetch. Twin: Android `clampWindowStart` / web `clampWindow` (which returns the whole
/// window; only the start can move). Civil dates ride as ISO "YYYY-MM-DD" strings here (the LocalDate
/// substitution — see UI/TimeRange.swift), where lexicographic comparison IS chronological.
func clampWindowStart(_ start: String?, _ end: String, _ maxDays: Int) -> String {
    guard let endDate = LocalDate.parse(end) else { return start ?? end }
    let floor = endDate.minusDays(maxDays).description
    if let start, start >= floor { return start }
    return floor
}

/// Map one bucket to a chart point. CHART ONLY — never feed these to reading-level analytics (a
/// bucket is not a reading; see `MetricAnalyticsPanel`'s gating). An hour bucket is stamped at
/// its own UTC hour, a day bucket at midday so it can't slide onto the neighbouring calendar
/// day; the bucket's unit rides along, and a cumulative metric (steps/distance/calories) plots
/// the bucket's exact SUM instead of its mean, with no range band (a total has no spread).
/// Twin: web `bucketToPoint` / android `bucketToPoint`.
/// `within` (the window the buckets were planned over) clamps the stamp into it: an edge
/// bucket's midday can fall outside the slice it summarises. Whole buckets never move.
func bucketToPoint(_ d: MeasurementDailyOut, cumulative: Bool = false, within: MeasurementWindow? = nil) -> MeasurementOut? {
    guard d.count > 0, d.unavailable_reason == nil, !d.mixed_units,
          let total = d.total, total.isFinite else { return nil }
    if !cumulative {
        guard let mean = d.mean, mean.isFinite, let lo = d.min, lo.isFinite,
              let hi = d.max, hi.isFinite else { return nil }
    }
    guard let value = cumulative ? total : d.mean else { return nil }
    return MeasurementOut(
        id: "rollup:\(d.member_id):\(d.metric_type):\(d.custom_metric ?? ""):\(d.day):\(d.hour ?? -1)",
        member_id: d.member_id,
        metric_type: d.metric_type,
        unit: d.unit,
        measured_at: bucketInstant(d, within: within, cumulative: cumulative),
        value: value,
        value2: cumulative ? nil : d.value2_mean,
        source: "device",
        custom_metric: d.custom_metric
    )
}

/// The same bucket's exact extremes, for the chart's shaded range. Nil for a cumulative metric —
/// a day total has no spread. Twin: web `bucketToPoint`'s `bucketMin`/`bucketMax` / android
/// `bucketToBand`.
func bucketToBand(_ d: MeasurementDailyOut, cumulative: Bool = false, within: MeasurementWindow? = nil) -> ChartBand? {
    guard !cumulative, bucketToPoint(d) != nil, let lo = d.min, let hi = d.max else { return nil }
    return ChartBand(t: measuredMillis(bucketInstant(d, within: within)), min: lo, max: hi)
}

/// A first or last UTC bucket that an account window covers only in part: the bucket's own UTC
/// `day`/`hour` (-1 for a day bucket) and the exact half-open slice of the window inside it.
/// Twin: web `BucketEdge`, android `BucketEdge`.
struct BucketEdge: Hashable {
    let day: String
    let hour: Int
    let startMs: Int64
    let endMs: Int64
}

/// How a bucketed chart reads an exact account window from UTC-keyed buckets: the inclusive UTC
/// dates to ask `/measurements/daily` for, and the 0–2 partial edge buckets to read exactly.
struct BucketPlan: Hashable {
    let start: String
    let end: String
    let edges: [BucketEdge]
}

private let rollupHourMs: Int64 = 3_600_000
private let rollupDayMs: Int64 = 86_400_000

private func rollupUtcDay(_ ms: Int64) -> String {
    String(ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double(ms) / 1000)).prefix(10))
}

private func rollupMs(_ date: Date) -> Int64 { Int64((date.timeIntervalSince1970 * 1000).rounded()) }

/// Floor division: `/` truncates toward zero, which would move a pre-1970 bucket the wrong way.
private func floorDiv(_ a: Int64, _ b: Int64) -> Int64 {
    let q = a / b
    return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q
}

/// Interior UTC buckets plus exact edge slices — the rule `app/services/hubs/series.py`
/// `window_buckets` already uses, so every zone gets the whole window at bucket resolution with
/// exact membership at both edges. A bucket the
/// window holds whole comes from the cache; the partial first and last ones are read from the
/// window's own readings only. A whole-hour zone needs no edge at hour grain; UTC needs none.
/// Twin: web `bucketPlan` (lib/rollup.ts), android `bucketPlan`; vectors
/// tests/fixtures/measurement_bucket_plans_v1.json.
func bucketPlan(_ win: MeasurementWindow, grain: Grain) -> BucketPlan {
    let step = grain == .hour ? rollupHourMs : rollupDayMs
    let startMs = rollupMs(win.startInstant)
    let endMs = rollupMs(win.endExclusiveInstant)
    let first = floorDiv(startMs, step) * step
    let last = floorDiv(endMs - 1, step) * step
    let edges = (first == last ? [first] : [first, last])
        .filter { $0 < startMs || $0 + step > endMs }
        .map { b in
            BucketEdge(
                day: rollupUtcDay(b),
                hour: grain == .hour ? Int(floorDiv(b, rollupHourMs) - floorDiv(b, rollupDayMs) * 24) : -1,
                startMs: max(b, startMs),
                endMs: min(b + step, endMs)
            )
        }
    return BucketPlan(start: rollupUtcDay(first), end: rollupUtcDay(last), edges: edges)
}

private func bucketSpan(_ d: MeasurementDailyOut) -> (start: Int64, end: Int64) {
    let start = rollupMs(measurementInstant("\(d.day)T00:00:00Z") ?? Date(timeIntervalSince1970: 0))
    guard d.grain == "hour", let hour = d.hour, hour >= 0 else { return (start, start + rollupDayMs) }
    return (start + Int64(hour) * rollupHourMs, start + Int64(hour + 1) * rollupHourMs)
}

/// Does the window hold this bucket WHOLE? Only those may contribute their cached aggregate.
/// Twin: web/android `bucketWithin`.
func bucketWithin(_ d: MeasurementDailyOut, _ win: MeasurementWindow) -> Bool {
    let span = bucketSpan(d)
    return span.start >= rollupMs(win.startInstant) && span.end <= rollupMs(win.endExclusiveInstant)
}

/// One edge slice's bucket, from `/measurements/summary` over exactly that slice — exact at any
/// density, where a `max_points` read would decimate a dense day. Twin: web/android `edgeBucket`.
func edgeBucket(_ s: SeriesSummaryOut, _ edge: BucketEdge, grain: Grain) -> MeasurementDailyOut {
    MeasurementDailyOut(
        member_id: s.member_id ?? "", metric_type: s.metric_type, custom_metric: s.custom_metric,
        day: edge.day, grain: grain == .hour ? "hour" : "day", hour: edge.hour,
        count: s.n, n_total: s.n_total, excluded_unconvertible: s.excluded_unconvertible,
        unavailable_reason: s.unavailable_reason,
        mean: s.mean, min: s.min, max: s.max, first: s.first, last: s.last,
        total: s.daily_totals?.total ?? s.mean.map { $0 * Double(s.n) },
        unit: s.unit, mixed_units: s.mixed_units,
        value2_mean: s.value2?.mean, value2_min: s.value2?.min, value2_max: s.value2?.max
    )
}

/// The window's buckets: every cached bucket it holds whole, plus its edge buckets, in order.
/// Twin: web/android `windowBuckets`.
func windowBuckets(_ days: [MeasurementDailyOut], _ win: MeasurementWindow, _ edges: [MeasurementDailyOut]) -> [MeasurementDailyOut] {
    (days.filter { bucketWithin($0, win) } + edges)
        .enumerated()
        .sorted { ($0.element.dayStartKey, $0.offset) < ($1.element.dayStartKey, $1.offset) }
        .map { $0.element }
}

private extension MeasurementDailyOut {
    /// Sort key: the bucket's own start instant.
    var dayStartKey: Int64 { bucketSpan(self).start }
}

/// How many readings a bucketed window holds (Σ each bucket's own `count`).
/// Twin: web `bucketReadingCount` / android `bucketReadingCount`.
func bucketReadingCount(_ days: [MeasurementDailyOut]) -> Int {
    days.reduce(0) { $0 + $1.count }
}

/// Should this bucketed window be re-fetched as raw readings? Only when it holds any readings at
/// all (an empty window is empty either way — no second request) and no more than
/// `rawPromoteMaxReadings`. The caller still applies the coverage gate first: counts from an
/// incomplete cache aren't trustworthy, and that case already falls back to raw.
/// Twin: web `shouldPromoteToRaw` / android `shouldPromoteToRaw`.
func shouldPromoteToRaw(_ days: [MeasurementDailyOut]) -> Bool {
    let n = bucketReadingCount(days)
    return n > 0 && n <= rawPromoteMaxReadings
}

/// The line under a sparse series' chart, or nil when there is nothing to say. `total` is the
/// series' ALL-TIME reading count, and only when it is known exactly — a caller that can only
/// say "at least N" passes nil, because "3 readings so far" over a 400-reading history is a lie.
/// Twin: web `sparseNudge` / android `sparseNudge`.
func sparseNudge(_ total: Int?) -> String? {
    guard let total, total >= 1, total < sparseReadings else { return nil }
    if total == 1 { return "1 reading so far · log another to start a trend" }
    return "\(total) readings so far · statistics and patterns appear at \(sparseReadings)"
}

/// How many newest rows the all-time series probe asks for: the Measurements screen's
/// one window-INDEPENDENT read, which supplies the newest reading (auto-fit, the empty-window
/// line) and — when it comes back short — the series' exact all-time total (the nudge).
/// Twin: android `SERIES_PROBE_LIMIT`.
let seriesProbeLimit = 50

/// The series' exact all-time reading count from the probe, or nil when it can't be known. Exact
/// only when the probe came back SHORT of its limit (every reading was returned) and LIVE: an
/// offline read is served from the vault snapshot, which ignores `limit` and holds only its 90-day
/// window, so "1 reading so far" computed from it could be false. Twin: android `seriesProbeTotal`.
func seriesProbeTotal(returned: Int, seriesCount: Int, live: Bool) -> Int? {
    live && returned < seriesProbeLimit ? seriesCount : nil
}

/// A bucket's OWN timestamp: `hour` is 0-23 (UTC) for an hour bucket, -1 (or absent) for a
/// whole day, which stands at noon in the display zone so every label names the bucket's own day.
/// A day's total stands on its own date, or two UTC days would be added into one account day; only what
/// the window's last day already holds of the next UTC day joins it.
private func bucketInstant(_ d: MeasurementDailyOut, within: MeasurementWindow? = nil, cumulative: Bool = false) -> String {
    let nominal: String
    if d.grain == "hour", let hour = d.hour, hour >= 0 {
        nominal = "\(d.day)T\(String(format: "%02d", hour)):00:00Z"
    } else if cumulative {
        let last = within.map { isoDate($0.endExclusiveInstant.addingTimeInterval(-0.001), in: displayZone()) }
        return civilNoonIso(last.map { Swift.min($0, d.day) } ?? d.day)
    } else {
        nominal = civilNoonIso(d.day)
    }
    guard let within, let at = measurementInstant(nominal) else { return nominal }
    let ms = rollupMs(at)
    let clamped = Swift.min(Swift.max(ms, rollupMs(within.startInstant)), rollupMs(within.endExclusiveInstant) - 1)
    guard clamped != ms else { return nominal }
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.string(from: Date(timeIntervalSince1970: Double(clamped) / 1000))
}
