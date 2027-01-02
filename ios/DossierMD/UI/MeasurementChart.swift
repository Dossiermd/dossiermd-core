import SwiftUI

// Port of the SHARED chart pieces of android ui/PersonScreen.kt (`MeasurementChart` + its
// time/window/trend helpers) plus the shared measurement display helpers from ui/Screens.kt
// (`prettyMetric` / `appLabel` / `MeasurementOut.display` / `dateOf`). The draw math is
// ported verbatim; Compose Canvas → SwiftUI Canvas per PORTING.md.

private let CHART_DAY: Int64 = 86_400_000
private let CHART_PRESETS: [(String, Int64)] = [
    ("7d", 7), ("14d", 14), ("30d", 30), ("90d", 90), ("1y", 365),
]

// Axis gutters: a left strip for value (Y) labels, a bottom strip for date (X) labels; the
// extra left/bottom room fits the rotated Y-axis title + the X-axis title.
private let CHART_LEFT_PAD: CGFloat = 46
private let CHART_BOTTOM_PAD: CGFloat = 30
private let CHART_TOP_PAD: CGFloat = 4
private let CHART_LABEL_SIZE: CGFloat = 10
// Regimen lane strip, drawn in extra bottom gutter. Twin of the Android dp values.
private let LANE_H: CGFloat = 22
private let LANE_GAP: CGFloat = 6

// MARK: - Time helpers

/// Parse a reading's `measured_at` (ISO instant / offset, or date-only) to epoch ms.
func measuredMillis(_ iso: String) -> Int64 {
    if let ms = isoMillis(iso) { return ms }
    let day = iso.components(separatedBy: "T").first ?? iso
    if let d = utcDay(day) {
        return Int64(d.timeIntervalSince1970 * 1000)
    }
    return 0
}

private let utcChartCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

/// "YYYY-MM-DD" → UTC-midnight Date (nil when invalid).
private func utcDay(_ d: String) -> Date? {
    let parts = d.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let dd = Int(parts[2])
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = dd
    return utcChartCalendar.date(from: comps)
}

/// Midnight of an ISO date in `zone`, from its UTC-midnight Date.
private func startOfDay(_ utc: Date, in zone: TimeZone) -> Date? {
    var zoned = utcChartCalendar
    zoned.timeZone = zone
    return zoned.date(from: utcChartCalendar.dateComponents([.year, .month, .day], from: utc))
}

/// Epoch ms at the start of an ISO date in `zone`, UTC by default (0 when invalid).
func dateStartMillis(_ d: String, in zone: TimeZone = TimeZone(secondsFromGMT: 0)!) -> Int64 {
    guard let day = utcDay(d), let date = startOfDay(day, in: zone) else { return 0 }
    return Int64(date.timeIntervalSince1970 * 1000)
}

/// Epoch ms at the last instant of an ISO date in `zone`, UTC by default (0 when invalid).
func dateEndMillis(_ d: String, in zone: TimeZone = TimeZone(secondsFromGMT: 0)!) -> Int64 {
    guard let date = utcDay(d),
          let following = utcChartCalendar.date(byAdding: .day, value: 1, to: date),
          let next = startOfDay(following, in: zone)
    else { return 0 }
    return Int64(next.timeIntervalSince1970 * 1000) - 1
}

/// Epoch ms → the UTC "YYYY-MM-DD" containing it.
func millisDate(_ t: Int64, in zone: TimeZone = TimeZone(secondsFromGMT: 0)!) -> String {
    var calendar = utcChartCalendar
    calendar.timeZone = zone
    let c = calendar.dateComponents(
        [.year, .month, .day],
        from: Date(timeIntervalSince1970: Double(t) / 1000.0)
    )
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

// MARK: - Shared measurement helpers (Screens.kt twins)

/// One series identity per metric — custom metrics group by name (`other:<custom_metric>`).
func seriesKey(_ m: MeasurementOut) -> String {
    guard m.metric_type == "other", let custom = m.custom_metric, !custom.isEmpty else {
        return m.metric_type
    }
    // A legacy `other:hrv` reading belongs to the same series as a new first-class `hrv` one.
    // Twin: web `measurementSeriesKey` (lib/schedule.ts) ↔ Android `seriesKeyOf`.
    return promotedMetricFor(custom) ?? "other:\(custom)"
}

/// The ONE metric display name for the whole app — delegates to the shared helpers in
/// `UI/Metrics.swift` (twin: web `lib/schedule.ts`, Android `ui/Metrics.kt`) so a custom
/// series reads "Resting heart rate"/"HRV", not the raw `resting_heart_rate`/`hrv` sync key.
func prettyMetric(_ type: String, _ custom: String?) -> String {
    if type == "other", let custom, !custom.isEmpty { return customMetricLabel(custom) }
    return metricLabel(type)
}

/// Friendly names for the apps that commonly write to Health Connect / HealthKit — delegates
/// to the ONE shared map (`healthConnectAppLabel` in Health/HealthKitManager.swift), also
/// used for per-reading source_app provenance, so the sync and this UI never diverge.
func appLabel(_ pkg: String) -> String {
    healthConnectAppLabel(pkg)
}

extension MeasurementOut {
    /// "120/80 mmHg" / "154.3 lb" / "2.5" — the ONE way a reading is shown (tiles, rows, the chart,
    /// the widget). TWIN: web `formatReading` (lib/schedule.ts) ↔ Android `MeasurementOut.display()`
    /// (ui/Screens.kt), on the shared vectors tests/fixtures/measurement_reading_format_v1.json.
    /// Display only: the value itself, and what an edit dialog prefills (`formatDecimalInput`),
    /// stay at full precision. Only blood pressure is paired (web `metricIsPaired`); a missing unit
    /// falls back to the metric's canonical one.
    func display() -> String {
        let u = unit ?? metricDefinition(metric_type)?.canonical_unit ?? ""
        let body: String
        if metric_type == "blood_pressure", let v2 = value2 {
            body = "\(fmtReadingValue(value))/\(fmtReadingValue(v2))"
        } else {
            body = fmtReadingValue(value)
        }
        return u.isEmpty ? body : "\(body) \(u)"
    }

    /// The reading exactly as stored — the data table's row, twin of web MeasurementsTablePage's
    /// `{m.value}{/value2}` cell beside its unit: the place a person checks what was entered, so it
    /// is never rounded. TWIN: Android `MeasurementOut.storedDisplay()`.
    func storedDisplay() -> String {
        let body = formatDecimalInput(value) + (value2.map { "/\(formatDecimalInput($0))" } ?? "")
        guard let unit, !unit.isEmpty else { return body }
        return "\(body) \(unit)"
    }
}

/// One reading figure: a whole number as is ("70", "8,210"), anything else to
/// exactly one decimal ("154.3", "100.0"), rounded on the double's EXACT binary value with ties
/// away from zero — JavaScript's `toFixed(1)`, which web `formatReading` uses. `String(format:)`
/// breaks an exact tie to even instead (1.25 → "1.2"; web says "1.3"). Thousands are grouped
/// (`groupThousands`). TWIN: Android
/// `fmtReadingValue` (ui/Screens.kt).
func fmtReadingValue(_ v: Double) -> String {
    guard v.isFinite else { return String(v) }
    if v.truncatingRemainder(dividingBy: 1.0) == 0.0 {
        return groupThousands(v.magnitude < 1e15 ? String(Int64(v)) : String(format: "%.0f", v))
    }
    let a = v.magnitude
    let whole = a.rounded(.down)
    let f = a - whole                        // exact: the fractional part of a double
    let p = f * 10                           // the nearest double to f·10
    let err = (-p).addingProduct(f, 10)      // f·10 − p, exact (fused multiply-add)
    let digit = p.rounded(.down)
    // Round up when the EXACT f·10 has a fractional part ≥ ½; p − digit − ½ is exact, and the
    // product error can only decide an exact zero there (a tie, or one hidden by rounding).
    let t = (p - digit) - 0.5
    let up = t > 0 || (t == 0 && err >= 0)
    let tenths = Int64(whole) * 10 + Int64(digit) + (up ? 1 : 0)
    return groupThousands((v < 0 ? "-" : "") + "\(tenths / 10).\(tenths % 10)")
}

/// Commas in a printed number's whole part: "464072" → "464,072". For display only, never an input's
/// text. TWIN: web `groupThousands` (lib/schedule.ts) ↔ Android `groupThousands`.
func groupThousands(_ number: String) -> String {
    let whole = number.prefix { $0 != "." }
    return whole.replacingOccurrences(of: "(?<=\\d)(?=(\\d{3})+$)", with: ",", options: .regularExpression)
        + number.dropFirst(whole.count)
}

/// A reference band as shown: "3.9–7.8", or a blood-pressure pair "90–120/60–80" when the second
/// band is given. Each end prints like a reading (`fmtReadingValue`), so a converted band reads
/// "70.3–140.5", never 70.27098. Text only — verdicts and the drawn band keep full precision.
/// TWIN: web `formatBand` (lib/schedule.ts) ↔ Android `fmtBand` (ui/Screens.kt), on
/// tests/fixtures/measurement_band_format_v1.json.
func fmtBand(_ low: Double, _ high: Double, _ low2: Double? = nil, _ high2: Double? = nil) -> String {
    var pair = ""
    if let low2, let high2 { pair = "/\(fmtReadingValue(low2))–\(fmtReadingValue(high2))" }
    return "\(fmtReadingValue(low))–\(fmtReadingValue(high))\(pair)"
}

/// The date part of an ISO timestamp ("" for nil).
func dateOf(_ iso: String?) -> String {
    iso?.components(separatedBy: "T").first ?? ""
}

// Twin: web/src/lib/utils.ts ↔ Android ui/PersonScreen.kt.
let DECIMAL_HINT = "Use a dot or comma for decimals. Don't use thousands separators."

// ECMAScript trim whitespace, identical to web String.trim() and the Kotlin twin.
let DECIMAL_WHITESPACE = CharacterSet(charactersIn:
    "\u{0009}\u{000A}\u{000B}\u{000C}\u{000D} \u{00A0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200A}\u{2028}\u{2029}\u{202F}\u{205F}\u{3000}\u{FEFF}")

/// Decimal entry only: one dot or comma, no grouping or exponents. Keep editing text intact.
func parseNumber(_ s: String) -> Double? {
    let text = s.trimmingCharacters(in: DECIMAL_WHITESPACE)
    guard text.range(of: #"^[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)\z"#,
                     options: .regularExpression) != nil,
          let value = Double(text.replacingOccurrences(of: ",", with: ".")), value.isFinite else { return nil }
    return value
}

/// Lossless, locale-independent edit text. Twin: web utils.ts ↔ Android PersonScreen.kt.
func formatDecimalInput(_ value: Double, keepDecimalZero: Bool = false) -> String {
    guard value.isFinite else { return "" }
    let parts = String(value.magnitude).lowercased().split(separator: "e")
    var coefficient = String(parts[0])
    if coefficient.hasSuffix(".0") { coefficient.removeLast(2) }
    let wholeCount = coefficient.firstIndex(of: ".").map { coefficient.distance(from: coefficient.startIndex, to: $0) }
        ?? coefficient.count
    let digits = coefficient.replacingOccurrences(of: ".", with: "")
    let point = wholeCount + (parts.count == 2 ? Int(parts[1])! : 0)
    var text: String
    if point <= 0 { text = "0." + String(repeating: "0", count: -point) + digits }
    else if point >= digits.count { text = digits + String(repeating: "0", count: point - digits.count) }
    else { text = String(digits.prefix(point)) + "." + String(digits.dropFirst(point)) }
    if keepDecimalZero && !text.contains(".") { text += ".0" }
    return (value.sign == .minus ? "-" : "") + text
}

/// The instant recorded for a picked date without a time: now when it is the account's today, else
/// noon of that day in the display zone. Twin: Android `measuredAtIso`.
func measuredAtIso(_ date: String, now: Date = Date()) -> String {
    date == isoDate(now, in: displayZone()) ? ISO8601DateFormatter().string(from: now) : civilNoonIso(date)
}

/// Trim a trailing ".0" for clean chart labels (also used by LabsScreen).
func trim(_ v: Double) -> String {
    v.truncatingRemainder(dividingBy: 1.0) == 0.0 ? String(Int(v)) : String(v)
}

/// Device-locale tick punctuation (↔ web chartAxis.formatTick ↔ Android ChartAxis.formatTick).
/// Scale bounds have three decimals; their midpoint can need four. Lab rounding never applies.
func chartTickText(_ value: Double, locale: Locale = .current) -> String {
    let f = NumberFormatter()
    f.locale = locale
    f.numberStyle = .decimal
    f.minimumFractionDigits = 0
    f.maximumFractionDigits = 4
    return f.string(from: NSNumber(value: value)) ?? trim(value)
}

/// The top of a day-bar axis: the next round number whose half is round too, since the axis prints both.
func dayBarsTop(_ highest: Double) -> Double {
    guard highest > 0 else { return 1 }
    let power = pow(10, floor(log10(highest)))
    let step = [1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8].first { $0 * power >= highest } ?? 10
    return step * power
}

/// Short date for the chart's X axis (e.g. "Jun 22").
func axisDate(_ millis: Int64, in zone: TimeZone? = nil, context baseContext: FormatContext = DateFormatPrefs.context) -> String {
    var context = baseContext
    if let zone { context.timezone = zone.identifier }
    return fmtShortDate(millis, context: context)
}

/// Direction of travel over the visible window — mean of the newer half vs the older
/// half (robust to a single outlier). Mirrors the web MeasurementsCard insight. Silent below
/// `sparseReadings`: at four points it printed "↑ 50%" while the analytics panel below said
/// patterns start at five. Never for a temperature, whose percentage depends on the unit.
func trendInsight(_ pts: [MeasurementOut]) -> String? {
    trendInsightValues(pts.map { $0.value }, pts.first?.metric_type, pts.first?.unit)
}

fileprivate func trendInsightValues(_ values: [Double], _ metric: String?, _ unit: String?) -> String? {
    if values.count < sparseReadings || isIntervalScale(metric ?? "", unit) { return nil }
    let mid = values.count / 2
    let older = values.prefix(mid).reduce(0, +) / Double(mid)
    let newer = values.dropFirst(mid).reduce(0, +) / Double(values.count - mid)
    if older == 0.0 { return nil }
    let pct = (newer - older) / abs(older) * 100
    if abs(pct) < 2 { return "steady →" }
    return pct > 0 ? "↑ \(Int(abs(pct)))%" : "↓ \(Int(abs(pct)))%"
}

// MARK: - The chart

/// One plotted point — the internal representation (raw readings, or one synthetic per-day
/// sum for cumulative metrics).
fileprivate struct ChartPt {
    let t: Int64
    let value: Double
    /// A paired metric's second value (BP diastolic) — nil otherwise, and on a cumulative day sum.
    let value2: Double?
    let unit: String?
    let metric_type: String
}

/// One rollup bucket's EXACT extremes, drawn as a shaded band behind the mean line. A
/// bucketed chart must always carry these: a bare mean line hides every excursion (a day
/// averaging 6.5 can have spent hours above 10), a mean plus the bucket's true min–max does
/// not. Twin: web MeasurementChart `bands` / Android `ChartBand`.
struct ChartBand: Equatable {
    let t: Int64
    let min: Double
    let max: Double
}

/// The window a caller actually FETCHED the chart's points over, epoch ms (`startMs` nil = an
/// unbounded "All" start). A sparse chart spans it instead of shrinking to its data — never the
/// selected range, which in a coverage fallback is wider than what was loaded.
/// Twin: web MeasurementChart `domain` / Android `domain`.
struct ChartDomain: Equatable {
    let startMs: Int64?
    let endMs: Int64
}

/// The chart's visible window ([winMin, winMax], what points are placed on) and the dates its axis
/// and caption name ([labelMin, labelMax] — narrower only by a sparse window's padding, so a padded
/// window never labels a day that hasn't happened yet). Twin: android `ChartWindow`.
struct ChartWindow: Equatable {
    let winMin: Int64
    let winMax: Int64
    let labelMin: Int64
    let labelMax: Int64

    init(_ winMin: Int64, _ winMax: Int64, labelMin: Int64? = nil, labelMax: Int64? = nil) {
        self.winMin = winMin
        self.winMax = winMax
        self.labelMin = labelMin ?? winMin
        self.labelMax = labelMax ?? winMax
    }

    /// Never zero — the pixel maths divides by it.
    var span: Int64 { (winMax - winMin) > 0 ? (winMax - winMin) : 1 }
}

/// The chart's visible time window: zoom > sparse domain > custom range > preset > all. Pure so
/// the rules are pinned without a UI test (SparseSeriesTests). Twin: android `chartWindow`.
///
/// A caller that passes the window it FETCHED as `domain` opts into the sparse rule:
/// below `sparseReadings` points the chart spans that window, padded 3 % each side so no reading
/// sits on an axis, instead of shrinking to the data — where one reading collapsed to a zero-width
/// window. Without a domain (Sleep, Labs, Nutrition, …) the window is exactly what it always was.
/// Neither edge ever cuts a reading the caller handed in: the window is
/// [min(startMs ?? first, first), max(endMs, last)] — the same rule as web MeasurementChart.
///
/// Outside a zoom, the right edge also REACHES `lastNoteMs` — the latest chart note the caller
/// fetched (`latestNoteWithin`) — so a note dated after the newest reading is still drawn. The
/// left edge never moves, and a nil `lastNoteMs` leaves every window exactly as it was.
/// Twin: android `chartWindow`, web MeasurementChart (`latestNoteMs`/`reach`).
func chartWindow(
    _ firstMs: Int64,
    _ lastMs: Int64,
    _ count: Int,
    _ sel: TimeRangeSel,
    _ zoom: (Int64, Int64)?,
    _ domain: ChartDomain?,
    _ lastNoteMs: Int64? = nil,
    measurementWindow: MeasurementWindow? = nil,
    // The zone whose days a custom range or preset counts: UTC, or the account's for whole-day points.
    dayZone: TimeZone = TimeZone(secondsFromGMT: 0)!
) -> ChartWindow {
    if let zoom { return ChartWindow(zoom.0, zoom.1) }
    func reach(_ edge: Int64) -> Int64 {
        if let n = lastNoteMs, n > edge { return n }
        return edge
    }
    if let domain, count >= 1, count < sparseReadings {
        // A fetch floor is a calendar DATE, so a reading from the morning of its first day can
        // precede a precise startMs; a reading stamped past the fetch's "now" (a skewed clock)
        // can follow endMs. Both still draw.
        var lo = min(domain.startMs ?? firstMs, firstMs)
        var hi = reach(max(domain.endMs, lastMs))
        if hi <= lo {
            lo -= CHART_DAY / 2
            hi += CHART_DAY / 2
        }
        let pad = (hi - lo) * 3 / 100
        return ChartWindow(lo - pad, hi + pad, labelMin: lo, labelMax: measurementWindow.map { min(hi, Int64($0.endExclusiveInstant.timeIntervalSince1970 * 1000) - 1) } ?? hi)
    }
    if let measurementWindow {
        // The account window bounds the axis, and inside it the axis follows the data, whatever
        // the preset or domain — neither edge draws a stretch of empty days. Labels stop
        // before the exclusive end. Twin: web MeasurementChart `view`, android chartWindow.
        let start = Int64(measurementWindow.startInstant.timeIntervalSince1970 * 1000)
        let end = Int64(measurementWindow.endExclusiveInstant.timeIntervalSince1970 * 1000)
        if count == 0 { return ChartWindow(start, end, labelMax: end - 1) }
        let hi = reach(min(end, lastMs))
        return ChartWindow(max(start, firstMs), hi, labelMax: min(hi, end - 1))
    }
    if sel.preset == "custom", let s = sel.start, !s.isEmpty, let e = sel.end, !e.isEmpty {
        let sm = dateStartMillis(s, in: dayZone)
        let em = dateEndMillis(e, in: dayZone)
        return ChartWindow(min(sm, em), reach(max(sm, em)))
    }
    if sel.preset != "all" {
        // Anchor on the latest reading + clamp to the first, so the default 14D shows the last 14
        // days OF DATA, or the whole series when shorter (14D or max, whichever is less), never an
        // empty stretch of axis — unless a chart note sits after the newest reading. Twin of web
        // MeasurementChart.
        let days = CHART_PRESETS.first { $0.0 == sel.preset }?.1 ?? 14
        // Calendar days in `dayZone`, so a clock change never cuts off a whole-day point at the edge.
        var zoned = utcChartCalendar
        zoned.timeZone = dayZone
        let last = Date(timeIntervalSince1970: Double(lastMs) / 1000)
        let start = zoned.date(byAdding: .day, value: -Int(days), to: last).map { Int64(($0.timeIntervalSince1970 * 1000).rounded()) }
        return ChartWindow(max(start ?? lastMs - days * CHART_DAY, firstMs), reach(lastMs))
    }
    return ChartWindow(firstMs, reach(lastMs))
}

/// The latest chart note at or before `untilMs` — the instant a window's right edge must reach so a
/// note dated after the newest reading is still drawn. Nil when the caller opted out (`untilMs`
/// nil) or no note qualifies, so a future-dated note never stretches the axis.
/// Twin: android `latestNoteWithin`, web MeasurementChart `latestNoteMs`.
func latestNoteWithin(_ notesAt: [Int64], _ untilMs: Int64?) -> Int64? {
    guard let untilMs else { return nil }
    return notesAt.filter { $0 <= untilMs }.max()
}

/// Sparse: the caller passed the window it fetched (`domain`) and the chart holds one to four
/// points — the condition `chartWindow` spans the domain on. Twin: android `appliesSparseDomain`.
func appliesSparseDomain(_ count: Int, _ domain: ChartDomain?) -> Bool {
    domain != nil && count >= 1 && count < sparseReadings
}

/// Whether every reading gets a marker rather than only the latest: a discrete
/// series, and a sparse one — a bare line through three readings with only the newest marked
/// reads as a trajectory and hides how few there are. Only the markers change; the connector and
/// area fill stay the series' own. iOS has no `discrete` mode yet, so its chart passes false.
/// Twin: android `markEveryReading`, web MeasurementChart.
func markEveryReading(_ discrete: Bool, _ sparse: Bool, _ ranged: Bool = false) -> Bool {
    discrete || sparse || ranged
}

/// The points of `times` (ascending) with no neighbour within `gap` on either side: the line,
/// which breaks at every gap, draws nothing through them. Twin: android and web `isolatedPoints`.
func isolatedPoints(_ times: [Int64], _ gap: Int64) -> [Int] {
    times.indices.filter { i in
        (i == 0 || times[i] - times[i - 1] > gap) && (i == times.count - 1 || times[i + 1] - times[i] > gap)
    }
}

// MARK: - Each reading with its own range

/// One reading's own range as the chart draws it: a whisker at `t`. Twin: android `ChartPointRange`.
struct ChartPointRange: Equatable {
    let id: String
    let t: Int64
    let low: Double?
    let high: Double?
}

/// Each of `points`' OWN range from `pointRanges` (keyed by the point's `id`), in the points' order,
/// for every point whose entry has a bound — none on a cumulative chart, whose day totals are not
/// results. Twin: android `chartPointRanges`, web MeasurementChart `ranged`.
func chartPointRanges(_ points: [MeasurementOut], _ pointRanges: [String: LabPointRange], cumulative: Bool) -> [ChartPointRange] {
    if cumulative || pointRanges.isEmpty { return [] }
    return points.compactMap { m in
        guard let r = pointRanges[m.id], r.low != nil || r.high != nil else { return nil }
        return ChartPointRange(id: m.id, t: measuredMillis(m.measured_at), low: r.low, high: r.high)
    }
}

/// What the Y SCALE holds beyond the readings — never the stated range: the band, a
/// paired chart's second band, each reading's own range bounds (`ranged`, finite only), the target
/// and, for bars, the zero baseline. Twin: android `chartGuides`, web MeasurementChart `refs`.
func chartGuides(
    _ band: (Double, Double)?,
    _ band2: (Double, Double)?,
    _ ranged: [ChartPointRange],
    _ target: Double?,
    zeroBaseline: Bool
) -> [Double] {
    var xs: [Double] = []
    if let band {
        xs.append(band.0)
        xs.append(band.1)
    }
    if let band2 {
        xs.append(band2.0)
        xs.append(band2.1)
    }
    for r in ranged {
        xs.append(contentsOf: [r.low, r.high].compactMap { $0 }.filter { $0.isFinite })
    }
    if let target { xs.append(target) }
    if zeroBaseline { xs.append(0.0) } // bars read from a zero baseline
    return xs
}

/// The VoiceOver label, ending with `PER_POINT_RANGES_SPOKEN` whenever a reading's own range is
/// drawn — the whiskers are Canvas marks a screen reader cannot see. Twin: android
/// `withPointRangesSpoken`, web MeasurementChart's aria-label.
func withPointRangesSpoken(_ description: String, _ ranged: [ChartPointRange]) -> String {
    ranged.isEmpty ? description : "\(description) \(PER_POINT_RANGES_SPOKEN)"
}

/// The band for a paired metric's SECOND series (BP diastolic): none on a cumulative chart or
/// without a systolic `band`; the caller's (ref2Low, ref2High) when both are set; else none —
/// removed the built-in default (the caller passes the server-resolved band). Twin: android
/// `chartBand2`, web MeasurementChart's `band2` memo.
func chartBand2(
    _ metric: String?,
    _ unit: String?,
    _ ref2Low: Double?,
    _ ref2High: Double?,
    _ band: (Double, Double)?,
    _ cumulative: Bool
) -> (Double, Double)? {
    if cumulative || band == nil { return nil }
    if let ref2Low, let ref2High { return (ref2Low, ref2High) }
    // No built-in default — the caller passes the server-resolved band.
    return nil
}

/// The value extent the Y scale must hold: every value, every non-nil second value (a BP diastolic
/// is data too — without it one reading's extent was 120–120 and its diastolic dot fell off the
/// plot) and `extra` (bands, target, bucket extremes). Callers pass `values2` only for a
/// paired series. Twin: android `chartValueExtent`, web MeasurementChart's `values`.
func chartValueExtent(_ values: [Double], _ values2: [Double?], _ extra: [Double]) -> (Double, Double) {
    let all = values + values2.compactMap { $0 } + extra
    return (all.min() ?? 0, all.max() ?? 1)
}

/// The chart's two value extents: the SCALE the Y axis must hold, and the DATA range the
/// caption and the text alternative state.
struct ChartExtents: Equatable {
    let scaleLo: Double
    let scaleHi: Double
    let dataLo: Double
    let dataHi: Double
}

/// Both extents hold every reading (a paired series' `values2` too) and the in-window
/// `bucketExtremes` — a bucket's min/max are readings. Only the scale also holds the `guides` (the
/// bands, the target, a cumulative chart's zero baseline): a caption that said "range 60–135 mmHg"
/// for readings of 82–135 was stating the diastolic band's floor as if it were one of the patient's
/// readings. Twin: android `chartExtents` (which also yields to a caller's yDomain — iOS has none).
func chartExtents(
    _ values: [Double],
    _ values2: [Double?],
    _ bucketExtremes: [Double],
    _ guides: [Double]
) -> ChartExtents {
    let data = chartValueExtent(values, values2, bucketExtremes)
    let scale = chartValueExtent(values, values2, bucketExtremes + guides)
    return ChartExtents(scaleLo: scale.0, scaleHi: scale.1, dataLo: data.0, dataHi: data.1)
}

/// The TRUE reading count behind a raw payload that is a max_points-decimated SAMPLE:
/// `readingCount` (the server summary's n for the fetched window) when it exceeds the `payload` the
/// caller handed the chart — not the visible count, which a preset window anchored on the newest
/// reading can trim below an undecimated fetch. Nil for buckets and for a cumulative chart (its
/// points are day totals, never a sample). Twin: android `sampledReadingCount`, web
/// MeasurementChart `decimated`.
func sampledReadingCount(_ payload: Int, _ readingCount: Int?, _ grain: Grain, _ cumulative: Bool) -> Int? {
    guard let readingCount, grain == .raw, !cumulative, readingCount > payload else { return nil }
    return readingCount
}

/// "3948 readings (showing 950)" when `sampled` (the visible line reads "n = 3948 (showing 950)"),
/// else "N reading(s)". `shown` is the VISIBLE point count. Twin: android
/// `readingCountPhrase`, web MeasurementChart `countPhrase`.
func readingCountPhrase(_ shown: Int, _ sampled: Int?) -> String {
    if let sampled { return "\(sampled) readings (showing \(shown))" }
    return "\(shown) reading\(shown == 1 ? "" : "s")"
}

/// The chart's VoiceOver text (its Canvas is invisible without it). A raw chart names its count
/// (`readingCountPhrase`) and the payload's newest reading (`latest`); a bucketed one its grain and
/// the TRUE data range. A paired series says so right after the count. The caller
/// appends the regimen lanes and the off-axis sentence. Twin: android `chartDescription`, web
/// MeasurementChart `chartDescription`.
func chartDescription(
    _ grain: Grain,
    _ cumulative: Bool,
    _ shown: Int,
    _ sampled: Int?,
    _ paired: Bool,
    _ rangeLo: Double,
    _ rangeHi: Double,
    _ latest: String?,
    _ formatValue: ((Double) -> String)? = nil
) -> String {
    let both = paired ? ", systolic and diastolic" : ""
    if grain != .raw {
        let noun = cumulative ? "day" : grainNoun(grain)
        return "Measurement chart, \(shown) \(noun)\(shown == 1 ? "" : "s")\(both) — " +
            "\(cumulative ? "daily total" : grainLabel(grain)), " +
            "range \((formatValue ?? fmtReadingValue)(rangeLo))–\((formatValue ?? fmtReadingValue)(rangeHi))"
    }
    return "Measurement chart, \(readingCountPhrase(shown, sampled))\(both)" +
        (latest.map { ", latest \($0)" } ?? "")
}

/// The reference-band caption(s) under the chart. A paired chart with a second band names WHICH
/// series each is for — "typical range 90–120" beside a diastolic line reads as a verdict on it.
/// `unit` arrives as " mmHg" (leading space) or "". Twin: android `bandCaptions`, web
/// MeasurementChart legend.
func bandCaptions(
    _ refLabel: String,
    _ band: (Double, Double)?,
    _ band2: (Double, Double)?,
    _ paired: Bool,
    _ unit: String,
    _ formatValue: ((Double) -> String)? = nil
) -> [String] {
    guard let band else { return [] }
    if paired, let band2 {
        return [
            "\(refLabel) (systolic) \((formatValue ?? fmtReadingValue)(band.0))–\((formatValue ?? fmtReadingValue)(band.1))\(unit)",
            "\(refLabel) (diastolic) \((formatValue ?? fmtReadingValue)(band2.0))–\((formatValue ?? fmtReadingValue)(band2.1))\(unit)",
        ]
    }
    return ["\(refLabel) \((formatValue ?? fmtReadingValue)(band.0))–\((formatValue ?? fmtReadingValue)(band.1))\(unit)"]
}

/// A Y scale fitted to the usual readings, and how many READINGS it leaves off each end.
struct UsualFit: Equatable {
    let lo: Double
    let hi: Double
    let above: Int
    let below: Int
}

/// "Focus on usual readings": the Y scale fitted to the usual readings, or nil when
/// there is nothing to focus on. Fences are PER SERIES (`extremeReadings` over `values`, then over
/// the non-nil `values2`) — pooled, BP's systolic and diastolic are bimodal and hide a systolic
/// typo. A flagged series contributes its usual extent instead of its values; `extra` (the bands and
/// target) stays in; then web's pad (±1 when flat, 10 % each side). A reading with either value past
/// an end counts once. Nil unless at least one reading actually falls off the fitted scale.
/// `values2` is index-aligned with `values`, empty for an unpaired series. Twin: android
/// `usualReadingsFit`, web MeasurementChart's chart memo (`domainOf` over `ex1`/`ex2`).
func usualReadingsFit(_ values: [Double], _ values2: [Double?], _ extra: [Double]) -> UsualFit? {
    let second = values2.compactMap { $0 }
    let ex1 = extremeReadings(values)
    let ex2 = extremeReadings(second)
    if ex1 == nil && ex2 == nil { return nil }
    let inputs = (ex1.map { [$0.typicalMin, $0.typicalMax] } ?? values) +
        (ex2.map { [$0.typicalMin, $0.typicalMax] } ?? second) + extra
    guard var lo = inputs.min(), var hi = inputs.max() else { return nil }
    if lo == hi {
        lo -= 1
        hi += 1
    }
    let pad = (hi - lo) * 0.1
    lo -= pad
    hi += pad
    var above = 0
    var below = 0
    for (i, v) in values.enumerated() {
        var vs = [v]
        if i < values2.count, let v2 = values2[i] { vs.append(v2) }
        if vs.contains(where: { $0 > hi }) { above += 1 }
        if vs.contains(where: { $0 < lo }) { below += 1 }
    }
    return above + below > 0 ? UsualFit(lo: lo, hi: hi, above: above, below: below) : nil
}

/// Whole days as bars judged against a target: `onTarget` days take `color`, the rest a muted tone of
/// it. Twin: web MeasurementChart `dayBars`, Android `DayBars`.
struct DayBars {
    let color: Color
    let onTarget: (Double) -> Bool
}

/// How much of its colour a bar keeps on a day that missed its target.
let MISSED_DAY_ALPHA = 0.45

/// At most this many day bars are read out one by one.
private let SPOKEN_DAY_BARS = 31

/// Each day of a window of at most eight days as its noon and "S 27"; empty for a longer one.
/// TWIN: web `weekOfDayNames` (lib/chartAxis.ts), Android `weekOfDayNames`.
func weekOfDayNames(_ fromMs: Int64, _ toMs: Int64, _ zone: TimeZone) -> [(noon: Int64, name: String)] {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    func noon(_ ms: Int64) -> Date? {
        calendar.date(bySettingHour: 12, minute: 0, second: 0, of: Date(timeIntervalSince1970: Double(ms) / 1000))
    }
    guard var day = noon(fromMs), let last = noon(toMs) else { return [] }
    var days: [(noon: Int64, name: String)] = []
    while day <= last {
        if days.count == 8 { return [] }
        let parts = calendar.dateComponents([.weekday, .day], from: day)
        let initial = ["S", "M", "T", "W", "T", "F", "S"][(parts.weekday ?? 1) - 1]
        days.append((noon: Int64(day.timeIntervalSince1970 * 1000), name: "\(initial) \(parts.day ?? 0)"))
        guard let next = calendar.date(byAdding: .day, value: 1, to: day) else { return [] }
        day = next
    }
    // A zoomed window can start or end part-way through a day.
    return days.filter { $0.noon >= fromMs && $0.noon <= toMs }
}

/// Dependency-free line chart over a single metric's readings (uses `value`, plus `value2` as a
/// second series for a paired metric — blood pressure's diastolic), time-scaled.
/// Shares the time controls with the web MeasurementChart (web/src/components/
/// MeasurementChart.tsx) and Android PersonScreen.kt: preset windows (7D/14D/30D/90D/1Y/All)
/// + a custom from/to range, and horizontal drag-to-zoom into a span (tap "Reset zoom" to
/// restore). `showControls: false` hides the preset/range row where a parent owns its own
/// window selector (drag-zoom stays).
struct MeasurementChart: View {
    let points: [MeasurementOut]
    var showControls: Bool = true
    var showSummary: Bool = true // Hub series already carry server statistics; never recompute them from sampled points.
    /// The caption's newer-half vs older-half direction. Measurement callers leave it off —
    /// a plotted (possibly decimated) payload is not a window statistic; the scoped summary panel
    /// owns measurement interpretation. Complete-domain non-measurement callers opt in.
    /// Twin: web MeasurementChart `spokenTrend`, Android MeasurementChart `trendCaption`.
    var trendCaption: Bool = false
    /// Controlled window: when set, a parent owns the shared TimeRangeChips selector and the
    /// chart's window follows this (incl. a custom start/end). Overrides the internal preset;
    /// drag-to-zoom still overrides locally. Twin of the web MeasurementChart `range` prop.
    var range: TimeRangeSel? = nil
    // TWIN: web / Android MeasurementChart. Value formatting never changes axis ticks.
    var formatValue: ((Double) -> String)? = nil
    /// Every point is a whole day (a lab result's collection date), placed at `civilNoonIso`: labels
    /// name the day with no clock time, and a custom range is the account's days. TWIN: web, Android.
    var dateOnly: Bool = false
    var refLow: Double? = nil
    var refHigh: Double? = nil
    var target: Double? = nil
    var refLabel: String = "typical range"
    /// Each reading's OWN range, keyed by the point's `id`: a lab trend whose
    /// results carry different ranges draws a thin whisker low→high at each result (only the cap for
    /// a one-sided range) instead of one band across them all. The bounds join the Y scale like the
    /// band, every reading is marked, and the VoiceOver label says so. A caller passes either this or
    /// a band. Empty (the default) is unchanged output for every other caller.
    /// TWIN: web MeasurementChart `pointRanges`, Android `pointRanges`.
    var pointRanges: [String: LabPointRange] = [:]
    var annotationsAt: [Int64] = []
    /// The END of the window the caller fetched (epoch ms). Outside a zoom the chart's right edge
    /// reaches the latest note in `annotationsAt` at or before it, so a note dated after the newest
    /// reading is drawn. Nil (every other caller) leaves the window unchanged.
    /// Twin: web MeasurementChart `annotationsUntil`, Android `annotationsUntil`.
    var annotationsUntil: Int64? = nil
    var activityRanges: [(Int64, Int64)] = []
    var cumulative: Bool = false
    var trendLine: Bool = false
    var xLabel: String = "Date"
    var yLabel: String? = nil
    /// The resolution `points` were fetched at. `.day`/`.hour` ⇒ each point is a bucket MEAN
    /// and `bands` carries that bucket's exact min–max; the chart shades the band and says so
    /// (caption + accessibility label). Twin: web MeasurementChart / Android MeasurementChart.
    var grain: Grain = .raw
    var bands: [ChartBand] = []
    /// Medication / supplement timelines drawn as a lane strip BELOW the plot. Empty (the
    /// default) is byte-identical to today's output, so every existing call site is
    /// unaffected. Twin: web MeasurementChart `regimenLanes`, Android `regimenLanes`.
    var regimenLanes: [RegimenLane] = []
    /// Opt-in sparse domain: with fewer than `sparseReadings` points the visible window
    /// is this fetched window rather than the data extent, and a lone reading draws as a dot at
    /// its date instead of "Add another reading". Nil (every other caller) is unchanged.
    var domain: ChartDomain? = nil
    var measurementWindow: MeasurementWindow? = nil
    var measurementDates = false
    /// The band for a paired metric's SECOND series (BP diastolic). Nil = the built-in
    /// `metricNormalRange2` (mobile has no suppress sentinel, as with refLow/refHigh) — see
    /// `chartBand2`. Twin: web MeasurementChart ref2Low/ref2High, Android `ref2Low`/`ref2High`.
    var ref2Low: Double? = nil
    var ref2High: Double? = nil
    /// The TRUE reading count of the fetched window (the server summary's n) for a raw chart whose
    /// payload may be a max_points-decimated sample — see `sampledReadingCount`. Nil
    /// (every caller but the Measurements screen) keeps the payload count.
    /// Twin: web MeasurementChart `readingCount`, Android `readingCount`.
    var readingCount: Int? = nil
    /// A hub uses the resolver response's zone, including when replaying a saved window.
    var labelZone: TimeZone? = nil
    /// A cumulative series drawn as one bar per day against `target` (see [DayBars]). Pass a custom
    /// `range` to span every day of the window, logged or not; a window of about a week names each
    /// day. Nil (every other caller) is unchanged output. TWIN: web, Android.
    var dayBars: DayBars? = nil

    /// Height the lane strip adds. Added to BOTH the frame height and the bottom pad, so the
    /// plot keeps its height and a chart with no lanes is unchanged.
    private var laneTotal: CGFloat {
        regimenLanes.isEmpty ? 0 : LANE_GAP + LANE_H * CGFloat(regimenLanes.count)
    }

    // The chart's own window selection when it owns the selector (uncontrolled). Default to
    // 14D when it shows its own controls; show all when a parent owns the window.
    @State private var sel: TimeRangeSel
    @State private var zoom: (Int64, Int64)? = nil
    @State private var dragStart: CGFloat? = nil
    @State private var dragEnd: CGFloat? = nil
    @State private var canvasW: CGFloat = 1
    // Tap-to-inspect: the index of the point the user last tapped (date+time tooltip).
    @State private var selected: Int? = nil
    // "Focus on usual readings": fit the Y axis to the usual readings. Opt-in, never
    // persisted, and reset when the series changes (`.onChange(of: seriesKey)`) —
    // data is never off the axis by default. Twin: web MeasurementChart `fit`, Android `fitTypical`.
    @State private var fitTypical = false

    init(
        points: [MeasurementOut],
        showControls: Bool = true,
        showSummary: Bool = true,
        range: TimeRangeSel? = nil,
        refLow: Double? = nil,
        refHigh: Double? = nil,
        target: Double? = nil,
        refLabel: String = "typical range",
        pointRanges: [String: LabPointRange] = [:],
        annotationsAt: [Int64] = [],
        annotationsUntil: Int64? = nil,
        activityRanges: [(Int64, Int64)] = [],
        cumulative: Bool = false,
        trendLine: Bool = false,
        xLabel: String = "Date",
        yLabel: String? = nil,
        grain: Grain = .raw,
        bands: [ChartBand] = [],
        regimenLanes: [RegimenLane] = [],
        domain: ChartDomain? = nil,
        ref2Low: Double? = nil,
        ref2High: Double? = nil,
        readingCount: Int? = nil,
        labelZone: TimeZone? = nil,
        measurementWindow: MeasurementWindow? = nil,
        measurementDates: Bool = false,
        formatValue: ((Double) -> String)? = nil,
        trendCaption: Bool = false,
        dateOnly: Bool = false,
        dayBars: DayBars? = nil
    ) {
        self.points = points
        self.showControls = showControls
        self.showSummary = showSummary
        self.trendCaption = trendCaption
        self.range = range
        self.refLow = refLow
        self.refHigh = refHigh
        self.target = target
        self.refLabel = refLabel
        self.pointRanges = pointRanges
        self.annotationsAt = annotationsAt
        self.annotationsUntil = annotationsUntil
        self.activityRanges = activityRanges
        self.cumulative = cumulative
        self.trendLine = trendLine
        self.xLabel = xLabel
        self.yLabel = yLabel
        self.grain = grain
        self.bands = bands
        // Omitting this assignment compiles but leaves the property unsettable from every
        // call site — the whole reason the hand-written init is a hazard here.
        self.regimenLanes = regimenLanes
        self.domain = domain
        self.measurementWindow = measurementWindow
        self.measurementDates = measurementDates
        self.ref2Low = ref2Low
        self.ref2High = ref2High
        self.readingCount = readingCount
        self.labelZone = labelZone
        self.formatValue = formatValue
        self.dateOnly = dateOnly
        self.dayBars = dayBars
        self._sel = State(initialValue: TimeRangeSel(preset: showControls ? "14d" : "all"))
    }

    /// The series identity the fit toggle resets on.
    private var seriesKey: String {
        points.first.map { "\($0.metric_type):\($0.custom_metric ?? "")" } ?? ""
    }

    /// Cumulative metrics (steps, calories…) collapse to one synthetic reading per account
    /// day (the day's sum), so the chart shows daily totals as bars, not raw readings.
    private var hardWindow: MeasurementWindow? {
        measurementWindow ?? (measurementDates ? editableMeasurementWindow(range ?? sel) : nil)
    }

    private var memberPoints: [MeasurementOut] {
        if measurementDates && hardWindow == nil { return [] }
        return hardWindow.map { w in points.filter { measurementContains($0.measured_at, w) } } ?? points
    }

    private var prepared: [ChartPt] {
        if !cumulative {
            return memberPoints.map {
                ChartPt(
                    t: measuredMillis($0.measured_at), value: $0.value, value2: $0.value2,
                    unit: $0.unit, metric_type: $0.metric_type
                )
            }
        }
        var order: [String] = []
        var byDay: [String: ChartPt] = [:]
        let zone = hardWindow.flatMap { TimeZone(identifier: $0.tz) } ?? labelZone ?? displayZone()
        let dayOf = { (m: MeasurementOut) in measuredDay(m, in: zone) }
        for m in countedInDayTotal(memberPoints, dayOf) {
            let t = measuredMillis(m.measured_at)
            let day = dayOf(m)
            if let ex = byDay[day] {
                byDay[day] = ChartPt(
                    t: ex.t, value: ex.value + m.value, value2: nil, unit: ex.unit, metric_type: ex.metric_type
                )
            } else {
                byDay[day] = ChartPt(t: t, value: m.value, value2: nil, unit: m.unit, metric_type: m.metric_type)
                order.append(day)
            }
        }
        return order.compactMap { byDay[$0] }
    }

    var body: some View {
        let sorted = prepared.sorted { $0.t < $1.t }
        // The effective selection: a controlled `range` from the parent overrides the
        // internal one.
        let effSel = range ?? sel
        let win = computeWindow(sorted: sorted, effSel: effSel)
        let pts = sorted.filter { $0.t >= win.winMin && $0.t <= win.winMax }
        // Sparse: the caller passed its fetched window and there are too few points to fit to.
        let sparse = appliesSparseDomain(sorted.count, domain)

        VStack(alignment: .leading, spacing: 8) {
            // The chart's own selector (the shared TimeRangeChips) when it owns the window;
            // hidden when a parent owns it (showControls=false or a `range` prop).
            // Drag-to-zoom + Reset stay.
            if showControls && range == nil {
                TimeRangeChips(value: sel) { next in
                    sel = next
                    zoom = nil
                }
            }
            if zoom != nil {
                Button("Reset zoom") { zoom = nil }
                    .font(.subheadline)
            }
            // A sparse chart draws even a single reading — as a dot at its date inside the fetched
            // window; the screen's own nudge says what one reading means.
            if pts.isEmpty || (pts.count < 2 && !cumulative && !sparse) {
                MutedText(measurementDates && hardWindow == nil ? "Choose valid measurement dates." : pts.isEmpty ? "No readings in this range." : "Add another reading to see a trend.")
            } else {
                chartBody(pts: pts, win: win, sparse: sparse)
            }
        }
        // Changing the parent-owned window clears any local zoom (so the new window is shown).
        .onChange(of: range) { _, next in
            if next != nil { zoom = nil }
        }
        // A new series starts unfitted — a caller may hand this same chart another series rather
        // than rebuild it. Twin: web's `setFit(false)` effect, Android remember(key).
        .onChange(of: seriesKey) { _, _ in fitTypical = false }
    }

    /// A point's date and time, or its day alone when the points are whole days or a day's total.
    private func pointWhen(_ p: ChartPt, _ context: FormatContext) -> String {
        dateOnly || cumulative ? fmtDay(p.t, context: context) : fmtInstant(p.t, context: context)
    }

    private func computeWindow(sorted: [ChartPt], effSel: TimeRangeSel) -> ChartWindow {
        let now = Int64(Date().timeIntervalSince1970 * 1000)
        let dataMin = sorted.first?.t ?? (now - 7 * CHART_DAY)
        let dataMax = sorted.last?.t ?? now
        return chartWindow(
            dataMin, dataMax, sorted.count, effSel, zoom, domain, latestNoteWithin(annotationsAt, annotationsUntil), measurementWindow: hardWindow,
            dayZone: displayZone()
        )
    }

    @ViewBuilder
    private func chartBody(pts: [ChartPt], win: ChartWindow, sparse: Bool) -> some View {
        let formatContext: FormatContext = {
            var context = DateFormatPrefs.context
            if let labelZone { context.timezone = labelZone.identifier }
            return context
        }()
        // The shaded "normal" band: only an explicit range from the caller (a server-resolved
        // measurement band, or e.g. a lab analyte's reference range) — no local default.
        // Cumulative metrics (daily totals) have no meaningful "normal" band. Mirrors web MeasurementChart.
        let band: (Double, Double)? = {
            if cumulative { return nil }
            if let refLow, let refHigh { return (refLow, refHigh) }
            return nil
        }()
        // Blood pressure is TWO series: the diastolic line, its markers and its own band
        // are drawn, and its values are on the scale. Twin: web MeasurementChart `paired`/`band2`.
        let paired = !cumulative && pts.contains { $0.value2 != nil }
        let band2 = chartBand2(pts.first?.metric_type, pts.first?.unit, ref2Low, ref2High, band, cumulative)
        // The bucket bands inside the window — their exact extremes are part of the value scale,
        // so the shaded range is never clipped by the mean line's own min/max.
        let winBands = bands.filter { $0.t >= win.winMin && $0.t <= win.winMax }
        let bucketExtremes: [Double] = winBands.map { $0.min } + winBands.map { $0.max }
        // Each VISIBLE reading's own range (the whiskers); none on a cumulative chart. `pts` are
        // these readings 1:1 on a non-cumulative chart, filtered by the same window.
        let ranged = chartPointRanges(
            memberPoints.filter { let t = measuredMillis($0.measured_at); return t >= win.winMin && t <= win.winMax },
            pointRanges,
            cumulative: cumulative
        )
        // A reading drawn with its own range is marked, so the whisker is read against its dot —
        // decided over every reading handed in, like web's `anyPointRange`.
        let markAll = markEveryReading(false, sparse, !chartPointRanges(memberPoints, pointRanges, cumulative: cumulative).isEmpty)
        // The bands, each reading's own range, the target and a bar chart's zero baseline are on
        // the SCALE, never in the stated range.
        let guides = chartGuides(band, band2, ranged, target, zeroBaseline: cumulative)
        let extra = guides + bucketExtremes
        let extents = chartExtents(pts.map { $0.value }, paired ? pts.map { $0.value2 } : [], bucketExtremes, guides)
        // The plot's extent; the caption and the text alternative state the DATA (dataLo–dataHi).
        let minV = extents.scaleLo
        let maxV = extents.scaleHi
        let dataLo = extents.dataLo
        let dataHi = extents.dataHi
        // "Focus on usual readings", offered only when an extreme reading squashes the
        // axis — and only on a raw, non-cumulative chart: a bucket's min–max band exists to show
        // excursions, and a bar from zero clamped would truncate a total. (iOS has no yDomain.)
        // Twin: web MeasurementChart / Android MeasurementChart.
        let fit: UsualFit? = (grain == .raw && !cumulative)
            ? usualReadingsFit(pts.map { $0.value }, paired ? pts.map { $0.value2 } : [], extra)
            : nil
        let fitted: UsualFit? = fitTypical ? fit : nil
        // The PLOT scale. A sparse chart takes web's degenerate handling: a flat series
        // gets ±1 so a lone point sits mid-plot instead of on the floor under three overlapping
        // tick labels, then 10 % padding (snapped to 3 dp: iOS has no nice-tick axis yet, so the
        // max/mid/min labels print these bounds). A focused chart takes the scale fitted to its
        // usual readings, snapped the same way. Every other chart keeps its tight data fit, and
        // the caption's range still states the DATA — fitted or not. Twin: android
        // MeasurementChart's min/max.
        let scale: (Double, Double) = {
            if let fitted {
                return ((fitted.lo * 1000).rounded() / 1000, (fitted.hi * 1000).rounded() / 1000)
            }
            // Day totals are converted amounts: the plain bounds would print "67.6281".
            if dayBars != nil { return (0, dayBarsTop(maxV)) }
            guard sparse else { return (minV, maxV) }
            var lo = minV
            var hi = maxV
            if lo == hi {
                lo -= 1
                hi += 1
            }
            let pad = (hi - lo) * 0.1
            // A count metric can't be negative — its padded axis floor stops at zero.
            lo = cumulative && minV >= 0 ? max(0, lo - pad) : lo - pad
            hi += pad
            return ((lo * 1000).rounded() / 1000, (hi * 1000).rounded() / 1000)
        }()
        let rangeV = (scale.1 - scale.0) > 0 ? (scale.1 - scale.0) : 1.0
        // The true count when the raw payload handed in is a decimated sample.
        let sampled = sampledReadingCount(memberPoints.count, readingCount, grain, cumulative)
        // A decimated payload's off-axis count is of plotted points, not readings (web parity).
        let offAxisNoun = sampled != nil ? "point" : "reading"
        // VoiceOver summary — the Canvas itself is invisible to screen readers without this.
        // A bucketed chart names its grain here too: "82 daily buckets" is not "82 readings".
        // A cumulative metric is folded to one BAR per day whatever the bucket grain, and plots
        // the day's exact total. A raw chart counts what it SHOWS — except a
        // cumulative one, whose day bars aren't readings, which keeps counting the readings handed
        // in. A focused chart says what it leaves off the axis, while the range it states stays
        // the true one.
        let baseDesc: String = {
            if memberPoints.isEmpty { return "Chart with no readings" }
            let latest = memberPoints.max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }
            return chartDescription(
                grain,
                cumulative,
                grain == .raw && cumulative ? memberPoints.count : pts.count,
                sampled,
                paired,
                dataLo,
                dataHi,
                latest.map { p in
                    guard let formatValue else { return p.display() }
                    let value = paired ? p.value2.map { "\(formatValue(p.value))/\(formatValue($0))" } ?? formatValue(p.value) : formatValue(p.value)
                    return value + (p.unit.map { " \($0)" } ?? "")
                },
                formatValue
            )
        }() + (regimenLanes.isEmpty ? "" : ", with \(laneAriaLabel(regimenLanes))") +
            (fitted.map { ". \(offAxisCaption($0.above, $0.below, offAxisNoun))" } ?? "") +
            ". Date axis \(fmtShortDate(win.labelMin, context: formatContext)) – \(fmtShortDate(win.labelMax, context: formatContext))."
        // The whiskers are Canvas marks VoiceOver cannot see, so the label says so.
        let chartDesc = spokenDayBars(withPointRangesSpoken(baseDesc, ranged), pts, formatContext)
        let unit: String = {
            if let u = pts.first?.unit { return " \(u)" }
            return ""
        }()

        // Offered only when the fitted axis would actually leave a reading off it; the button
        // style's on/off state is what VoiceOver announces. Twin: web `<button aria-pressed>`,
        // Android FilterChip.
        if fit != nil {
            Toggle(isOn: $fitTypical) { Text("Focus on usual readings") }
                .toggleStyle(.button)
                .font(.subheadline)
        }
        chartCanvas(
            pts: pts, win: win, band: band, band2: band2, paired: paired, fitted: fitted,
            minV: scale.0, maxV: scale.1, rangeV: rangeV,
            winBands: winBands, ranged: ranged, markAll: markAll, formatContext: formatContext
        )
        // The strip lives in extra bottom gutter: the canvas grows by exactly the amount
        // `laneTotal` adds to the bottom pad, so the PLOT keeps its height and every existing
        // chart is unchanged. Twin of the Android geometry.
        .frame(height: 168 + laneTotal)
        .frame(maxWidth: .infinity)
        .padding(.vertical, 8)
        .accessibilityLabel(chartDesc)

        // Tapped-point tooltip: value + date & time (honouring the format preference). The TRUE
        // value, even when a focused axis clamps its highlight to the edge.
        if let s = selected, s < pts.count {
            let p = pts[s]
            Text("\(readingText(p, paired))\(unit) · \(pointWhen(p, formatContext))")
                .font(.subheadline)
                .fontWeight(.semibold)
        }
        let trend = showSummary && trendCaption ? trendInsightValues(pts.map { $0.value }, pts.first?.metric_type, pts.first?.unit) : nil
        if dayBars == nil || zoom != nil {
            MutedText(
                "\(fmtDay(win.labelMin, context: formatContext)) – \(fmtDay(win.labelMax, context: formatContext))" +
                    (showSummary ? " · range \((formatValue ?? fmtReadingValue)(dataLo))–\((formatValue ?? fmtReadingValue)(dataHi))\(unit)" : "") + (trend.map { " · \($0)" } ?? "")
            )
        }
        if let fitted {
            MutedText(offAxisCaption(fitted.above, fitted.below, offAxisNoun))
        }
        if paired {
            // Which line is which (web's swatch legend) — each a bucket MEAN on a bucketed chart.
            let suffix = grain == .raw ? "" : " (\(grainAdjective(grain)) mean)"
            HStack(spacing: 12) {
                legendItem("Systolic\(suffix)", Color.brandPrimary)
                legendItem("Diastolic\(suffix)", Color.brandMutedFg)
            }
        }
        // Never leave a bucketed line looking like readings: say what is plotted. A cumulative
        // metric is folded to one bar per day whatever the bucket grain, and plots the day's
        // exact total.
        if dayBars != nil {
            // The caller draws the key, and each bar is a whole day's total.
        } else if grain != .raw {
            let noun = cumulative ? "day" : grainNoun(grain)
            MutedText(
                "n = \(pts.count) \(noun)\(pts.count == 1 ? "" : "s") · " +
                    (cumulative ? "daily total" : grainLabel(grain))
            )
        } else if let sampled {
            // The true count behind a decimated raw payload — web's legend line.
            MutedText("n = \(sampled) (showing \(pts.count))")
        }
        if dayBars == nil, let last = pts.last {
            // The last point of a bucketed series is a bucket MEAN (or day total), never a reading.
            let latestLabel = cumulative ? "Latest daily total"
                : (grain == .raw ? "Latest" : "Latest \(grainAdjective(grain)) mean")
            MutedText("\(latestLabel) \(readingText(last, paired))\(unit) · \(pointWhen(last, formatContext))")
        }
        ForEach(bandCaptions(refLabel, band, band2, paired, unit, formatValue), id: \.self) { caption in
            MutedText(caption)
        }
        if dayBars == nil, let target {
            MutedText("Target \((formatValue ?? fmtReadingValue)(target))\(unit)")
        }
    }

    /// Day bars name the series first and, for about a month of them, each day's amount.
    private func spokenDayBars(_ description: String, _ pts: [ChartPt], _ context: FormatContext) -> String {
        guard let dayBars else { return description }
        var spoken = (yLabel.map { "\($0). " } ?? "") + description
        if pts.count <= SPOKEN_DAY_BARS {
            let days: [String] = pts.map { p in
                let met = target != nil && dayBars.onTarget(p.value)
                return "\(pointWhen(p, context)): \(readingText(p, false))\(p.unit.map { " \($0)" } ?? "")\(met ? ", on target" : "")"
            }
            spoken += " \(days.joined(separator: ", "))."
        }
        return spoken
    }

    /// "120/80" on a paired chart — a BP reading is both numbers, never just its systolic.
    private func readingText(_ p: ChartPt, _ paired: Bool) -> String {
        if paired, let v2 = p.value2 { return "\((formatValue ?? fmtReadingValue)(p.value))/\((formatValue ?? fmtReadingValue)(v2))" }
        return (formatValue ?? fmtReadingValue)(p.value)
    }

    /// One swatch of the paired chart's legend: a short line in the series colour + its name.
    private func legendItem(_ label: String, _ color: Color) -> some View {
        HStack(spacing: 4) {
            Rectangle().fill(color).frame(width: 12, height: 2)
            Text(label).font(.caption2).foregroundStyle(Color.brandMutedFg)
        }
    }

    private func chartCanvas(
        pts: [ChartPt],
        win: ChartWindow,
        band: (Double, Double)?,
        band2: (Double, Double)?,
        paired: Bool,
        fitted: UsualFit?,
        minV: Double,
        maxV: Double,
        rangeV: Double,
        winBands: [ChartBand],
        ranged: [ChartPointRange],
        markAll: Bool,
        formatContext: FormatContext
    ) -> some View {
        Canvas { context, size in
            draw(
                &context, size: size, pts: pts, win: win, band: band, band2: band2, paired: paired,
                fitted: fitted, minV: minV, maxV: maxV, rangeV: rangeV, winBands: winBands, ranged: ranged,
                markAll: markAll, formatContext: formatContext
            )
        }
        .overlay(
            GeometryReader { g in
                Color.clear
                    .onAppear { canvasW = max(g.size.width, 1) }
                    .onChange(of: g.size.width) { _, w in canvasW = max(w, 1) }
            }
        )
        .contentShape(Rectangle())
        .onTapGesture { location in
            // Tap → select the nearest point (shows a date+time tooltip below).
            let pw = max(canvasW - CHART_LEFT_PAD, 1)
            let frac = min(max(location.x - CHART_LEFT_PAD, 0), pw) / pw
            let tx = win.winMin + Int64(Double(frac) * Double(win.span))
            selected = pts.indices.min { abs(pts[$0].t - tx) < abs(pts[$1].t - tx) }
        }
        .gesture(
            DragGesture(minimumDistance: 4)
                .onChanged { v in
                    if dragStart == nil { dragStart = v.startLocation.x }
                    dragEnd = v.location.x
                }
                .onEnded { _ in
                    if let a = dragStart, let b = dragEnd, abs(b - a) > 12 {
                        let pw = max(canvasW - CHART_LEFT_PAD, 1)
                        let f0 = min(max(a - CHART_LEFT_PAD, 0), pw) / pw
                        let f1 = min(max(b - CHART_LEFT_PAD, 0), pw) / pw
                        let t0 = win.winMin + Int64(Double(f0) * Double(win.span))
                        let t1 = win.winMin + Int64(Double(f1) * Double(win.span))
                        zoom = (min(t0, t1), max(t0, t1))
                    }
                    dragStart = nil
                    dragEnd = nil
                }
        )
    }

    // The draw math is a verbatim port of the Compose Canvas block.
    private func draw(
        _ context: inout GraphicsContext,
        size: CGSize,
        pts: [ChartPt],
        win: ChartWindow,
        band: (Double, Double)?,
        band2: (Double, Double)?,
        paired: Bool,
        fitted: UsualFit?,
        minV: Double,
        maxV: Double,
        rangeV: Double,
        winBands: [ChartBand],
        ranged: [ChartPointRange],
        markAll: Bool,
        formatContext: FormatContext
    ) {
        let w = size.width
        let h = size.height
        let plotW = max(w - CHART_LEFT_PAD, 1)
        // laneTotal is added to BOTH the frame height and the bottom pad, so plotH is
        // unchanged whether or not a strip is present.
        let plotH = max(h - CHART_BOTTOM_PAD - laneTotal - CHART_TOP_PAD, 1)
        func px(_ t: Int64) -> CGFloat { CHART_LEFT_PAD + CGFloat(Double(t - win.winMin) / Double(win.span)) * plotW }
        func py(_ v: Double) -> CGFloat { CHART_TOP_PAD + (plotH - CGFloat((v - minV) / rangeV) * plotH) }
        let plotBottom = CHART_TOP_PAD + plotH

        let lineColor = Color.brandPrimary
        let dragColor = lineColor.opacity(0.15)
        let normalColor = Color(hex: 0x3322C55E) // translucent green normal band
        let whiskerColor = Color(hex: 0x9922C55E) // a reading's own range: the band's green, 60 %
        let targetColor = Color(hex: 0xCC22C55E)
        let axisColor = Color.brandMutedFg
        let gridColor = axisColor.opacity(0.15)
        let labelFont = Font.system(size: CHART_LABEL_SIZE)
        let titleFont = Font.system(size: CHART_LABEL_SIZE, weight: .semibold)

        // --- axes: Y value ticks (left gutter) + X date ticks (bottom gutter) ---
        for v in [maxV, (minV + maxV) / 2.0, minV] {
            let y = py(v)
            var grid = Path()
            grid.move(to: CGPoint(x: CHART_LEFT_PAD, y: y))
            grid.addLine(to: CGPoint(x: w, y: y))
            context.stroke(grid, with: .color(gridColor), lineWidth: 1)
            context.draw(
                Text(chartTickText(v)).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: CHART_LEFT_PAD - 4, y: y),
                anchor: .trailing
            )
        }
        // About a week of day bars names every day, as long as the names fit side by side.
        let dayNames = dayBars == nil ? [] : weekOfDayNames(win.winMin, win.winMax, displayZone(formatContext))
        let nameWidths: [CGFloat] = dayNames.map { context.resolve(Text($0.name).font(labelFont)).measure(in: size).width }
        let namesFit = !dayNames.isEmpty && (nameWidths.max() ?? 0) + CHART_LABEL_SIZE / 2 <= plotW / CGFloat(dayNames.count)
        if namesFit {
            for day in dayNames {
                context.draw(
                    Text(day.name).font(labelFont).foregroundStyle(axisColor),
                    at: CGPoint(x: px(day.noon), y: plotBottom + 2),
                    anchor: .top
                )
            }
        }
        let ticks = namesFit ? [] : [win.labelMin, (win.labelMin + win.labelMax) / 2, win.labelMax]
        for (i, tms) in ticks.enumerated() {
            let anchor: UnitPoint = i == 0 ? .topLeading : (i == 2 ? .topTrailing : .top)
            let x = min(max(px(tms), CHART_LEFT_PAD), w)
            context.draw(
                Text(axisDate(tms, context: formatContext)).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: x, y: plotBottom + 2),
                anchor: anchor
            )
        }
        // --- axis titles: X centred under the date ticks, Y rotated at far left ---
        context.draw(
            Text(xLabel).font(titleFont).foregroundStyle(axisColor),
            // Sits above the regimen strip, not at the bottom of the taller canvas.
            at: CGPoint(x: CHART_LEFT_PAD + plotW / 2, y: h - laneTotal),
            anchor: .bottom
        )
        let yt = yLabel ?? pts.first?.unit ?? ""
        if !yt.isEmpty {
            var yctx = context
            yctx.translateBy(x: CHART_LABEL_SIZE, y: CHART_TOP_PAD + plotH / 2)
            yctx.rotate(by: .degrees(-90))
            yctx.draw(
                Text(yt).font(titleFont).foregroundStyle(axisColor),
                at: .zero,
                anchor: .center
            )
        }
        // activity spans (e.g. workouts) shaded behind the line — HR active vs sedentary
        let activityColor = Color(hex: 0x26FBBF24) // translucent amber
        for (s, e) in activityRanges {
            if e < win.winMin || s > win.winMax { continue }
            let x0 = px(max(s, win.winMin))
            let x1 = px(min(e, win.winMax))
            if x1 > x0 {
                context.fill(
                    Path(CGRect(x: x0, y: CHART_TOP_PAD, width: x1 - x0, height: plotH)),
                    with: .color(activityColor)
                )
            }
        }
        // shaded normal band (behind the line) — and a paired chart's second one, so every normal
        // diastolic isn't drawn below the "typical range". Twin: web `band2`.
        for b in [band, paired ? band2 : nil].compactMap({ $0 }) {
            let top = py(b.1)
            context.fill(
                Path(CGRect(x: CHART_LEFT_PAD, y: top, width: plotW, height: max(py(b.0) - top, 0))),
                with: .color(normalColor)
            )
        }
        if dayBars == nil, let target {
            let y = py(target)
            var line = Path()
            line.move(to: CGPoint(x: CHART_LEFT_PAD, y: y))
            line.addLine(to: CGPoint(x: w, y: y))
            context.stroke(line, with: .color(targetColor), style: StrokeStyle(lineWidth: 2, dash: [8, 6]))
        }
        // Timeline annotation markers, CLUSTERED by pixel proximity (within ~10px collapse to
        // one line) so hundreds of notes don't become an unreadable wall of dashes.
        var lastMarkerX = -CGFloat.infinity
        for t in annotationsAt.filter({ $0 >= win.winMin && $0 <= win.winMax }).sorted() {
            let x = px(t)
            if x - lastMarkerX < 10 { continue }
            lastMarkerX = x
            // Easy to spot but out of the way (twin of web): a faint guide aligns to the data,
            // plus a small flag pinned to the x-axis instead of a dominant full-height line.
            var guide = Path()
            guide.move(to: CGPoint(x: x, y: CHART_TOP_PAD))
            guide.addLine(to: CGPoint(x: x, y: plotBottom))
            context.stroke(
                guide,
                with: .color(lineColor.opacity(0.15)),
                style: StrokeStyle(lineWidth: 1, dash: [3, 5])
            )
            var flag = Path()
            flag.move(to: CGPoint(x: x, y: plotBottom - 9))
            flag.addLine(to: CGPoint(x: x - 5, y: plotBottom))
            flag.addLine(to: CGPoint(x: x + 5, y: plotBottom))
            flag.closeSubpath()
            context.fill(flag, with: .color(lineColor))
        }
        // --- regimen lane strip, in the extra bottom gutter ------------------------------
        // Twin of the web sibling <svg> and the Android strip. Per-day cells are suppressed
        // past DOT_MAX_DAYS, where a cell would be sub-pixel and read as false precision.
        if !regimenLanes.isEmpty {
            let detail = laneDetailFor(Double(win.winMax - win.winMin) / Double(CHART_DAY))
            let dayW = max(px(win.winMin + CHART_DAY) - px(win.winMin) - 1, 1)
            let stripTop = h - laneTotal
            for (i, lane) in lanesInView(regimenLanes, win.winMin, win.winMax).enumerated() {
                let barY = stripTop + LANE_GAP + CGFloat(i) * LANE_H + 7
                for sp in lane.spans {
                    let end = sp.end ?? win.winMax
                    if end < win.winMin || sp.start > win.winMax { continue }
                    let x0 = px(Swift.max(sp.start, win.winMin))
                    let x1 = px(Swift.min(end, win.winMax))
                    if x1 <= x0 { continue }
                    context.fill(
                        Path(CGRect(x: x0, y: barY, width: Swift.max(x1 - x0, 1), height: 8)),
                        with: .color(lineColor.opacity(lane.approximate ? 0.25 : 0.45))
                    )
                }
                if detail == .dots, let days = lane.days {
                    for d in days where d.level != .off {
                        if d.day < win.winMin || d.day > win.winMax { continue }
                        context.fill(
                            Path(CGRect(x: px(d.day) - dayW / 2, y: barY, width: dayW, height: 8)),
                            with: .color(d.level == .full
                                ? Color.green.opacity(0.8)
                                : Color.red.opacity(0.6))
                        )
                    }
                }
                for m in lane.marks where m.at >= win.winMin && m.at <= win.winMax {
                    let mx = px(m.at)
                    var tri = Path()
                    tri.move(to: CGPoint(x: mx, y: barY - 3))
                    tri.addLine(to: CGPoint(x: mx - 3, y: barY - 8))
                    tri.addLine(to: CGPoint(x: mx + 3, y: barY - 8))
                    tri.closeSubpath()
                    context.fill(tri, with: .color(lineColor.opacity(0.7)))
                }
            }
        }
        // A fitted axis leaves readings past its ends, and nothing here clips by default: a line to
        // 260 would paint over the header. So while fitted — and only then, leaving the unfitted
        // chart exactly as it was — the series is clipped to the plot's height (not its width: that
        // would half-cut the first and last markers). GraphicsContext is a value, so the copy
        // restores the unclipped state below. Twin: web clipPath, Android clipRect.
        let unclipped = context
        if fitted != nil {
            context.clip(to: Path(CGRect(x: 0, y: CHART_TOP_PAD, width: w, height: plotH)))
        }
        // Each reading's own range: a stem low→high with a 6 pt cap at each
        // bound (a one-sided range draws only its cap), in the band's tone, behind the reading.
        // VoiceOver hears PER_POINT_RANGES_SPOKEN in the label. Twin: web / Android whiskers.
        for r in ranged {
            let x = px(r.t)
            if let lo = r.low, let hi = r.high {
                var stem = Path()
                stem.move(to: CGPoint(x: x, y: py(hi)))
                stem.addLine(to: CGPoint(x: x, y: py(lo)))
                context.stroke(stem, with: .color(whiskerColor), lineWidth: 1.5)
            }
            for v in [r.low, r.high].compactMap({ $0 }) {
                var cap = Path()
                cap.move(to: CGPoint(x: x - 3, y: py(v)))
                cap.addLine(to: CGPoint(x: x + 3, y: py(v)))
                context.stroke(cap, with: .color(whiskerColor), lineWidth: 1.5)
            }
        }
        if cumulative {
            // Daily-total bars from the zero baseline.
            let base = py(max(0.0, minV))
            let spanDays = Double(win.winMax - win.winMin) / Double(CHART_DAY)
            let bw = min(max(CGFloat(Double(plotW) / max(spanDays, 1.0) * 0.7), 2), dayBars == nil ? 40 : 28)
            for p in pts {
                let cx = px(p.t)
                let top = py(p.value)
                if let dayBars {
                    let left = max(cx - bw / 2, CHART_LEFT_PAD)
                    let bar = CGRect(x: left, y: min(top, base), width: max(min(cx + bw / 2, w) - left, 0), height: max(abs(base - top), 1))
                    context.fill(
                        Path(roundedRect: bar, cornerRadius: min(4, bw / 4)),
                        with: .color(dayBars.onTarget(p.value) ? dayBars.color : dayBars.color.opacity(MISSED_DAY_ALPHA))
                    )
                    continue
                }
                context.fill(
                    Path(CGRect(x: cx - bw / 2, y: min(top, base), width: bw, height: max(abs(base - top), 1))),
                    with: .color(lineColor)
                )
            }
            // Over the bars, which would otherwise hide it, in a tone neither kind of bar has.
            if dayBars != nil, let target {
                var line = Path()
                line.move(to: CGPoint(x: CHART_LEFT_PAD, y: py(target)))
                line.addLine(to: CGPoint(x: w, y: py(target)))
                context.stroke(line, with: .color(toneColor(.OCHRE)), style: StrokeStyle(lineWidth: 1.5, dash: [6, 4]))
            }
        } else {
            // Break the line across long gaps (e.g. a watch taken off overnight) so we don't
            // draw a misleading jump between clusters. Threshold = max(2h, 4× the typical gap).
            let ts = pts.map { $0.t }
            let gapsList = zip(ts.dropFirst(), ts).map { $0 - $1 }.sorted()
            let medianGap = gapsList.isEmpty ? 0 : gapsList[gapsList.count / 2]
            // TWIN: web MeasurementChart.tsx / Android PersonScreen.kt.
            let gapThreshold: Int64 = grain == .day ? 129_600_000 : grain == .hour ? 5_400_000 : max(Int64(2 * 60 * 60 * 1000), medianGap * 4)
            var path = Path()
            var prevT: Int64? = nil
            for p in pts {
                let point = CGPoint(x: px(p.t), y: py(p.value))
                if prevT == nil || p.t - prevT! > gapThreshold {
                    path.move(to: point)
                } else {
                    path.addLine(to: point)
                }
                prevT = p.t
            }
            // Bucketed series: shade each bucket's EXACT min–max instead of the soft area fill,
            // so a wide window shows every excursion the mean line smooths away. One ribbon PER
            // CONTIGUOUS RUN, split on the same gap threshold as the line above — a ribbon drawn
            // straight across a gap would shade a range over a period with NO readings.
            // Twin: web MeasurementChart `bandPaths` / Android `bandRuns`.
            var bandRuns: [[ChartBand]] = []
            for b in winBands.sorted(by: { $0.t < $1.t }) {
                if let prev = bandRuns.last?.last?.t, b.t - prev <= gapThreshold {
                    bandRuns[bandRuns.count - 1].append(b)
                } else {
                    bandRuns.append([b])
                }
            }
            for run in bandRuns {
                if run.count == 1 {
                    // A lone bucket (both neighbours beyond the gap) still shows its spread — as a
                    // hairline, so an isolated day with a wide range isn't reduced to its mean.
                    let b = run[0]
                    let top = py(b.max)
                    context.fill(
                        Path(CGRect(x: px(b.t) - 1, y: top, width: 2, height: max(py(b.min) - top, 1))),
                        with: .color(lineColor.opacity(0.22))
                    )
                } else {
                    var ribbon = Path()
                    ribbon.move(to: CGPoint(x: px(run[0].t), y: py(run[0].max)))
                    for b in run.dropFirst() {
                        ribbon.addLine(to: CGPoint(x: px(b.t), y: py(b.max)))
                    }
                    for b in run.reversed() {
                        ribbon.addLine(to: CGPoint(x: px(b.t), y: py(b.min)))
                    }
                    ribbon.closeSubpath()
                    context.fill(ribbon, with: .color(lineColor.opacity(0.22)))
                }
            }
            // The diastolic line, under the systolic one in the muted axis colour — over the
            // readings that carry a value2, broken across gaps between THOSE readings (web
            // `line("value2")`).
            if paired {
                var path2 = Path()
                var prev2: Int64? = nil
                for p in pts {
                    guard let v2 = p.value2 else { continue }
                    let point = CGPoint(x: px(p.t), y: py(v2))
                    if prev2 == nil || p.t - prev2! > gapThreshold {
                        path2.move(to: point)
                    } else {
                        path2.addLine(to: point)
                    }
                    prev2 = p.t
                }
                context.stroke(path2, with: .color(axisColor), lineWidth: 3)
            }
            // Soft area fill under the line (the editorial chart, matching web MeasurementChart).
            if winBands.isEmpty && pts.count >= 2 {
                let baseY = py(minV)
                var area = Path()
                area.move(to: CGPoint(x: px(pts.first!.t), y: baseY))
                for p in pts { area.addLine(to: CGPoint(x: px(p.t), y: py(p.value))) }
                area.addLine(to: CGPoint(x: px(pts.last!.t), y: baseY))
                area.closeSubpath()
                context.fill(area, with: .color(lineColor.opacity(0.08)))
            }
            context.stroke(path, with: .color(lineColor), lineWidth: 3)
            // Trailing 7-day moving average overlay (smooths day-to-day noise).
            if trendLine && pts.count >= 3 {
                let window: Int64 = 7 * 24 * 60 * 60 * 1000
                var trend = Path()
                for (i, p) in pts.enumerated() {
                    var sum = 0.0
                    var c = 0
                    var j = i
                    while j >= 0 && pts[j].t >= p.t - window {
                        sum += pts[j].value
                        c += 1
                        j -= 1
                    }
                    let point = CGPoint(x: px(p.t), y: py(sum / Double(c)))
                    if i == 0 { trend.move(to: point) } else { trend.addLine(to: point) }
                }
                context.stroke(
                    trend,
                    with: .color(Color(hex: 0xFFF59E0B)),
                    style: StrokeStyle(lineWidth: 3, dash: [12, 8])
                )
            }
            // The latest point gets a marker (the editorial look) — tap selection still highlights
            // any point below — and so does a reading with a gap on both sides: no line reaches
            // it, so without a marker it is not drawn at all. A sparse chart marks every reading:
            // its one to four markers ARE the data.
            let marked = markAll ? Set(pts.indices) : Set(isolatedPoints(ts, gapThreshold) + [pts.count - 1])
            for (i, p) in pts.enumerated() where marked.contains(i) {
                let c = CGPoint(x: px(p.t), y: py(p.value))
                context.fill(Path(ellipseIn: CGRect(x: c.x - 5, y: c.y - 5, width: 10, height: 10)), with: .color(lineColor))
            }
            // A BP reading is two points, and the second needs its own marker.
            if paired {
                let seconds = pts.filter { $0.value2 != nil }
                let marked2 = markAll ? Array(seconds.indices) : isolatedPoints(seconds.map { $0.t }, gapThreshold)
                for i in marked2 {
                    guard let v2 = seconds[i].value2 else { continue }
                    let c = CGPoint(x: px(seconds[i].t), y: py(v2))
                    context.fill(Path(ellipseIn: CGRect(x: c.x - 5, y: c.y - 5, width: 10, height: 10)), with: .color(axisColor))
                }
            }
        }
        if let fitted {
            context = unclipped
            // Every value left off the fitted axis gets a small triangle on the edge it went past —
            // above points up, below points down — so a focused chart never silently drops a
            // reading. Drawn outside the clip. Twin: web edge markers, Android.
            for p in pts {
                let values: [(Double?, Color)] = [(p.value, lineColor), (paired ? p.value2 : nil, axisColor)]
                for (value, color) in values {
                    guard let v = value, v > fitted.hi || v < fitted.lo else { continue }
                    let x = px(p.t)
                    var tri = Path()
                    if v > fitted.hi {
                        tri.move(to: CGPoint(x: x, y: CHART_TOP_PAD))
                        tri.addLine(to: CGPoint(x: x - 5, y: CHART_TOP_PAD + 9))
                        tri.addLine(to: CGPoint(x: x + 5, y: CHART_TOP_PAD + 9))
                    } else {
                        tri.move(to: CGPoint(x: x, y: plotBottom))
                        tri.addLine(to: CGPoint(x: x - 5, y: plotBottom - 9))
                        tri.addLine(to: CGPoint(x: x + 5, y: plotBottom - 9))
                    }
                    tri.closeSubpath()
                    context.fill(tri, with: .color(color))
                }
            }
        }
        // Highlight the tapped point (both values of a BP reading). On a fitted axis the dot stays
        // on the plot's edge; the tooltip below still states the true value.
        func pyc(_ v: Double) -> CGFloat { fitted != nil ? py(min(max(v, minV), maxV)) : py(v) }
        if let s = selected, s < pts.count {
            let p = pts[s]
            let c = CGPoint(x: px(p.t), y: pyc(p.value))
            context.fill(Path(ellipseIn: CGRect(x: c.x - 7, y: c.y - 7, width: 14, height: 14)), with: .color(lineColor))
            if paired, let v2 = p.value2 {
                let c2 = CGPoint(x: px(p.t), y: pyc(v2))
                context.fill(Path(ellipseIn: CGRect(x: c2.x - 7, y: c2.y - 7, width: 14, height: 14)), with: .color(axisColor))
            }
        }
        if let a = dragStart, let b = dragEnd, abs(b - a) > 2 {
            context.fill(
                Path(CGRect(x: min(a, b), y: CHART_TOP_PAD, width: abs(b - a), height: plotH)),
                with: .color(dragColor)
            )
        }
    }
}
