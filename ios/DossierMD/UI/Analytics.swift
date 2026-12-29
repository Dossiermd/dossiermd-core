import SwiftUI

// Port of android ui/Analytics.kt — keep in lockstep (see ios/PORTING.md).

// Per-metric analytics shown below the chart, rendered only from the server's complete window summary.
// Twin of web lib/analytics.ts + components/MetricAnalyticsPanel.tsx, Android ui/Analytics.kt — keep the
// definitions in sync. (Glucose has its own richer GlucoseAnalyticsCard, rendered separately.)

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

/// The one line a `sparse` panel shows where the statistics would be.
/// Twin: android `sparseStatsHint`.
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
        typicalMin: inliers.first!, typicalMax: inliers.last!
    )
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

/// Part-of-day bars from the summary's per-hour means, weighted by each hour's count: an hour holding
/// 288 CGM readings must not count the same as one holding 1. TWIN: web/Android `partOfDayFromSummary`.
func partOfDayFromSummary(_ byHour: [HourStat]) -> [Bucket] {
    var sums = [Double](repeating: 0, count: 4)
    var counts = [Int](repeating: 0, count: 4)
    for h in byHour {
        let b = min(3, h.hour / 6)
        sums[b] += h.mean * Double(h.n)
        counts[b] += h.n
    }
    return PART_OF_DAY.enumerated().map { i, l in
        Bucket(label: l, mean: counts[i] > 0 ? sums[i] / Double(counts[i]) : 0.0, count: counts[i])
    }
}

/// Weekday bars (Mon→Sun) from the summary, whose `weekday` 0 is Monday. TWIN: web/Android `weekdayFromSummary`.
func weekdayFromSummary(_ byWeekday: [WeekdayStat]) -> [Bucket] {
    WEEKDAYS.enumerated().map { i, l in
        let day = byWeekday.first { $0.weekday == i }
        return Bucket(label: l, mean: day?.mean ?? 0.0, count: day?.n ?? 0)
    }
}

private func n(_ v: Double, _ dp: Int = 1) -> String {
    v == Double(Int64(v)) ? String(Int64(v)) : String(format: "%.\(dp)f", v)
}

/// A figure the summary may not carry.
private func figure(_ v: Double?, _ dp: Int = 1) -> String { v.map { n($0, dp) } ?? "—" }

private func unitSuffix(_ unit: String?) -> String { (unit?.isEmpty ?? true) ? "" : " \(unit!)" }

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

/// The panel's count line: readings, or logged days for a cumulative metric. TWIN: web
/// MetricAnalyticsPanel, Android `analyticsCountLine`.
func analyticsCountLine(_ s: SeriesSummaryOut, _ cumulative: Bool) -> String {
    let count = cumulative ? s.daily_totals?.days_logged ?? 0 : s.n
    return "\(count) \(cumulative ? "day" : "reading")\(count == 1 ? "" : "s")"
}

/// Says that one typo (260 kg among 82s) is dragging the plain average, or nil. Full tier,
/// single-value series only. TWIN: web MetricAnalyticsPanel `extremeNote`, Android `extremeAverageNote`.
func extremeAverageNote(_ s: SeriesSummaryOut, _ unit: String?) -> String? {
    guard let median = s.median, let p25 = s.p25, let p75 = s.p75, let mean = s.mean, let lowest = s.min, let highest = s.max,
          let fences = fencesFromQuartiles(p25, p75, median), highest > fences.high || lowest < fences.low else { return nil }
    return "Extreme readings pull this average \(mean < median ? "down" : "up"). " +
        "The median, \(n(median))\(unitSuffix(unit)), is a steadier guide."
}

/// TWIN: web/Android, the same words on the panel and the glucose card.
func summaryExclusionNote(_ s: SeriesSummaryOut) -> String? {
    s.excluded_unconvertible > 0 ? "\(s.excluded_unconvertible) excluded from calculations — Unit needs review." : nil
}

/// What the panel would say, before any of it is drawn.
enum PanelContent: Equatable {
    /// One reading or none: the headline and chart already say everything true.
    case nothing
    case message([String])
    case figures(SeriesSummaryOut)
}

/// Decides what a delivered summary can support. The server's `analytics_tier` gates the figures; no
/// summary, or one that cannot be shown in `displayUnit`, says so instead of a figure worked out on the
/// phone. TWIN: web MetricAnalyticsPanel, Android `analyticsPanelContent`.
func analyticsPanelContent(_ state: SummaryState, _ displayUnit: String?) -> PanelContent {
    let delivered: SeriesSummaryOut
    switch state {
    case .ready(let summary): delivered = summary
    case .unavailable(let message): return .message([message])
    case .unsupported(let message): return .message([message])
    }
    guard let s = displayUnit == nil ? delivered : summaryForDisplay(delivered, displayUnit!) else {
        return .message([SUMMARY_UNAVAILABLE])
    }
    if s.n == 0 || s.unavailable_reason != nil {
        if s.excluded_unconvertible == 0 && s.unavailable_reason == nil { return .nothing }
        return .message([SUMMARY_UNAVAILABLE] + [summaryExclusionNote(s)].compactMap { $0 })
    }
    if s.analytics_tier == "hidden" { return summaryExclusionNote(s).map { .message([$0]) } ?? .nothing }
    return .figures(s)
}

/// Below-the-chart analytics for a metric, rendered ONLY from the complete server summary for the exact
/// window on screen. Every figure, share, distribution, pattern and trend is the response's; nothing is
/// worked out from the chart's points, which may be thinned or bucketed. Bands and shares use the
/// response's server-resolved range, so an edge the server could not resolve gives no share at all.
/// TWIN: web MetricAnalyticsPanel, Android MetricAnalyticsPanel.
struct MetricAnalyticsPanel: View {
    /// The scope-validated canonical summary (`summaryForScope`).
    let summaryState: SummaryState
    let metric: String
    let customMetric: String?
    /// The unit the account reads this metric in; a custom series' own unit.
    let unit: String?
    let cumulative: Bool
    // Optional — enable the population-percentile block. Only shown for metrics with a
    // reference table AND a known age + sex. TWIN: web MetricAnalyticsPanel.
    var sex: String? = nil
    var ageYears: Int? = nil
    /// Opens the person's Growth screen, when reachable: a known child's BMI note links there
    /// instead of an adult category. TWIN: web `growthHref`, Android `onOpenGrowth`.
    var onOpenGrowth: (() -> Void)? = nil
    /// `minorIfRead`: unless false, no adult category, "Below 130/80" share or adult percentile. TWIN: Android.
    var minor: Bool? = false
    /// Reads the summary again, offered when it could not be read.
    var onRetry: (() -> Void)? = nil

    var body: some View {
        switch analyticsPanelContent(summaryState, unit) {
        case .nothing: EmptyView()
        case .message(let lines):
            VStack(alignment: .leading, spacing: 2) {
                ForEach(lines, id: \.self) { MutedText($0) }
                if case .unavailable = summaryState, let onRetry { SummaryRetryButton(onRetry: onRetry) }
            }
        case .figures(let s): figures(s)
        }
    }

    @ViewBuilder
    private func figures(_ s: SeriesSummaryOut) -> some View {
        let sparse = s.analytics_tier != "full"
        let band = drawableBand(s.resolved_range)
        // Every BP trend / "more statistics" figure is computed over the systolic value — say so.
        let isBp = metric == "blood_pressure"
        SectionCard("Analytics") {
            MutedText(analyticsCountLine(s, cumulative))
            if let note = summaryExclusionNote(s) { MutedText(note) }

            // Lead with the plain-language interpretation (category / % in range …).
            MetricInsights(metric: metric, summary: s, unit: unit, sparse: sparse, minor: minor, onOpenGrowth: onOpenGrowth)

            keyFigures(s, sparse: sparse)

            if !sparse, !cumulative, let trend = s.trend {
                // Coloured by whether the move is in the metric's GOOD direction.
                let dir = abs(trend.delta) < 1e-9 ? "steady" : (trend.delta > 0 ? "up" : "down")
                TrendPillRow(dir: dir, tone: trendTone(metricGoodDirection(metric, customMetric), dir),
                             value: "\(n(abs(trend.delta)))\(unitSuffix(unit))",
                             label: isBp ? "Recent trend (systolic)" : "Recent trend")
            }

            if sparse {
                // A sparse window stops at its key figures: a share, median or distribution of 2–4
                // readings is noise. Say what unlocks the rest instead.
                MutedText(sparseStatsHint(cumulative))
            } else {
                // Blood pressure is judged against BOTH bands — a reading is out if either value is —
                // and the caption names them, so the share can't be read as systolic-only.
                if let shares = s.percentages {
                    RangeBar(shares: shares, title: summaryMethodLabel(s.range_method) ?? SUMMARY_SHARE_OF_READINGS,
                             caption: isBp ? bpRangeCaption(band.low, band.high, band.value2Low, band.value2High, unit) : nil)
                }
                if !cumulative { moreStatistics(s, isBp: isBp) }
                ExpandSection("Distribution & patterns") { patterns(s, band: band, isBp: isBp) }
            }
        }
    }

    /// A few key figures, large; the rest lives under "More statistics".
    @ViewBuilder
    private func keyFigures(_ s: SeriesSummaryOut, sparse: Bool) -> some View {
        let u = unitSuffix(unit)
        if cumulative {
            if let daily = s.daily_totals {
                StatTiles(tiles: [
                    ("Daily average", n(daily.mean, 0) + u),
                    ("Best day", n(daily.max, 0) + u),
                    ("Total", n(daily.total, 0) + u),
                    ("Days logged", String(daily.days_logged)),
                ])
            }
        } else if metric == "blood_pressure" {
            // Wider, two-line tiles so "118/72–132/88 mmHg" is never clipped.
            StatTiles(tiles: bpKeyFigureTiles(s, unit), minTileWidth: 160, valueLineLimit: 2)
        } else {
            StatTiles(tiles: [
                ("Latest", s.latest.map { n($0.value) + u } ?? "—"),
                ("Average", s.mean.map { n($0) + u } ?? "—"),
                ("Range", "\(figure(s.min))–\(figure(s.max))\(u)"),
            ])
            if !sparse, let note = extremeAverageNote(s, unit) { MutedText(note) }
        }
    }

    /// Progressive disclosure: the statistician's detail, hidden until asked for. For blood
    /// pressure these are systolic, and the labels say so.
    private func moreStatistics(_ s: SeriesSummaryOut, isBp: Bool) -> some View {
        let u = unitSuffix(unit)
        let sfx = isBp ? " (systolic)" : ""
        var tiles: [(String, String)] = [
            ("Median\(sfx)", figure(s.median) + u),
            ("Middle 50%\(sfx)", "\(figure(s.p25))–\(figure(s.p75))\(u)"),
            ("Spread (SD)\(sfx)", "±\(figure(s.sd))\(u)"),
        ]
        if let sd = s.sd, let mean = s.mean, mean != 0, !isIntervalScale(metric, s.unit) {
            tiles.append(("Consistency (CV)\(sfx)", "\(n(sd / abs(mean) * 100, 0))%"))
        }
        tiles.append(("Readings", String(s.n)))
        return ExpandSection("More statistics") { StatTiles(tiles: tiles) }
    }

    /// Progressive disclosure: distribution, timing patterns, population context.
    @ViewBuilder
    private func patterns(_ s: SeriesSummaryOut, band: DrawableBand, isBp: Bool) -> some View {
        if isBp, let v2 = s.value2 {
            // Paired: each half gets its own titled chart; the diastolic one shades its own band.
            HistogramView(bins: s.histogram, total: s.n, low: band.low, high: band.high, unit: unit, title: "Systolic distribution")
            HistogramView(bins: v2.histogram, total: v2.n, low: band.value2Low, high: band.value2High, unit: unit, title: "Diastolic distribution")
            PatternBars(title: "Systolic by time of day", buckets: partOfDayFromSummary(s.by_hour))
            PatternBars(title: "Diastolic by time of day", buckets: partOfDayFromSummary(v2.by_hour))
            PatternBars(title: "Systolic by weekday", buckets: weekdayFromSummary(s.by_weekday))
            PatternBars(title: "Diastolic by weekday", buckets: weekdayFromSummary(v2.by_weekday))
        } else if cumulative {
            HistogramView(bins: s.daily_totals?.histogram ?? [], total: s.daily_totals?.days_logged ?? 0,
                          low: band.low, high: band.high, unit: unit, noun: "days")
            PatternBars(title: "Average by weekday", buckets: weekdayFromSummary(s.daily_totals?.by_weekday ?? []))
        } else {
            HistogramView(bins: s.histogram, total: s.n, low: band.low, high: band.high, unit: unit)
            PatternBars(title: "By time of day", buckets: partOfDayFromSummary(s.by_hour))
            PatternBars(title: "By weekday", buckets: weekdayFromSummary(s.by_weekday))
        }
        // The reference tables are adults' (18 and over).
        if !cumulative, minor == false {
            PercentileInsight(metric: metric, summary: s, sex: sex, ageYears: ageYears)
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
    let summary: SeriesSummaryOut
    let sex: String?
    let ageYears: Int?

    var body: some View {
        if let sex, let ageYears {
            let rows: [(PctMetricDef, Double, Int)] = percentileDefsFor(metric).compactMap { def in
                guard let typical = def.component == "value2" ? summary.value2?.median : summary.median,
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

/// Horizontal stacked bar: the server's below / within / above shares of the resolved range. `title` is
/// the response's own share method; `caption` names the bands when there are two (blood pressure).
private struct RangeBar: View {
    let shares: RangePercentagesOut
    let title: String
    var caption: String? = nil

    var body: some View {
        let below = Int(mathRound(shares.below)), within = Int(mathRound(shares.within)), above = Int(mathRound(shares.above))
        let belowColor = composeColor(0xFF38BDF8)
        let withinColor = composeColor(0xFF10B981)
        let aboveColor = composeColor(0xFFFBBF24)
        VStack(alignment: .leading, spacing: 2) {
            MutedText(title)
            GeometryReader { geo in
                HStack(spacing: 0) {
                    if below > 0 {
                        Rectangle().fill(belowColor)
                            .frame(width: geo.size.width * CGFloat(below) / 100)
                    }
                    if within > 0 {
                        Rectangle().fill(withinColor)
                            .frame(width: geo.size.width * CGFloat(within) / 100)
                    }
                    if above > 0 {
                        Rectangle().fill(aboveColor)
                            .frame(maxWidth: .infinity)
                    }
                }
            }
            .frame(height: 12)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .accessibilityHidden(true) // percentages read out in the text below
            MutedText("Below \(below)% · In range \(within)% · Above \(above)%")
            if let caption {
                MutedText(caption)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 4)
    }
}

/// The server's value histogram over every reading, with the reference band highlighted. `title` names the series
/// when a panel draws more than one ("Systolic distribution"), in the accessibility label too.
private struct HistogramView: View {
    let bins: [HistogramBin]
    let total: Int
    let low: Double?
    let high: Double?
    let unit: String?
    var title: String = "Distribution"
    var noun: String = "readings"

    var body: some View {
        if bins.count >= 2 {
            let maxCount = Swift.max(bins.map { $0.count }.max() ?? 1, 1)
            let peak: HistogramBin = {
                var p = bins.first!
                for b in bins.dropFirst() where b.count > p.count { p = b }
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
                        let h = size.height * CGFloat(bin.count) / CGFloat(maxCount)
                        let inBand = (low == nil || bin.hi >= low!) && (high == nil || bin.lo <= high!)
                        let color: Color = !hasBand ? outColor
                            : (inBand ? inBandColor : Color.brandPrimary.opacity(0.3))
                        let rect = CGRect(x: CGFloat(i) * (bw + gap), y: size.height - h, width: bw, height: h)
                        ctx.fill(Path(rect), with: .color(color))
                    }
                }
                .frame(height: 72)
                .accessibilityLabel(
                    "\(title) of \(total) \(noun) from \(n(bins.first!.lo, 0)) to " +
                        "\(n(bins.last!.hi, 0))\(unitSuffix)" +
                        ", most often around \(n(peak.lo, 0))–\(n(peak.hi, 0))"
                )
                HStack {
                    MutedText(n(bins.first!.lo, 0))
                    Spacer()
                    MutedText("Value\(unitSuffix) · taller = more often")
                    Spacer()
                    MutedText(n(bins.last!.hi, 0))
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
    let grouped = Dictionary(grouping: series) { accountDay($0.measured_at) }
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

private struct MetricInsights: View {
    let metric: String
    let summary: SeriesSummaryOut
    let unit: String?
    let sparse: Bool
    let minor: Bool?
    let onOpenGrowth: (() -> Void)?

    var body: some View {
        let tiles = metricInsightTiles(metric, summary, unit, sparse, minor != false)
        if !tiles.isEmpty {
            StatTiles(
                tiles: tiles,
                // "182/110 mmHg" needs the room its key figures get.
                minTileWidth: metric == "blood_pressure" ? 160 : 104,
                valueLineLimit: metric == "blood_pressure" ? 2 : 1
            )
        }
        // A known child's BMI: the Growth note stands where the adult category would be.
        if metric == "bmi", summary.latest != nil, minor == true {
            BmiChildNote(onOpenGrowth: onOpenGrowth)
        }
    }
}

/// The paired Latest / Range tiles ("120/80 mmHg", "118/72–132/88 mmHg"); the average is the
/// "Average BP" insight above them. Both halves of Latest are one reading's; the extremes are each
/// component's own. TWIN: web MetricAnalyticsPanel, Android `bpKeyFigureTiles`.
func bpKeyFigureTiles(_ s: SeriesSummaryOut, _ unit: String?) -> [(String, String)] {
    let u = unitSuffix(unit)
    return [
        ("Latest", s.latest.map { "\(n($0.value))/\(figure($0.value2))\(u)" } ?? "—"),
        ("Range", "\(figure(s.min))/\(figure(s.value2?.min))–\(figure(s.max))/\(figure(s.value2?.max))\(u)"),
    ]
}

/// The plain-language insight block's tiles (label, value), from the summary only; empty renders
/// nothing. A `sparse` window keeps the categories, extremes and ratios but drops every share of
/// readings. No tile compares readings with a FIXED band: a share is the server's own, of the range it
/// resolved for this person. BP's stage line is a recorded exception (tracked as an issue).
/// TWIN: web MetricAnalyticsPanel `Insights`, Android `metricInsightTiles`.
func metricInsightTiles(
    _ metric: String,
    _ s: SeriesSummaryOut,
    _ unit: String?,
    _ sparse: Bool,
    // The BMI bands and blood pressure stages are adults': a minor gets no "Category" or "Below 130/80".
    _ minor: Bool = false
) -> [(String, String)] {
    let u = unitSuffix(unit)
    let within = sparse ? nil : s.percentages.map { Int(mathRound($0.within)) }
    let band = drawableBand(s.resolved_range)
    switch metric {
    case "blood_pressure":
        // Whole mmHg, rounded half-up: a truncated 119.5 would read "119/79 Normal" for a mean of 120.
        guard let sys = s.mean.map({ Int(mathRound($0)) }) else { return [] }
        let dia = s.value2.map { Int(mathRound($0.mean)) }
        var t = [("Average BP", "\(sys)/\(dia.map { String($0) } ?? "—")\(u)")]
        // The category needs the server's own window-mean verdict (enough paired readings), and the
        // server sends no share below the stages for someone under 18.
        guard !minor, let stages = s.bp_below_stage1 else { return t }
        if let dia, s.verdicts.contains(where: { $0.basis == "window_mean" }) { t.append(("Category", bpCategory(sys, dia))) }
        if !sparse, let below = stages.percentage { t.append(("Below 130/80", "\(Int(mathRound(below)))%")) }
        return t
    case "heart_rate":
        return [
            ("Lowest", "\(figure(s.min, 0))\(u)"),
            ("Peak", "\(figure(s.max, 0))\(u)"),
        ]
    case "weight":
        guard let first = s.first, let last = s.last else { return [] }
        let change = last - first
        return [
            ("Net change", "\(change >= 0 ? "+" : "")\(n(change))\(u)"),
            ("Lowest", "\(figure(s.min))\(u)"),
        ]
    case "bmi":
        guard let latest = s.latest?.value else { return [] }
        guard let cat = bmiCategory(latest, minor) else { return [("Latest BMI", n(latest))] }
        return [("Latest BMI", n(latest)), ("Category", cat)]
    case "temperature":
        return [("Highest", "\(figure(s.max))\(u)")]
    case "oxygen_saturation":
        return [("Lowest SpO₂", "\(figure(s.min))%")]
    case "peak_flow":
        // Asthma action-plan zones are % of PERSONAL BEST over this window (no population
        // "normal" exists for peak flow).
        guard let best = s.max, best > 0, let latest = s.latest?.value else { return [] }
        let pct = Int(mathRound((latest / best) * 100))
        let zone = pct >= 80 ? "Green zone" : (pct >= 50 ? "Yellow zone" : "Red zone")
        return [
            ("Best (this window)", "\(n(best, 0))\(u)"),
            ("Latest vs best", "\(pct)%"),
            ("Zone", zone),
        ]
    case "inr":
        // Time in the server-resolved therapeutic range, by the response's own method.
        var t: [(String, String)] = []
        if let within, let low = band.low, let high = band.high { t.append(("In range (\(fmtBand(low, high)))", "\(within)%")) }
        if let latest = s.latest?.value { t.append(("Latest INR", n(latest, 2))) }
        return t
    default:
        // Custom metrics + presets without a bespoke block: the server's share of the person's own range.
        guard let within, let low = band.low, let high = band.high else { return [] }
        return [("Within your range (\(fmtBand(low, high)))", "\(within)%")]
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
func bmiCategory(_ bmi: Double, _ minor: Bool = false) -> String? {
    if minor { return nil }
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

func whtrCategory(_ whtr: Double, _ minor: Bool = false) -> String? {
    if minor { return nil }
    if whtr < 0.4 { return "Lean" }
    if whtr < 0.5 { return "Healthy" }
    if whtr < 0.6 { return "Increased risk" }
    return "High risk"
}

func whrCategory(_ whr: Double, _ sex: String?, _ minor: Bool = false) -> String? {
    if minor { return nil }
    let cutoff = sex == "female" ? 0.85 : 0.9
    if whr < cutoff { return "Healthy" }
    if whr < cutoff + 0.1 { return "Abdominal obesity" }
    return "High risk"
}

func briCategory(_ bri: Double, _ minor: Bool = false) -> String? {
    if minor { return nil }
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
    /// `minorIfRead`: every category here is an adult's, so none unless false.
    var minor: Bool? = false
    var onOpenGrowth: (() -> Void)? = nil

    private struct Tile {
        let label: String
        let value: Double
        /// Nil = no adult category. A known child's BMI gets the Growth note, the shape figures one line below.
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
            if let bmi { t.append(Tile(label: "BMI", value: bmi, cat: bmiCategory(bmi, minor != false))) }
            if let whtr { t.append(Tile(label: "Waist-to-height", value: whtr, cat: whtrCategory(whtr, minor != false))) }
            if let whr { t.append(Tile(label: "Waist-to-hip", value: whr, cat: whrCategory(whr, sex, minor != false))) }
            if let bri { t.append(Tile(label: "Body roundness", value: bri, cat: briCategory(bri, minor != false))) }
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
                            } else if t.label == "BMI", minor == true {
                                BmiChildNote(onOpenGrowth: onOpenGrowth)
                            }
                        }
                        .padding(.vertical, 2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                if minor == true, tiles.contains(where: { $0.label != "BMI" }) { MutedText(SHAPE_CHILD_NOTE) }
                if minor != true, whtr == nil || whr == nil {
                    MutedText(waistCm == nil
                        ? "Log waist" + (hipCm == nil ? " and hip" : "") + " circumference for waist-based indices."
                        : hipCm == nil ? "Log hip circumference for waist-to-hip ratio." : "Log height for waist-to-height ratio.")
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

/// Java `Math.round` / Kotlin `roundToInt` parity (half-up).
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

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
