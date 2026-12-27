import SwiftUI

// Port of android ui/Analytics.kt — keep in lockstep (see ios/PORTING.md).

/// Per-metric analytics shown below the chart. Generic statistics for any series (custom
/// metrics included), plus a bespoke insight block for preset metrics. Twin of web
/// lib/analytics.ts + components/MetricAnalyticsPanel.tsx — keep the definitions in sync.
/// (Glucose has its own richer GlucoseAnalyticsCard, rendered separately.)
struct SeriesStats {
    let count: Int
    let latest: Double?
    let min: Double
    let max: Double
    let mean: Double
    let median: Double
    let stdDev: Double
    let cv: Double?
    let p25: Double
    let p75: Double
    let trend: Double?
    let cumulative: Bool
    var total: Double = 0.0
    var dailyMean: Double = 0.0
    var bestDay: (String, Double)? = nil
    var daysLogged: Int = 0
}

private func dailyTotals(_ series: [MeasurementOut]) -> [(String, Double)] {
    var byDay: [String: Double] = [:]
    let dayOf = { (m: MeasurementOut) in localDayString(measuredMillis(m.measured_at)) }
    for m in countedInDayTotal(series, dayOf) {
        let d = dayOf(m)
        byDay[d] = (byDay[d] ?? 0.0) + m.value
    }
    return byDay.map { ($0.key, $0.value) }.sorted { $0.0 < $1.0 }
}

private func median(_ sortedAsc: [Double]) -> Double { quantile(sortedAsc, 0.5) }

private func quantile(_ sortedAsc: [Double], _ q: Double) -> Double {
    if sortedAsc.isEmpty { return 0.0 }
    let pos = Double(sortedAsc.count - 1) * q
    let base = Int(pos)
    let rest = pos - Double(base)
    if base + 1 < sortedAsc.count {
        return sortedAsc[base] + rest * (sortedAsc[base + 1] - sortedAsc[base])
    }
    return sortedAsc[base]
}

private func stdev(_ values: [Double], _ mean: Double) -> Double {
    if values.count < 2 { return 0.0 }
    return (values.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(values.count - 1)).squareRoot()
}

private func trendOf(_ values: [Double]) -> Double? {
    if values.count < 4 { return nil }
    let mid = values.count / 2
    let older = Array(values[0..<mid])
    let newer = Array(values[mid...])
    return average(newer) - average(older)
}

func analyzeSeries(_ series: [MeasurementOut], _ cumulative: Bool) -> SeriesStats? {
    if series.isEmpty { return nil }
    let sorted = stableSortedBy(series) { measuredMillis($0.measured_at) }
    if cumulative {
        let days = dailyTotals(sorted)
        let totals = days.map { $0.1 }
        let asc = totals.sorted()
        let mean = average(totals)
        return SeriesStats(
            count: days.count, latest: days.last!.1, min: asc.first!, max: asc.last!,
            mean: mean, median: median(asc), stdDev: stdev(totals, mean),
            cv: mean != 0.0 ? stdev(totals, mean) / mean * 100 : nil,
            p25: quantile(asc, 0.25), p75: quantile(asc, 0.75), trend: trendOf(totals),
            cumulative: true, total: totals.reduce(0, +), dailyMean: mean,
            bestDay: maxBySecond(days), daysLogged: days.count
        )
    }
    let values = sorted.map { $0.value }
    let asc = values.sorted()
    let mean = average(values)
    return SeriesStats(
        count: values.count, latest: sorted.last!.value, min: asc.first!, max: asc.last!,
        mean: mean, median: median(asc), stdDev: stdev(values, mean),
        cv: mean != 0.0 ? stdev(values, mean) / mean * 100 : nil,
        p25: quantile(asc, 0.25), p75: quantile(asc, 0.75), trend: trendOf(values),
        cumulative: false
    )
}

/// How much of the analytics panel a window can honestly support.
///
///  - `hidden` (n < 2): nothing — "Range 4–4 · spread ±0 · consistency 0%" is arithmetic on one
///    reading presented as a finding; the chart already says everything true.
///  - `sparse` (n < `sparseReadings`): key figures + the plain-language insight only. A median,
///    IQR, spread, time-in-range share or distribution of 2–4 readings is noise.
///  - `full`: everything.
///
/// Twin: web `analyticsTier` (lib/analytics.ts) / android `analyticsTier`.
enum AnalyticsTier {
    case hidden
    case sparse
    case full
}

func analyticsTier(_ n: Int) -> AnalyticsTier {
    if n < 2 { return .hidden }
    if n < sparseReadings { return .sparse }
    return .full
}

/// The count a tier is decided on: READINGS — or DAYS for a cumulative metric, whose figures are
/// per-day totals (five water readings on one day are one day of data). Prefers the server's
/// summary count (every reading in the window) over a payload that may be decimated.
/// Twin: web / android `analyticsTierCount`.
func analyticsTierCount(_ stats: SeriesStats?, _ summaryN: Int? = nil) -> Int {
    guard let stats else { return 0 }
    if !stats.cumulative, let summaryN { return summaryN }
    return stats.count
}

/// The panel's count line — it says what it counts. A bucketed series has N days/hours, not N
/// readings, and a cumulative one N days. A raw one states `readingCount` — the screen's TRUE count
/// of the window (the server summary's n) — when it has one: under a chart reading "n = 4032
/// (showing 1000)" the panel said "1000 readings", the size of the decimated payload.
/// Twin: android `analyticsCountLine`, web MetricAnalyticsPanel (`agg.count`).
func analyticsCountLine(_ stats: SeriesStats, _ grain: Grain, _ cumulative: Bool, _ readingCount: Int?) -> String {
    if grain != .raw { return "\(stats.count) \(grainNoun(grain))\(stats.count == 1 ? "" : "s")" }
    if cumulative { return "\(stats.daysLogged) days" }
    return "\(readingCount ?? stats.count) readings"
}

/// The one line a `sparse` panel shows where the statistics would be.
/// Twin: web / android `sparseStatsHint`.
func sparseStatsHint(_ cumulative: Bool) -> String {
    cumulative
        ? "Spread and patterns appear once there are \(sparseReadings) days in this window."
        : "Median, spread and patterns appear once there are \(sparseReadings) readings in this window."
}

/// Outlier-robust display: one typo (260 kg among 82s) must not dominate the
/// plain-language average. A reading is EXTREME when it lies beyond Tukey's "far out" fences —
/// more than `extremeIqrK` spreads outside the box — where the spread is the IQR floored at
/// `extremeSpreadFloor` of |median|, so a series that barely moves (82, 82, 82, …) doesn't flag
/// 82.1. Strict inequalities: a reading ON a fence is ordinary.
///
/// Twin: web `lib/analytics.ts` (`EXTREME_IQR_K`/`EXTREME_SPREAD_FLOOR`, …) ↔ android
/// `ui/Analytics.kt` — keep the constants, the inclusion rule, the n ≥ `sparseReadings` gate and
/// the copy identical.
let extremeIqrK = 3.0
let extremeSpreadFloor = 0.05

/// The (low, high) fences for a box, or nil when it has no spread at all.
func fencesFromQuartiles(_ p25: Double, _ p75: Double, _ median: Double) -> (low: Double, high: Double)? {
    let iqr = p75 - p25
    let minSpread = extremeSpreadFloor * abs(median)
    // NaN-propagating max (Kotlin `maxOf` / JS `Math.max`) — `Swift.max` would drop a NaN side.
    let s = (iqr.isNaN || minSpread.isNaN) ? Double.nan : Swift.max(iqr, minSpread)
    if !s.isFinite || !(s > 0) { return nil }
    return (low: p25 - extremeIqrK * s, high: p75 + extremeIqrK * s)
}

struct ExtremeReadings: Equatable {
    let low: Double
    let high: Double
    let below: Int
    let above: Int
    /// The mean of the readings inside the fences — "the average without them".
    let fencedMean: Double
    /// The extent of the readings inside the fences — what a focused axis is fitted to.
    let typicalMin: Double
    let typicalMax: Double
}

/// The readings outside the fences of `values`, or nil when there are none — or fewer than
/// `sparseReadings` values, whose quartiles are noise. Order-independent.
func extremeReadings(_ values: [Double]) -> ExtremeReadings? {
    if values.count < sparseReadings { return nil }
    let sorted = values.sorted()
    guard let fences = fencesFromQuartiles(
        quantile(sorted, 0.25),
        quantile(sorted, 0.75),
        quantile(sorted, 0.5)
    ) else { return nil }
    let inliers = sorted.filter { $0 >= fences.low && $0 <= fences.high }
    let below = sorted.filter { $0 < fences.low }.count
    let above = sorted.filter { $0 > fences.high }.count
    if below + above == 0 { return nil }
    return ExtremeReadings(
        low: fences.low, high: fences.high, below: below, above: above,
        fencedMean: average(inliers), typicalMin: inliers.first!, typicalMax: inliers.last!
    )
}

/// "1 extreme reading pulls this average up. Without it: 82.5 kg." — `without` arrives formatted
/// with its unit.
func extremeAverageNote(_ below: Int, _ above: Int, _ pullsUp: Bool, _ without: String) -> String {
    let k = below + above
    let one = k == 1
    return "\(k) extreme reading\(one ? "" : "s") \(one ? "pulls" : "pull") this average " +
        "\(pullsUp ? "up" : "down"). Without \(one ? "it" : "them"): \(without)."
}

/// What a chart focused on the usual readings leaves off its axis. `noun` is "point" when the
/// plotted series is a decimated sample, so the count never claims to be of readings.
func offAxisCaption(_ above: Int, _ below: Int, _ noun: String = "reading") -> String {
    func counted(_ n: Int) -> String { "\(n) \(noun)\(n == 1 ? "" : "s")" }
    let parts: String
    if above > 0 && below > 0 {
        parts = "\(counted(above)) above and \(below) below"
    } else if above > 0 {
        parts = "\(counted(above)) above"
    } else {
        parts = "\(counted(below)) below"
    }
    return "Focused on usual readings: \(parts) the axis"
}

/// Daily totals for cumulative metrics, else raw values — the set the viz analyses.
func seriesValues(_ series: [MeasurementOut], _ cumulative: Bool) -> [Double] {
    !cumulative ? series.map { $0.value } : dailyTotals(series).map { $0.1 }
}

// MARK: - Blood pressure is a PAIRED series
// Twin: web `lib/analytics.ts` ↔ android `ui/Analytics.kt` (`diastolicSeries`, `bpFigures`,
// `bpBelowStage1Pct`, `bpRangeDistribution`, `bpRangeCaption`; `rangeDistribution` is web's
// existing helper) — keep the rounding (half-up) and the copy identical.

/// A share of `n` as a whole percentage, half-up — web's `Math.round((count / n) * 100)`.
private func pctOf(_ count: Int, _ n: Int) -> Int {
    Int(mathRound(Double(count) / Double(n) * 100))
}

/// The diastolic half as its own single-value series (value = value2), so the existing histogram,
/// pattern and value helpers run on it unchanged. Readings without a diastolic are dropped.
func diastolicSeries(_ series: [MeasurementOut]) -> [MeasurementOut] {
    series.compactMap { m in
        guard let d = m.value2 else { return nil }
        var c = m
        c.value = d
        c.value2 = nil
        return c
    }
}

struct BpFigures: Equatable {
    let latestSys: Double
    /// The NEWEST reading's diastolic — nil when it has none; never another reading's.
    let latestDia: Double?
    let meanSys: Int
    let meanDia: Int
    let minSys: Double
    let maxSys: Double
    let minDia: Double
    let maxDia: Double
}

/// Paired key figures, or nil when no reading carries a diastolic (the caller falls back to the
/// single-value tiles). Latest pairs BOTH values of the newest reading; means are whole mmHg;
/// min/max are per-component extremes.
func bpFigures(_ series: [MeasurementOut]) -> BpFigures? {
    let dia = series.compactMap { $0.value2 }
    guard !dia.isEmpty, let newest = stableSortedBy(series, { measuredMillis($0.measured_at) }).last else {
        return nil
    }
    let sys = series.map { $0.value }
    return BpFigures(
        latestSys: newest.value,
        latestDia: newest.value2,
        meanSys: Int(mathRound(average(sys))),
        meanDia: Int(mathRound(average(dia))),
        minSys: sys.min()!,
        maxSys: sys.max()!,
        minDia: dia.min()!,
        maxDia: dia.max()!
    )
}

/// The paired Latest / Average / Range tiles ("120/80 mmHg", "124/81 mmHg", "118/72–132/88 mmHg");
/// empty when `bpFigures` is nil. Web formats the same strings inline.
func bpKeyFigureTiles(_ series: [MeasurementOut], _ unit: String?) -> [(String, String)] {
    guard let f = bpFigures(series) else { return [] }
    let u = unit.map { " \($0)" } ?? ""
    return [
        ("Latest", "\(n(f.latestSys))/\(f.latestDia.map { n($0) } ?? "—")\(u)"),
        ("Average", "\(f.meanSys)/\(f.meanDia)\(u)"),
        ("Range", "\(n(f.minSys))/\(n(f.minDia))–\(n(f.maxSys))/\(n(f.maxDia))\(u)"),
    ]
}

/// % of readings below the stage-1 threshold (systolic < 130 AND diastolic < 80) — exactly the
/// "Normal" and "Elevated" categories. Only readings carrying BOTH values count, in the numerator
/// and the denominator; nil when there are none.
func bpBelowStage1Pct(_ series: [MeasurementOut]) -> Int? {
    let both = series.filter { $0.value2 != nil }
    if both.isEmpty { return nil }
    let below = both.filter { $0.value < 130 && $0.value2! < 80 }.count
    return pctOf(below, both.count)
}

struct RangeDist: Equatable {
    let below: Int
    let within: Int
    let above: Int
}

/// % of values below / within / above the reference band (nil when no band or no values). B3 (user-owned
/// ranges): a share "within" needs BOTH of the person's own edges — a one-sided band gives no share
/// (the server's `range_shares` suppression, `component_band_complete`).
/// Half-up shares — the mobile floor division read 2 of 3 as 66% where web said 67%.
func rangeDistribution(_ values: [Double], _ low: Double?, _ high: Double?) -> RangeDist? {
    if low == nil || high == nil || values.isEmpty { return nil }
    var below = 0
    var above = 0
    var within = 0
    for v in values {
        if let low, v < low {
            below += 1
        } else if let high, v > high {
            above += 1
        } else {
            within += 1
        }
    }
    return RangeDist(
        below: pctOf(below, values.count),
        within: pctOf(within, values.count),
        above: pctOf(above, values.count)
    )
}

/// BP time-in-range against BOTH bands: a reading is above if EITHER value is above its band,
/// below if either is below, high winning a split (`bpBandStatus`). Nil with no readings or no
/// systolic band. A paired share needs BOTH pairs (all four edges), else nil.
func bpRangeDistribution(_ series: [MeasurementOut], _ band: DrawableBand) -> RangeDist? {
    // ↔ web/Android bpRangeDistribution, Python measurement_summary: complete pairs only. The
    // caller's explicit numbers as a resolved band: a supplied edge is available and included, an
    // omitted one absent (open) — classified by the one server-policy port.
    if band.low == nil || band.high == nil || band.value2Low == nil || band.value2High == nil { return nil }
    func state(_ v: Double?) -> String { v == nil ? "absent" : "available" }
    let resolved = ResolvedRangeOut(
        hi2_inclusive: band.value2High != nil, hi_inclusive: band.high != nil, high: band.high, label: "No reference",
        lo2_inclusive: band.value2Low != nil, lo_inclusive: band.low != nil, low: band.low, sources: RangeSourcesOut(),
        states: RangeStatesOut(high: state(band.high), low: state(band.low), target: "absent",
                               value2_high: state(band.value2High), value2_low: state(band.value2Low)),
        target: nil, unit: nil, value2_high: band.value2High, value2_low: band.value2Low
    )
    let pairs = series.filter { $0.value2 != nil }
    if pairs.isEmpty { return nil }
    var below = 0
    var above = 0
    var within = 0
    for m in pairs {
        guard let status = bpBandStatus(m.value, m.value2, resolved) else { return nil }
        switch status {
        case "high": above += 1
        case "low": below += 1
        default: within += 1
        }
    }
    return RangeDist(
        below: pctOf(below, pairs.count),
        within: pctOf(within, pairs.count),
        above: pctOf(above, pairs.count)
    )
}

/// ↔ web/Android bpMeanSufficient, Python measurement_summary: both components need five.
func bpMeanSufficient(_ systolicCount: Int, _ diastolicCount: Int) -> Bool {
    systolicCount >= sparseReadings && diastolicCount >= sparseReadings
}

/// The line under the BP range bar naming both bands, or nil without a systolic band.
func bpRangeCaption(_ low: Double?, _ high: Double?, _ low2: Double?, _ high2: Double?, _ unit: String?) -> String? {
    guard let low, let high else { return nil }
    var dia = ""
    if let low2, let high2 { dia = " · diastolic \(fmtBand(low2, high2))" }
    let u = (unit?.isEmpty ?? true) ? "" : " \(unit!)"
    return "Systolic \(fmtBand(low, high))\(dia)\(u). A reading counts as above or below if either value is."
}

struct Bucket {
    let label: String
    let mean: Double
    let count: Int
}

private let PART_OF_DAY = ["Night", "Morning", "Afternoon", "Evening"]
private let WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

/// Average value by part-of-day (raw readings only).
func partOfDayAverages(_ series: [MeasurementOut]) -> [Bucket] {
    var sums = [Double](repeating: 0, count: 4)
    var counts = [Int](repeating: 0, count: 4)
    for m in series {
        let h = localHour(measuredMillis(m.measured_at))
        let b = min(3, h / 6)
        sums[b] += m.value
        counts[b] += 1
    }
    return PART_OF_DAY.enumerated().map { i, l in
        Bucket(label: l, mean: counts[i] > 0 ? sums[i] / Double(counts[i]) : 0.0, count: counts[i])
    }
}

/// Average by weekday (Mon→Sun); cumulative metrics average each weekday's daily total.
func dayOfWeekAverages(_ series: [MeasurementOut], _ cumulative: Bool) -> [Bucket] {
    struct Day { var sum: Double; var n: Int; let dow: Int }
    var byDay: [String: Day] = [:]
    let counted = cumulative ? countedInDayTotal(series) { localDayString(measuredMillis($0.measured_at)) } : series
    for m in counted {
        let ms = measuredMillis(m.measured_at)
        let key = localDayString(ms)
        var e = byDay[key] ?? Day(sum: 0.0, n: 0, dow: localDowMon0(ms))
        e.sum += m.value
        e.n += 1
        byDay[key] = e
    }
    var sums = [Double](repeating: 0, count: 7)
    var counts = [Int](repeating: 0, count: 7)
    for d in byDay.values {
        sums[d.dow] += cumulative ? d.sum : d.sum / Double(d.n)
        counts[d.dow] += 1
    }
    return WEEKDAYS.enumerated().map { i, l in
        Bucket(label: l, mean: counts[i] > 0 ? sums[i] / Double(counts[i]) : 0.0, count: counts[i])
    }
}

/// Frequency histogram over `buckets` equal-width bins. Empty for < 3 values.
func histogramBins(_ values: [Double], _ buckets: Int = 10) -> [(Double, Double, Int)] {
    if values.count < 3 { return [] }
    let mn = values.min()!
    let mx = values.max()!
    if mn == mx { return [(mn, mx, values.count)] }
    let width = (mx - mn) / Double(buckets)
    var counts = [Int](repeating: 0, count: buckets)
    for v in values { counts[min(buckets - 1, Int((v - mn) / width))] += 1 }
    return (0..<buckets).map { (mn + Double($0) * width, mn + Double($0 + 1) * width, counts[$0]) }
}

private func n(_ v: Double, _ dp: Int = 1) -> String {
    v == Double(Int64(v)) ? String(Int64(v)) : String(format: "%.\(dp)f", v)
}

/// Semantic trend tone → colour (up isn't always bad; direction-neutral metrics read blue).
private func toneColor(_ tone: String) -> Color {
    switch tone {
    case "good": return Color.brandPrimary
    case "bad": return toneColor(Tone.OCHRE) // Compose colorScheme.tertiary (concerning = ochre)
    default: return composeColor(0xFF2563EB)
    }
}

/// Recent-trend pill, tinted by whether the move is in the metric's good direction. `label` says
/// which series drives it when that isn't obvious ("Recent trend (systolic)").
private struct TrendPillRow: View {
    let dir: String
    let tone: String
    let value: String
    var label: String = "Recent trend"

    var body: some View {
        let c = toneColor(tone)
        let arrow = dir == "up" ? "↑" : (dir == "down" ? "↓" : "→")
        HStack(spacing: 8) {
            MutedText(label)
            Text(dir == "steady" ? "Steady" : "\(arrow) \(value)")
                .font(.caption.weight(.semibold))
                .foregroundStyle(c)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(c.opacity(0.15), in: Capsule())
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 2)
    }
}

private struct StatTiles: View {
    let tiles: [(String, String)]
    // Widen a tile whose value is long — a paired BP range ("118/72–132/88 mmHg") is clipped at
    // 104pt on one line. Twin: android StatTiles tileWidth/valueMaxLines.
    var minTileWidth: CGFloat = 104
    var valueLineLimit: Int = 1

    var body: some View {
        // Borderless serif-number grid (the design's analytics block), ~3 per row.
        LazyVGrid(
            columns: [GridItem(.adaptive(minimum: minTileWidth), spacing: 8, alignment: .topLeading)],
            alignment: .leading,
            spacing: 8
        ) {
            ForEach(tiles.indices, id: \.self) { i in
                VStack(alignment: .leading, spacing: 0) {
                    Text(tiles[i].1)
                        .font(.title3.weight(.medium))
                        .fontDesign(.serif)
                        .lineLimit(valueLineLimit)
                    MutedText(tiles[i].0)
                }
                .padding(.vertical, 2)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

struct MetricAnalyticsPanel: View {
    let series: [MeasurementOut]
    let metric: String
    let customMetric: String?
    let unit: String?
    let low: Double?
    let high: Double?
    let cumulative: Bool
    // Optional — enable the population-percentile block. Only shown for metrics with a
    // reference table AND a known age + sex. TWIN: web MetricAnalyticsPanel.
    var sex: String? = nil
    var ageYears: Int? = nil
    /// The resolution `series` was fetched at. `.day`/`.hour` means each element is a bucket
    /// MEAN, not a reading: every reading-level statistic (distribution, median/IQR,
    /// percentiles, time-of-day and weekday bars, time-in-range) is then UNCOMPUTABLE, so it is
    /// hidden rather than computed over means and presented as reading-level — and what remains
    /// is relabelled ("82 days", "Daily range"). TWIN: web MetricAnalyticsPanel /
    /// Android MetricAnalyticsPanel.
    var grain: Grain = .raw
    /// The buckets' own exact extremes (min of mins, max of maxes) — the honest "daily range",
    /// which the means' own min/max would understate. Twin: web `bucketExtent`.
    var bucketExtent: (Double, Double)? = nil
    /// The window's exact mean OF READINGS (Σ totals / Σ counts). Averaging the bucket means
    /// instead would weight a day holding 2 readings the same as a day holding 288 — a different
    /// statistic under the same label. Twin: web `bucketMean` / Android `bucketMean`.
    var bucketMean: Double? = nil
    /// The window these statistics actually cover, when it is narrower than the chart above.
    var windowNote: String? = nil
    /// The band for a paired metric's SECOND value (BP diastolic) — `low`/`high` are systolic.
    /// Declared LAST so the memberwise init takes them last. TWIN: web MetricAnalyticsPanel
    /// `low2`/`high2`, Android MetricAnalyticsPanel.
    var low2: Double? = nil
    var high2: Double? = nil
    /// The TRUE reading count of a raw window whose `series` may be a max_points-decimated sample
    /// (the server summary's n — the count the chart above prints as "n = 4032 (showing 1000)").
    /// It is what the count line, the "Readings" tile and the tier state. Nil (every
    /// caller but the Measurements screen) keeps the payload count. Declared LAST so the memberwise
    /// init takes it last. TWIN: web MetricAnalyticsPanel `summary` (`agg.count`), Android
    /// MetricAnalyticsPanel `readingCount`.
    var readingCount: Int? = nil
    /// Opens the person's Growth screen, when reachable: a known child's BMI note links there
    /// instead of an adult category. Declared LAST so the memberwise init takes it last.
    /// TWIN: web `growthHref`, Android `onOpenGrowth`.
    var onOpenGrowth: (() -> Void)? = nil
    /// `isKnownMinor`: no adult blood pressure category or "Below 130/80" share. TWIN: Android.
    var minor = false

    var body: some View {
        // Tiered by what the reading count can honestly support (`analyticsTier`): nothing at all
        // below two readings, key figures only below five. A bucketed panel is never tiered — its
        // count is buckets, and it already hides every reading-level figure. The screen computes
        // the same tier to drop the panel's surroundings. TWIN: web/Android panels.
        if let stats = analyzeSeries(series, cumulative),
           grain != .raw || analyticsTier(analyticsTierCount(stats, readingCount)) != .hidden {
            // Bucketed series (rollup means) — the honesty gate below.
            let bucketed = grain != .raw
            let sparse = !bucketed && analyticsTier(analyticsTierCount(stats, readingCount)) == .sparse
            let adj = grainAdjective(grain)
            let u = unit.map { " \($0)" } ?? ""
            // Recent trend, coloured by whether the move is in the metric's GOOD direction.
            let dir: String = {
                guard let t = stats.trend, abs(t) >= 1e-9 else { return "steady" }
                return t > 0 ? "up" : "down"
            }()
            let tone = trendTone(metricGoodDirection(metric, customMetric), dir)
            // Blood pressure is a PAIRED series: raw readings carrying a diastolic get
            // paired figures, a split range bar and separate systolic/diastolic charts. A bucketed
            // BP window (its points are bucket MEANS) or one with no diastolic at all keeps the
            // single-value tiles.
            let bp = (metric == "blood_pressure" && !bucketed) ? bpFigures(series) : nil
            // Every BP trend / "more statistics" figure is computed over the systolic value — say so.
            let isBp = metric == "blood_pressure"
            let trendLabel = isBp ? "Recent trend (systolic)" : "Recent trend"
            // One typo (260 kg among 82s) can drag a plain average a long way — say so, with the
            // average without it. Raw, full-tier, single-value series only: a BP note is
            // a recorded follow-up, and a bucketed or cumulative average has no readings to fence.
            let extreme: ExtremeReadings? = (!cumulative && !bucketed && !sparse && !isBp)
                ? extremeReadings(series.map { $0.value }).flatMap { n($0.fencedMean) != n(stats.mean) ? $0 : nil }
                : nil

            SectionCard("Analytics") {
                // Counts say what they actually count — a bucketed series has N days/hours, not
                // N readings (the old label overstated a decade of data by ~100×).
                MutedText(analyticsCountLine(stats, grain, cumulative, readingCount))
                if let windowNote {
                    MutedText(windowNote)
                }

                // Lead with the plain-language interpretation (category / % in range / TTR …).
                // Every one of these is a reading-level figure (% of readings in band, TTR
                // interpolated between readings, feverish reading counts) — hidden, never
                // recomputed over bucket means. A sparse window keeps the block but not its
                // percentage shares.
                if !bucketed {
                    MetricInsights(
                        metric: metric, series: series, stats: stats, unit: unit, low: low, high: high,
                        sparse: sparse, ageYears: ageYears, minor: minor, onOpenGrowth: onOpenGrowth
                    )
                }

                // Key figures — a few, large; raw statistics live under "More statistics". A
                // cumulative metric keeps its own tiles even when bucketed: a bucket's SUM is the
                // day's exact total, so day totals / best day / days logged stay true statements.
                if cumulative {
                    let bestDayLabel = "Best day" + (stats.bestDay.map { " · " + fmtShortDate($0.0) } ?? "")
                    StatTiles(tiles: [
                        ("Daily average", n(stats.dailyMean, 0) + u),
                        (bestDayLabel, n(stats.bestDay?.1 ?? 0.0, 0) + u),
                        ("Total", n(stats.total, 0) + u),
                        ("Days logged", String(stats.daysLogged)),
                    ])
                } else if bp != nil {
                    // Both halves of Latest come from the newest reading; whole-mmHg averages;
                    // per-component extremes. Wider, two-line tiles so "118/72–132/88 mmHg" is
                    // never clipped.
                    StatTiles(tiles: bpKeyFigureTiles(series, unit), minTileWidth: 160, valueLineLimit: 2)
                    if !sparse, let t = stats.trend {
                        TrendPillRow(dir: dir, tone: tone, value: "\(n(abs(t)))\(u)", label: trendLabel)
                    }
                } else {
                    // The last point of a bucketed series is a bucket MEAN, never a reading; and
                    // its "range" is the lowest/highest READING in any bucket — not the spread of
                    // the means, which would understate every excursion.
                    let rangeValue: String = {
                        if bucketed, let ext = bucketExtent {
                            return "\(n(ext.0))–\(n(ext.1))\(u)"
                        }
                        return "\(n(stats.min))–\(n(stats.max))\(u)"
                    }()
                    StatTiles(tiles: [
                        (bucketed ? "Latest \(adj) mean" : "Latest",
                         stats.latest.map { "\(n($0))\(u)" } ?? "—"),
                        ("Average", "\(n(bucketed ? (bucketMean ?? stats.mean) : stats.mean))\(u)"),
                        (bucketed ? "\(adj.capitalized) range" : "Range", rangeValue),
                    ])
                    if let ex = extreme {
                        MutedText(extremeAverageNote(ex.below, ex.above, stats.mean > ex.fencedMean, n(ex.fencedMean) + u))
                    }
                    // A sparse window's "trend" is two halves of 2–4 readings — not a pattern.
                    if !sparse, let t = stats.trend {
                        TrendPillRow(dir: dir, tone: tone, value: "\(n(abs(t)))\(u)", label: trendLabel)
                    }
                }

                // Time-in-range stays visible — the most actionable read of a banded metric.
                // It is a per-READING count: over bucket means it systematically overstates
                // (a day averaging 6.5 mmol/L can have spent hours above 10), so it is hidden
                // for a bucketed series rather than quietly redefined — and for a sparse one,
                // where "67% in range" is two readings of three. Blood pressure is judged against
                // BOTH bands — a reading is out if either value is — and the caption names them.
                if !bucketed && !sparse {
                    if bp != nil {
                        RangeBar(
                            dist: bpRangeDistribution(
                                series,
                                DrawableBand(low: low, high: high, value2Low: low2, value2High: high2)
                            ),
                            caption: bpRangeCaption(low, high, low2, high2, unit)
                        )
                    } else {
                        RangeBar(dist: rangeDistribution(seriesValues(series, cumulative), low, high))
                    }
                }

                // Progressive disclosure: the statistician's detail, hidden until asked for.
                // Median/IQR/SD/CV are order statistics OF THE MEANS once bucketed — hidden. For
                // blood pressure they stay systolic-only (a recorded follow-up), and the labels say so.
                if !cumulative && !bucketed && !sparse {
                    ExpandSection("More statistics") {
                        let tiles: [(String, String)] = {
                            let sfx = isBp ? " (systolic)" : ""
                            var t: [(String, String)] = [
                                ("Median\(sfx)", "\(n(stats.median))\(u)"),
                                ("Middle 50%\(sfx)", "\(n(stats.p25))–\(n(stats.p75))\(u)"),
                                ("Spread (SD)\(sfx)", "±\(n(stats.stdDev))\(u)"),
                            ]
                            if let cv = stats.cv { t.append(("Consistency (CV)\(sfx)", "\(n(cv, 0))%")) }
                            t.append(("Readings", String(readingCount ?? stats.count)))
                            return t
                        }()
                        StatTiles(tiles: tiles)
                    }
                }

                // Progressive disclosure: distribution, timing patterns, population context.
                // Bucketed: the histogram would bin MEANS, "by time of day" collapses (a day
                // bucket has no time of day) and the percentile block ranks means — all hidden.
                // Deliberately NO "narrow the window" affordance: the caller only hands this panel
                // buckets when the bounded RAW window came back empty, so a narrower window is one
                // we already know holds no readings. TWIN: web/Android panels.
                if sparse {
                    // Where the statistics would be, say what unlocks them.
                    MutedText(sparseStatsHint(cumulative))
                } else if !bucketed {
                    ExpandSection("Distribution & patterns") {
                        if bp != nil {
                            // Paired: each half gets its own titled chart (the diastolic one shades
                            // the diastolic band), reusing the single-value charts over diastolicSeries.
                            let dia = diastolicSeries(series)
                            HistogramView(
                                values: seriesValues(series, false), low: low, high: high, unit: unit,
                                title: "Systolic distribution"
                            )
                            HistogramView(
                                values: seriesValues(dia, false), low: low2, high: high2, unit: unit,
                                title: "Diastolic distribution"
                            )
                            PatternBars(title: "Systolic by time of day", buckets: partOfDayAverages(series))
                            PatternBars(title: "Diastolic by time of day", buckets: partOfDayAverages(dia))
                            PatternBars(title: "Systolic by weekday", buckets: dayOfWeekAverages(series, false))
                            PatternBars(title: "Diastolic by weekday", buckets: dayOfWeekAverages(dia, false))
                        } else {
                            HistogramView(values: seriesValues(series, cumulative), low: low, high: high, unit: unit)
                            if !cumulative {
                                PatternBars(title: "By time of day", buckets: partOfDayAverages(series))
                            }
                            PatternBars(
                                title: cumulative ? "Average by weekday" : "By weekday",
                                buckets: dayOfWeekAverages(series, cumulative)
                            )
                        }
                        if !cumulative {
                            PercentileInsight(metric: metric, series: series, sex: sex, ageYears: ageYears)
                        }
                    }
                } else {
                    MutedText(
                        "Distribution, median, time of day and time in range need individual " +
                            "readings — this window is summarised as \(stats.count) " +
                            "\(grainNoun(grain))\(stats.count == 1 ? "" : "s")."
                    )
                }
            }
        }
    }
}

/// Small labelled bar chart for pattern breakdowns (time-of-day, weekday).
private struct PatternBars: View {
    let title: String
    let buckets: [Bucket]

    var body: some View {
        if buckets.filter({ $0.count > 0 }).count >= 2 {
            let maxMean = Swift.max(buckets.map { $0.mean }.max() ?? 0.0, 1.0)
            VStack(alignment: .leading, spacing: 2) {
                MutedText(title)
                Canvas { ctx, size in
                    let gap: CGFloat = 6
                    let bw = (size.width - gap * CGFloat(buckets.count - 1)) / CGFloat(buckets.count)
                    for (i, b) in buckets.enumerated() where b.count > 0 {
                        let h = size.height * CGFloat(b.mean / maxMean)
                        let rect = CGRect(x: CGFloat(i) * (bw + gap), y: size.height - h, width: bw, height: h)
                        ctx.fill(Path(rect), with: .color(Color.brandPrimary.opacity(0.6)))
                    }
                }
                .frame(height: 64)
                .accessibilityLabel("\(title) chart; values listed below")
                MutedText(
                    buckets.filter { $0.count > 0 }
                        .map { "\($0.label.prefix(3)) \(n($0.mean))" }
                        .joined(separator: " · ")
                )
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 4)
        }
    }
}

/// Population-percentile block — where the person's median (typical) value sits against an
/// age/sex reference. Only shown for a metric with a reference table when age + sex are known.
/// Population context, not a diagnosis (the screen's shared MedicalDisclaimer covers it).
/// TWIN: web MetricAnalyticsPanel PercentileInsight.
private struct PercentileInsight: View {
    let metric: String
    let series: [MeasurementOut]
    let sex: String?
    let ageYears: Int?

    var body: some View {
        if let sex, let ageYears {
            let rows: [(PctMetricDef, Double, Int)] = percentileDefsFor(metric).compactMap { def in
                let values = series.compactMap { def.component == "value2" ? $0.value2 : $0.value }
                guard let typical = medianOf(values),
                      let pct = percentileFor(def, sex, ageYears, typical) else { return nil }
                return (def, typical, pct)
            }
            if !rows.isEmpty {
                let who = "\(ageYears)-year-old \(sex == "male" ? "man" : "woman")"
                VStack(alignment: .leading, spacing: 0) {
                    MutedText("Compared with others your age")
                    ForEach(rows.indices, id: \.self) { i in
                        let (def, typical, pct) = rows[i]
                        Text("\(def.label) of \(n(typical)) \(def.unit) is around the \(ordinal(pct)) percentile for a \(who).")
                            .font(.subheadline)
                            .padding(.top, 2)
                        GeometryReader { geo in
                            ZStack(alignment: .leading) {
                                RoundedRectangle(cornerRadius: 4).fill(Color.brandMuted)
                                Rectangle()
                                    .fill(Color.brandPrimary)
                                    .frame(width: geo.size.width * CGFloat(pct) / 100)
                            }
                            .clipShape(RoundedRectangle(cornerRadius: 4))
                        }
                        .frame(height: 8)
                        .padding(.top, 2)
                        .accessibilityLabel("\(def.label) at the \(ordinal(pct)) percentile for a \(who)")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 4)
            }
        }
    }
}

/// Horizontal stacked bar: % of readings below / within / above the reference band (`dist` from
/// `rangeDistribution` / `bpRangeDistribution`; nothing without one). `caption` names the bands
/// when the rule isn't a single band (blood pressure).
private struct RangeBar: View {
    let dist: RangeDist?
    var caption: String? = nil

    var body: some View {
        if let dist {
            let belowColor = composeColor(0xFF38BDF8)
            let withinColor = composeColor(0xFF10B981)
            let aboveColor = composeColor(0xFFFBBF24)
            VStack(alignment: .leading, spacing: 2) {
                MutedText("Time in range (by reading)")
                GeometryReader { geo in
                    HStack(spacing: 0) {
                        if dist.below > 0 {
                            Rectangle().fill(belowColor)
                                .frame(width: geo.size.width * CGFloat(dist.below) / 100)
                        }
                        if dist.within > 0 {
                            Rectangle().fill(withinColor)
                                .frame(width: geo.size.width * CGFloat(dist.within) / 100)
                        }
                        if dist.above > 0 {
                            Rectangle().fill(aboveColor)
                                .frame(maxWidth: .infinity)
                        }
                    }
                }
                .frame(height: 12)
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .accessibilityHidden(true) // percentages read out in the text below
                MutedText("Below \(dist.below)% · In range \(dist.within)% · Above \(dist.above)%")
                if let caption {
                    MutedText(caption)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 4)
        }
    }
}

/// Value-distribution histogram, with the reference band highlighted. `title` names the series
/// when a panel draws more than one ("Systolic distribution"), in the accessibility label too.
private struct HistogramView: View {
    let values: [Double]
    let low: Double?
    let high: Double?
    let unit: String?
    var title: String = "Distribution"

    var body: some View {
        let bins = histogramBins(values, 10)
        if bins.count >= 2 {
            let maxCount = Swift.max(bins.map { $0.2 }.max() ?? 1, 1)
            let peak: (Double, Double, Int) = {
                var p = bins.first!
                for b in bins.dropFirst() where b.2 > p.2 { p = b }
                return p
            }()
            let inBandColor = composeColor(0xFF10B981)
            let outColor = Color.brandPrimary.opacity(0.5)
            let hasBand = low != nil || high != nil
            let unitSuffix = unit.map { " (\($0))" } ?? ""
            VStack(alignment: .leading, spacing: 2) {
                MutedText(title)
                Canvas { ctx, size in
                    let gap: CGFloat = 2
                    let bw = (size.width - gap * CGFloat(bins.count - 1)) / CGFloat(bins.count)
                    for (i, bin) in bins.enumerated() {
                        let (x0, x1, count) = bin
                        let h = size.height * CGFloat(count) / CGFloat(maxCount)
                        let inBand = (low == nil || x1 >= low!) && (high == nil || x0 <= high!)
                        let color: Color = !hasBand ? outColor
                            : (inBand ? inBandColor : Color.brandPrimary.opacity(0.3))
                        let rect = CGRect(x: CGFloat(i) * (bw + gap), y: size.height - h, width: bw, height: h)
                        ctx.fill(Path(rect), with: .color(color))
                    }
                }
                .frame(height: 72)
                .accessibilityLabel(
                    "\(title) of \(values.count) readings from \(n(bins.first!.0, 0)) to " +
                        "\(n(bins.last!.1, 0))\(unitSuffix)" +
                        ", most often around \(n(peak.0, 0))–\(n(peak.1, 0))"
                )
                HStack {
                    MutedText(n(bins.first!.0, 0))
                    Spacer()
                    MutedText("Value\(unitSuffix) · taller = more often")
                    Spacer()
                    MutedText(n(bins.last!.1, 0))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 4)
        }
    }
}

/// Pearson correlation over paired values — nil with fewer than 3 pairs or a
/// zero-variance side. Twin: web `web/src/lib/analytics.ts` `pearson`.
func pearson(_ xs: [Double], _ ys: [Double]) -> Double? {
    let n = min(xs.count, ys.count)
    if n < 3 { return nil }
    let mx = average(Array(xs.prefix(n)))
    let my = average(Array(ys.prefix(n)))
    var num = 0.0
    var dx = 0.0
    var dy = 0.0
    for i in 0..<n {
        let a = xs[i] - mx
        let b = ys[i] - my
        num += a * b
        dx += a * a
        dy += b * b
    }
    if dx == 0.0 || dy == 0.0 { return nil }
    return num / (dx * dy).squareRoot()
}

/// Day (YYYY-MM-DD) → value: mean of the day's readings, or the day's SUM for
/// cumulative tallies. Twin: web `dailySeriesMap`.
func dailySeriesMap(_ series: [MeasurementOut], _ cumulative: Bool) -> [String: Double] {
    let grouped = Dictionary(grouping: series) { String($0.measured_at.prefix(10)) }
    return grouped.mapValues { rows in
        cumulative ? countedInDayTotal(rows) { _ in "" }.map { $0.value }.reduce(0, +) : average(rows.map { $0.value })
    }
}

/// Pair two day-keyed maps on their shared days. Twin: web `alignByDay`.
func alignByDay(_ a: [String: Double], _ b: [String: Double]) -> ([Double], [Double]) {
    var xs: [Double] = []
    var ys: [Double] = []
    for (day, x) in a {
        guard let y = b[day] else { continue }
        xs.append(x)
        ys.append(y)
    }
    return (xs, ys)
}

/// Plain-language strength for a correlation coefficient. Twin: web `correlationLabel`.
func correlationLabel(_ r: Double) -> String {
    if abs(r) >= 0.7 { return "strong" }
    if abs(r) >= 0.4 { return "moderate" }
    if abs(r) >= 0.2 { return "weak" }
    return "very weak"
}

/// Time in Therapeutic Range by the Rosendaal method: linear interpolation between
/// consecutive INR results, fraction of interpolated time inside [low, high]. Segments
/// with more than `maxGapDays` between tests are excluded entirely (the standard clinic
/// convention). Returns (pct, days) or nil with fewer than 2 usable points.
/// Twin: web `web/src/lib/analytics.ts` `rosendaalTTR` — keep in sync.
func rosendaalTTR(
    _ series: [MeasurementOut],
    _ low: Double,
    _ high: Double,
    _ maxGapDays: Int = 56
) -> (Int, Int)? {
    let pts: [(Int64, Double)] = series
        .map { (measuredMillis($0.measured_at), $0.value) }
        .enumerated()
        .sorted { ($0.element.0, $0.offset) < ($1.element.0, $1.offset) }
        .map { $0.element }
    if pts.count < 2 { return nil }
    let maxGap = Double(Int64(maxGapDays) * 86_400_000)
    var total = 0.0
    var inRange = 0.0
    for i in 1..<pts.count {
        let t = Double(pts[i].0 - pts[i - 1].0)
        if t <= 0 || t > maxGap { continue }
        total += t
        let v1 = pts[i - 1].1
        let v2 = pts[i].1
        if v1 == v2 {
            if v1 >= low && v1 <= high { inRange += t }
            continue
        }
        // v(t) is linear, so the in-band time is one interval: clip [t(low), t(high)] to [0, t].
        let tAt = { (y: Double) -> Double in ((y - v1) / (v2 - v1)) * t }
        var a = tAt(low)
        var b = tAt(high)
        if a > b { swap(&a, &b) }
        inRange += max(min(t, b) - max(0.0, a), 0.0)
    }
    if total <= 0 { return nil }
    return (Int(mathRound((inRange / total) * 100)), Int(mathRound(total / 86_400_000.0)))
}

private struct MetricInsights: View {
    let metric: String
    let series: [MeasurementOut]
    let stats: SeriesStats
    let unit: String?
    let low: Double?
    let high: Double?
    let sparse: Bool
    let ageYears: Int?
    let minor: Bool
    let onOpenGrowth: (() -> Void)?

    var body: some View {
        let tiles = metricInsightTiles(metric, series, stats, unit, low, high, sparse, ageYears, minor)
        if !tiles.isEmpty {
            StatTiles(tiles: tiles)
        }
        // A known child's BMI: the Growth note stands where the adult category would be.
        if metric == "bmi", let latest = stats.latest, bmiCategory(latest, ageYears) == nil {
            BmiChildNote(onOpenGrowth: onOpenGrowth)
        }
    }
}

/// The plain-language insight block's tiles (label, value); empty renders nothing. Pure so the
/// sparse rule is pinned without a UI test (SparseSeriesTests).
///
/// A `sparse` window keeps the categories, counts, extremes and ratios but drops every
/// percentage-of-readings share — "100% within range" of three readings is the claim the sparse
/// tier removed the time-in-range bar to avoid — and the INR TTR, a Rosendaal interpolation across
/// two to four readings. Twin: web MetricAnalyticsPanel `Insights`, android `metricInsightTiles`.
func metricInsightTiles(
    _ metric: String,
    _ series: [MeasurementOut],
    _ stats: SeriesStats,
    _ unit: String?,
    _ low: Double?,
    _ high: Double?,
    _ sparse: Bool,
    // Adult BMI bands only: a known child (< ADULT_BMI_MIN_AGE) gets no "Category" tile.
    _ ageYears: Int? = nil,
    // The blood pressure stages are adults' too: a minor gets no "Category" or "Below 130/80".
    _ minor: Bool = false
) -> [(String, String)] {
    let u = unit.map { " \($0)" } ?? ""
    switch metric {
    case "blood_pressure":
        if series.isEmpty { return [] }
        // Whole-mmHg means, rounded half-up — a truncated 119.5 read "119/79 Normal" where web
        // said "120/79 Elevated". No diastolic at all: "—", never an invented "/0".
        let f = bpFigures(series)
        let avgSys = f?.meanSys ?? Int(mathRound(average(series.map { $0.value })))
        var t: [(String, String)] = [
            ("Average BP", f.map { "\($0.meanSys)/\($0.meanDia)" } ?? "\(avgSys)/—"),
        ]
        if !minor, bpMeanSufficient(series.count, series.filter({ $0.value2 != nil }).count) {
            t.append(("Category", bpCategory(avgSys, f?.meanDia ?? 0)))
        }
        // Below the stage-1 line (130/80) — "Normal" AND "Elevated", so it can't be called
        // "normal" beside a Category tile that says Elevated. Hidden when sparse or unknowable.
        if !minor, !sparse, let below = bpBelowStage1Pct(series) { t.append(("Below 130/80", "\(below)%")) }
        return t
    case "heart_rate":
        // No fixed-band share ("In 60–100 bpm"): a reading is judged only against a range the person
        // chose. Twin: web MetricAnalyticsPanel (already dropped), android `metricInsightTiles`.
        return [
            ("Resting (lowest)", "\(n(stats.min, 0))\(u)"),
            ("Peak", "\(n(stats.max, 0))\(u)"),
        ]
    case "weight":
        let sorted = stableSortedBy(series) { measuredMillis($0.measured_at) }
        let change = sorted.last!.value - sorted.first!.value
        return [
            ("Net change", "\(change >= 0 ? "+" : "")\(n(change))\(u)"),
            ("Lowest", "\(n(stats.min))\(u)"),
        ]
    case "bmi":
        guard let latest = stats.latest else { return [] }
        guard let cat = bmiCategory(latest, ageYears) else { return [("Latest BMI", n(latest))] }
        return [("Latest BMI", n(latest)), ("Category", cat)]
    case "temperature":
        return [("Highest", "\(n(stats.max))\(u)")]
    case "oxygen_saturation":
        return [("Lowest SpO₂", "\(n(stats.min))%")]
    case "peak_flow":
        // Asthma action-plan zones are % of PERSONAL BEST — computed over the
        // readings in this window (no population "normal" exists for peak flow).
        guard let best = series.map({ $0.value }).max(), let latest = stats.latest, best > 0 else { return [] }
        let pct = Int(mathRound((latest / best) * 100))
        let zone = pct >= 80 ? "Green zone" : (pct >= 50 ? "Yellow zone" : "Red zone")
        return [
            ("Best (this window)", "\(n(best, 0))\(u)"),
            ("Latest vs best", "\(pct)%"),
            ("Zone", zone),
        ]
    case "inr":
        // Time in Therapeutic Range (Rosendaal) against the chart's effective band —
        // the per-person override when set, else the 2.0–3.0 default. ≥70% is the
        // usual clinic target.
        guard let low, let high, let ttr = rosendaalTTR(series, low, high) else { return [] }
        var t: [(String, String)] = []
        if !sparse {
            t.append(("TTR (\(fmtBand(low, high)))", "\(ttr.0)%"))
            t.append(("Interpolated over", "\(ttr.1) days"))
        }
        if let latest = stats.latest { t.append(("Latest INR", n(latest, 2))) }
        return t
    default:
        // Custom metrics + presets without a bespoke block: reference-range adherence.
        // "within" needs both of the person's own edges; a one-sided band shows no share.
        guard !sparse, let low, let high else { return [] }
        let ok = series.filter { m in m.value >= low && m.value <= high }.count
        return [("Within range", "\(pctOf(ok, series.count))%")]
    }
}

/// Breakdown of workouts by activity type over the loaded window. Twin: web ActivityBreakdownCard.
struct ActivityBreakdownCard: View {
    let sessions: [WorkoutSessionOut]

    var body: some View {
        if !sessions.isEmpty {
            let byType: [(String, Int)] = {
                var counts: [String: Int] = [:]
                var order: [String] = []
                for s in sessions {
                    if counts[s.activity_type] == nil { order.append(s.activity_type) }
                    counts[s.activity_type, default: 0] += 1
                }
                return order.map { ($0, counts[$0]!) }.sorted { $0.1 > $1.1 }
            }()
            let maxCount = Swift.max(byType.map { $0.1 }.max() ?? 1, 1)
            SectionCard("Workout types (90 days)") {
                ForEach(byType.indices, id: \.self) { i in
                    let (type, count) = byType[i]
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            Text(type.replacingOccurrences(of: "_", with: " ").replaceFirstCharUppercase())
                                .font(.subheadline)
                            Spacer()
                            MutedText("\(count) session\(count == 1 ? "" : "s")")
                        }
                        Canvas { ctx, size in
                            ctx.fill(Path(CGRect(origin: .zero, size: size)), with: .color(Color.brandMuted))
                            ctx.fill(
                                Path(CGRect(x: 0, y: 0, width: size.width * CGFloat(count) / CGFloat(maxCount), height: size.height)),
                                with: .color(Color.brandPrimary.opacity(0.7))
                            )
                        }
                        .frame(height: 6)
                        .accessibilityHidden(true) // count shown as adjacent text
                    }
                    .padding(.vertical, 2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                MutedText("\(sessions.count) workouts total.")
            }
        }
    }
}

private func bpCategory(_ sys: Int, _ dia: Int) -> String {
    if sys >= 180 || dia >= 120 { return "Crisis" }
    if sys >= 140 || dia >= 90 { return "Stage 2" }
    if sys >= 130 || dia >= 80 { return "Stage 1" }
    if sys >= 120 { return "Elevated" }
    return "Normal"
}

/// The age from which the adult BMI and body-shape cut-points apply. TWIN: web `ADULT_BMI_MIN_AGE`
/// (`web/src/lib/analytics.ts`) ↔ Android `ui/Analytics.kt`.
let ADULT_BMI_MIN_AGE = 18

/// Shown in place of the BMI category for a known child — byte-identical to web/Android.
let BMI_CHILD_NOTE = "Adult BMI bands don't apply under 18 — see Growth for centiles"

/// BMI category on the adult cut-points 18.5/25/30. Nil for a KNOWN child (age < 18): a healthy
/// 4-year-old's BMI of 16 is not "Underweight". An unknown age keeps the adult category. The
/// labels are byte-identical on all three clients — the healthy band is "Healthy weight".
/// TWIN: web `bmiCategory` ↔ Android `bmiCategory`.
func bmiCategory(_ bmi: Double, _ ageYears: Int? = nil) -> String? {
    if let ageYears, ageYears < ADULT_BMI_MIN_AGE { return nil }
    if bmi < 18.5 { return "Underweight" }
    if bmi < 25 { return "Healthy weight" }
    if bmi < 30 { return "Overweight" }
    return "Obese"
}

/// What a known child's BMI shows instead of an adult category — one view for the
/// body-composition tile and the analytics panel. The whole sentence is the button (its
/// accessible name) when Growth can be opened; plain text otherwise. TWIN: web/Android `BmiChildNote`.
struct BmiChildNote: View {
    let onOpenGrowth: (() -> Void)?

    var body: some View {
        if let onOpenGrowth {
            Button(action: onOpenGrowth) {
                Text(BMI_CHILD_NOTE)
                    .font(.caption)
                    .multilineTextAlignment(.leading)
            }
            .frame(minHeight: 44)
        } else {
            MutedText(BMI_CHILD_NOTE)
        }
    }
}

/// Shown once under the body-shape figures of a known child, which carry no category —
/// byte-identical to web/Android.
let SHAPE_CHILD_NOTE = "Adult waist and body-shape categories don't apply under 18."

// Category bands for the BMI-alternative shape indices: adult cut-points, so nil for a KNOWN
// child, like `bmiCategory`. Twin: web `web/src/lib/analytics.ts` ↔ Android `ui/Analytics.kt`
// whtrCategory/whrCategory/briCategory — keep thresholds in sync.

func whtrCategory(_ whtr: Double, _ ageYears: Int? = nil) -> String? {
    if let ageYears, ageYears < ADULT_BMI_MIN_AGE { return nil }
    if whtr < 0.4 { return "Lean" }
    if whtr < 0.5 { return "Healthy" }
    if whtr < 0.6 { return "Increased risk" }
    return "High risk"
}

func whrCategory(_ whr: Double, _ sex: String?, _ ageYears: Int? = nil) -> String? {
    if let ageYears, ageYears < ADULT_BMI_MIN_AGE { return nil }
    let cutoff = sex == "female" ? 0.85 : 0.9
    if whr < cutoff { return "Healthy" }
    if whr < cutoff + 0.1 { return "Abdominal obesity" }
    return "High risk"
}

func briCategory(_ bri: Double, _ ageYears: Int? = nil) -> String? {
    if let ageYears, ageYears < ADULT_BMI_MIN_AGE { return nil }
    if bri < 3.41 { return "Very lean" }
    if bri < 5.46 { return "Healthy" }
    if bri < 6.91 { return "Elevated" }
    return "High"
}

private func categoryColor(_ cat: String) -> Color {
    switch cat {
    case "Healthy", "Healthy weight", "Lean", "Very lean", "Normal": return Color.brandPrimary
    case "High", "High risk", "Obese": return Color.brandDestructive
    default: return Color.brandMutedFg
    }
}

/// BMI + its body-shape alternatives, derived from the person's latest readings — the
/// iOS twin of the web `BodyComposition` component. BMI misses central adiposity;
/// waist/hip circumference indices capture it: waist-to-height (healthy < 0.5),
/// waist-to-hip (sex-specific cutoffs), and Body Roundness Index (visceral-fat estimate).
/// Formula twins live in `Metrics.swift`; category bands above.
struct BodyCompositionCard: View {
    let readings: [MeasurementOut]
    let sex: String?
    /// Same age source as the analytics panel (`memberAgeYears`): adult bands only.
    var ageYears: Int? = nil
    var onOpenGrowth: (() -> Void)? = nil

    private struct Tile {
        let label: String
        let value: Double
        /// Nil = a known child: BMI gets the Growth note, the shape figures one line below.
        let cat: String?
    }

    private func latest(_ m: String) -> MeasurementOut? {
        latestMeasurementForComputation(readings.filter { $0.metric_type == m })
    }

    private func cm(_ r: MeasurementOut?) -> Double? {
        r.flatMap { metricValueOrNull($0.metric_type,$0.value,$0.unit,"cm") }
    }

    var body: some View {
        let weightKg = latest("weight").flatMap { metricValueOrNull("weight",$0.value,$0.unit,"kg") }
        // TWIN: web BodyComposition.tsx / Android Analytics.kt. Missing inputs are not
        // exclusions; unrelated measurements cannot create an unavailable body card.
        let exclusionNote = measurementExclusionNote(readings.filter { ["weight", "height", "waist", "hip"].contains($0.metric_type) })
        let heightCm = cm(latest("height"))
        let waistCm = cm(latest("waist"))
        let hipCm = cm(latest("hip"))

        let bmi = (weightKg != nil && heightCm != nil) ? computeBmi(weightKg!, heightCm!) : nil
        let whtr = (waistCm != nil && heightCm != nil) ? computeWhtr(waistCm!, heightCm!) : nil
        let whr = (waistCm != nil && hipCm != nil) ? computeWhr(waistCm!, hipCm!) : nil
        let bri = (waistCm != nil && heightCm != nil) ? computeBri(waistCm!, heightCm!) : nil

        let tiles: [Tile] = {
            var t: [Tile] = []
            if let bmi { t.append(Tile(label: "BMI", value: bmi, cat: bmiCategory(bmi, ageYears))) }
            if let whtr { t.append(Tile(label: "Waist-to-height", value: whtr, cat: whtrCategory(whtr, ageYears))) }
            if let whr { t.append(Tile(label: "Waist-to-hip", value: whr, cat: whrCategory(whr, sex, ageYears))) }
            if let bri { t.append(Tile(label: "Body roundness", value: bri, cat: briCategory(bri, ageYears))) }
            return t
        }()

        if !tiles.isEmpty {
            SectionCard("Body composition") {
                if let exclusionNote { MutedText(exclusionNote) }
                MutedText("Estimated from latest weight, height & waist")
                LazyVGrid(
                    columns: [GridItem(.adaptive(minimum: 120), spacing: 8, alignment: .topLeading)],
                    alignment: .leading,
                    spacing: 8
                ) {
                    ForEach(tiles.indices, id: \.self) { i in
                        let t = tiles[i]
                        VStack(alignment: .leading, spacing: 0) {
                            Text(n(t.value, t.label == "BMI" || t.label == "Body roundness" ? 1 : 2))
                                .font(.title3.weight(.medium))
                                .fontDesign(.serif)
                                .lineLimit(1)
                            MutedText(t.label)
                            if let cat = t.cat {
                                Text(cat)
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(categoryColor(cat))
                            } else if t.label == "BMI" {
                                BmiChildNote(onOpenGrowth: onOpenGrowth)
                            }
                        }
                        .padding(.vertical, 2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                if tiles.contains(where: { $0.label != "BMI" && $0.cat == nil }) { MutedText(SHAPE_CHILD_NOTE) }
                if whtr == nil || whr == nil {
                    MutedText("Log waist" + (whr == nil ? " and hip" : "") + " circumference for waist-based indices.")
                }
            }
        } else if let exclusionNote {
            SectionCard("Body composition") { MutedText("Body composition unavailable"); MutedText(exclusionNote) }
        }
    }
}

// --- file-local Kotlin-stdlib / java.time parity helpers ---------------------------

/// Kotlin `.average()`.
private func average(_ xs: [Double]) -> Double { xs.reduce(0, +) / Double(xs.count) }

/// Kotlin `maxByOrNull { it.second }` parity (keeps the FIRST maximum on ties).
private func maxBySecond(_ days: [(String, Double)]) -> (String, Double)? {
    guard var best = days.first else { return nil }
    for d in days.dropFirst() where d.1 > best.1 { best = d }
    return best
}

/// Kotlin `sortedBy` is stable; Swift's `sorted` isn't guaranteed — key + original index.
private func stableSortedBy<T>(_ xs: [T], _ key: (T) -> Int64) -> [T] {
    xs.enumerated()
        .sorted { (key($0.element), $0.offset) < (key($1.element), $1.offset) }
        .map { $0.element }
}

/// Java `Math.round` / Kotlin `roundToInt` parity (half-up).
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

/// Epoch ms → "YYYY-MM-DD" in the device zone (java `Instant.atZone(systemDefault).toLocalDate()`).
private func localDayString(_ ms: Int64) -> String {
    let c = gregorianCalendar.dateComponents([.year, .month, .day], from: Date(timeIntervalSince1970: Double(ms) / 1000.0))
    return String(format: "%04d-%02d-%02d", c.year ?? 1970, c.month ?? 1, c.day ?? 1)
}

/// Epoch ms → hour-of-day (0–23) in the device zone.
private func localHour(_ ms: Int64) -> Int {
    gregorianCalendar.component(.hour, from: Date(timeIntervalSince1970: Double(ms) / 1000.0))
}

/// Epoch ms → weekday index Mon=0..Sun=6 in the device zone (Kotlin `(dayOfWeek.value + 6) % 7`).
private func localDowMon0(_ ms: Int64) -> Int {
    // Foundation weekday: 1=Sun..7=Sat → Mon=0..Sun=6.
    let wd = gregorianCalendar.component(.weekday, from: Date(timeIntervalSince1970: Double(ms) / 1000.0))
    return (wd + 5) % 7
}

private let gregorianCalendar: Calendar = {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = TimeZone.current
    return cal
}()

/// Compose `Color(0xAARRGGBB)` literal parity.
private func composeColor(_ argb: UInt32) -> Color {
    Color(
        .sRGB,
        red: Double((argb >> 16) & 0xFF) / 255.0,
        green: Double((argb >> 8) & 0xFF) / 255.0,
        blue: Double(argb & 0xFF) / 255.0,
        opacity: Double((argb >> 24) & 0xFF) / 255.0
    )
}

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}

/// Fetched episode factors; custom scales have separate day maps. TWIN: Android Analytics.kt.
func measurementDailyFactors(_ rows: [MeasurementOut]) -> [(String,[String:Double])] {
    let checked=rows.compactMap { measurementForComputation($0) }
    var keys:[String]=[]; var groups:[String:[MeasurementOut]]=[:]
    for row in checked { let key=measurementComputationKey(row); if groups[key] == nil { keys.append(key) }; groups[key,default:[]].append(row) }
    return keys.map { key in
        let series=groups[key]!, first=series[0]
        let label=seriesLabel(seriesKey(first)) + (first.metric_type == "other" ? " (\(first.unit ?? ""))" : "")
        return (label,dailySeriesMap(series,isCumulativeMetric(first.metric_type,first.custom_metric)))
    }
}
