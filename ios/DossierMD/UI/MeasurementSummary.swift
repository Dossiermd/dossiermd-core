import Foundation

// The one pure presentation adapter over the server's complete window summary
// (SeriesSummaryOut). It checks a response belongs to the scope on screen, projects it for
// display and classifies single observations against the response's SERVER-RESOLVED range.
// It never reduces readings into a statistic and never resolves a band locally.
//
// TWIN: web lib/measurementSummary.ts ↔ Android ui/MeasurementSummary.kt (same copy, scope rules
// and classifier). Python authority: app/services/measurement_policy.py classify_component /
// classify_range.

let SUMMARY_POLICY_VERSION = 1
let SUMMARY_CANONICAL_VERSION = 1

let SUMMARY_UNAVAILABLE = "Measurement summary unavailable."
let SUMMARY_UNAVAILABLE_OFFLINE = "Summary unavailable offline for this window"
let SUMMARY_UNSUPPORTED = "This summary version is not supported."
let SUMMARY_SPARSE = "More readings are needed. GMI, variability and range shares appear from 5 readings in this window."
let SUMMARY_ESTIMATE = "Estimate from logged readings"
let SUMMARY_TIME_WEIGHTED = "Time-weighted between readings; each gap contributes at most 30 minutes."
let SUMMARY_SHARE_OF_READINGS = "Share of readings"
let SUMMARY_SHARE_OF_LOGGED_DAYS = "Share of logged days"
let SUMMARY_CONSENSUS_BANDS = "Consensus bands"
let SUMMARY_NOT_COMPARABLE = "Not enough data to compare these windows."
let SUMMARY_STAGE2_READING = "Reading in the stage 2 range"
let SUMMARY_BP_TARGET_PROMPT = "Set a personal blood pressure target with your clinician."

/// `Latest reading · {date/time}` — the caller formats the instant in the account format.
func latestReadingLabel(_ formattedDateTime: String) -> String { "Latest reading · \(formattedDateTime)" }

/// `14-day average · {start}–{end} · per reading` (`per logged day` for daily totals).
func windowAverageLabel(_ formattedStart: String, _ formattedEnd: String, dailyTotal: Bool = false) -> String {
    "14-day average · \(formattedStart)–\(formattedEnd) · \(dailyTotal ? "per logged day" : "per reading")"
}

struct SummaryScope {
    let memberId: String
    let metric: String
    let customMetric: String?
    /// Exact custom subseries unit; the canonical unit for known metrics.
    let unit: String?
    let window: MeasurementWindow
    let histBins: Int
    let agpSlots: Int
}

/// Label-only, capture and non-glucose analytics read hist 12 / AGP 0; glucose analytics adds AGP 48.
let SUMMARY_HIST_BINS = 12
let SUMMARY_AGP_SLOTS = 48

/// The canonical unit of a known metric, or the custom subseries' own unit. TWIN: web `summaryUnitFor`.
func summaryUnitFor(_ metric: String, _ customUnit: String?) -> String? {
    metric == "other" ? (customUnit ?? "") : MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit
}

func summaryScope(
    _ memberId: String, _ metric: String, _ customMetric: String?, _ customUnit: String?,
    _ window: MeasurementWindow, histBins: Int = SUMMARY_HIST_BINS, agpSlots: Int = 0
) -> SummaryScope {
    SummaryScope(memberId: memberId, metric: metric, customMetric: customMetric,
                 unit: summaryUnitFor(metric, customUnit), window: window, histBins: histBins, agpSlots: agpSlots)
}

/// Pick this scope's series out of the endpoint's array (exact unit for a custom series).
func selectScopeSummary(_ rows: [SeriesSummaryOut]?, _ scope: SummaryScope) -> SeriesSummaryOut? {
    rows?.first {
        $0.member_id == scope.memberId && $0.metric_type == scope.metric &&
            $0.custom_metric == scope.customMetric && $0.unit == scope.unit
    }
}

/// One account day as a window, for a capture's proposed instant; nil when unparsable.
func accountDayWindow(_ iso: String, _ zone: TimeZone) -> MeasurementWindow? {
    guard let ms = isoMillis(iso) else { return nil }
    let day = isoDate(Date(timeIntervalSince1970: TimeInterval(ms) / 1000), in: zone)
    return measurementFetchBounds(TimeRangeSel(preset: "custom", start: day, end: day), zone: zone)
}

/// The label-only policy scope for a capture draft (its person, series and proposed day).
func captureScope(_ draft: CaptureDraft, _ zone: TimeZone) -> SummaryScope? {
    accountDayWindow(draft.measuredAt, zone).map { summaryScope(draft.memberId, draft.metric, draft.customMetric, draft.unit, $0) }
}

/// The visible-span scope for rows of ONE series: their oldest to newest account dates.
func visibleSpanScope(_ rows: [MeasurementOut], _ zone: TimeZone) -> SummaryScope? {
    guard let first = rows.first else { return nil }
    let dates = rows.compactMap { isoMillis($0.measured_at) }
        .map { isoDate(Date(timeIntervalSince1970: TimeInterval($0) / 1000), in: zone) }.sorted()
    guard let low = dates.first, let high = dates.last else { return nil }
    let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: low, end: high), zone: zone)
    return summaryScope(first.member_id, first.metric_type, first.custom_metric, first.unit, window)
}

/// The series identity rows are grouped by for per-reading policy reads.
func summarySeriesKey(_ m: MeasurementOut) -> String {
    "\(m.member_id)|\(m.metric_type)|\(m.custom_metric ?? "")|\(m.metric_type == "other" ? (m.unit ?? "") : "")"
}

enum SummaryState: Equatable {
    case ready(SeriesSummaryOut)
    case unavailable(String)
    case unsupported(String)
}

private func millis(_ date: Date) -> Int64 { Int64((date.timeIntervalSince1970 * 1000).rounded()) }

private func summaryMillis(_ iso: String?) -> Int64? {
    guard let iso else { return nil }
    return isoMillis(iso)
}

/// A response is interpretable only for the exact scope that asked for it: same person, series,
/// unit, both requested instants and zone, known versions and `complete == true`. Observation
/// start/end are facts, not the request — they are never compared here.
func summaryForScope(_ summary: SeriesSummaryOut?, _ scope: SummaryScope) -> SummaryState {
    guard let summary, let policy = summary.policy_version, let canonical = summary.canonical_version else {
        return .unavailable(SUMMARY_UNAVAILABLE)
    }
    if policy != SUMMARY_POLICY_VERSION || canonical != SUMMARY_CANONICAL_VERSION { return .unsupported(SUMMARY_UNSUPPORTED) }
    guard summary.complete,
          summary.member_id == scope.memberId, summary.metric_type == scope.metric,
          summary.custom_metric == scope.customMetric, summary.unit == scope.unit,
          summary.tz == scope.window.tz,
          summaryMillis(summary.window_start) == millis(scope.window.startInstant),
          summaryMillis(summary.window_end_exclusive) == millis(scope.window.endExclusiveInstant)
    else { return .unavailable(SUMMARY_UNAVAILABLE) }
    return .ready(summary)
}

/// Display-only projection (never stored as a canonical DTO): absolute values, range edges,
/// profile and histogram convert once; spreads and deltas scale without an offset; percentages,
/// GMI, CV, counts, timestamps and codes stay. Nil when a supplied number cannot be shown.
/// Consensus tables stay per unit. A custom series or the canonical unit returns the input.
func summaryForDisplay(_ summary: SeriesSummaryOut, _ displayUnit: String) -> SeriesSummaryOut? {
    let metric = summary.metric_type
    guard metric != "other", let to = normaliseMeasurementUnit(metric, displayUnit),
          to != normaliseMeasurementUnit(metric, summary.unit) else { return summary }
    var failed = false
    func conv(_ v: Double?, _ kind: String = "value", from: String? = nil) -> Double? {
        guard let v else { return nil }
        guard let out = metricValueOrNull(metric, v, from ?? summary.unit, to, kind) else { failed = true; return v }
        return out
    }
    func convD(_ v: Double, _ kind: String = "value") -> Double { conv(v, kind) ?? v }
    var out = summary
    out.unit = to
    out.mean = conv(summary.mean); out.min = conv(summary.min); out.max = conv(summary.max)
    out.first = conv(summary.first); out.last = conv(summary.last); out.median = conv(summary.median)
    out.p25 = conv(summary.p25); out.p75 = conv(summary.p75)
    out.sd = conv(summary.sd, "spread"); out.sd_population = conv(summary.sd_population, "spread")
    out.histogram = summary.histogram.map { var b = $0; b.lo = convD(b.lo); b.hi = convD(b.hi); return b }
    out.by_hour = summary.by_hour.map { var h = $0; h.mean = convD(h.mean); return h }
    out.by_weekday = summary.by_weekday.map { var w = $0; w.mean = convD(w.mean); return w }
    out.profile = summary.profile.map {
        var p = $0; p.p5 = conv(p.p5); p.p25 = conv(p.p25); p.p50 = conv(p.p50); p.p75 = conv(p.p75); p.p95 = conv(p.p95); return p
    }
    if var v = summary.value2 {
        v.mean = convD(v.mean); v.min = convD(v.min); v.max = convD(v.max); v.first = convD(v.first); v.last = convD(v.last)
        v.median = conv(v.median); v.p25 = conv(v.p25); v.p75 = conv(v.p75)
        v.sd = conv(v.sd, "spread"); v.sd_population = conv(v.sd_population, "spread")
        v.histogram = v.histogram.map { var b = $0; b.lo = convD(b.lo); b.hi = convD(b.hi); return b }
        v.by_hour = v.by_hour.map { var h = $0; h.mean = convD(h.mean); return h }
        v.by_weekday = v.by_weekday.map { var w = $0; w.mean = convD(w.mean); return w }
        if var t = v.trend { t.delta = convD(t.delta, "spread"); v.trend = t }
        out.value2 = v
    }
    if var r = summary.resolved_range {
        let from = r.unit ?? summary.unit
        r.low = conv(r.low, from: from); r.high = conv(r.high, from: from); r.target = conv(r.target, from: from)
        r.value2_low = conv(r.value2_low, from: from); r.value2_high = conv(r.value2_high, from: from)
        r.unit = to
        out.resolved_range = r
    }
    if var l = summary.latest { l.value = convD(l.value); l.value2 = conv(l.value2); out.latest = l }
    if var t = summary.trend { t.delta = convD(t.delta, "spread"); out.trend = t }
    out.verdicts = summary.verdicts.map { var v = $0; v.value = conv(v.value); v.value2 = conv(v.value2); return v }
    if var u = summary.urgency { u.value = conv(u.value); u.value2 = conv(u.value2); out.urgency = u }
    // Band edges follow the display unit; counts, seconds and inclusivity are facts and stay.
    out.bands = summary.bands.map {
        var b = $0; let from = b.unit ?? summary.unit
        b.lo = conv(b.lo, from: from); b.hi = conv(b.hi, from: from); b.unit = to; return b
    }
    // Cumulative metrics have no affine offset, so totals and spreads scale only.
    if var d = summary.daily_totals {
        d.mean = convD(d.mean); d.min = convD(d.min); d.max = convD(d.max); d.first = convD(d.first); d.last = convD(d.last)
        d.median = conv(d.median); d.p25 = conv(d.p25); d.p75 = conv(d.p75)
        d.total = convD(d.total, "spread"); d.sd = conv(d.sd, "spread"); d.sd_population = conv(d.sd_population, "spread")
        d.histogram = d.histogram.map { var b = $0; b.lo = convD(b.lo); b.hi = convD(b.hi); return b }
        d.by_weekday = d.by_weekday.map { var w = $0; w.mean = convD(w.mean); return w }
        out.daily_totals = d
    }
    return failed ? nil : out
}

/// The share-method caption for a response's `range_method`; nil when unavailable.
func summaryMethodLabel(_ method: String?) -> String? {
    switch method {
    case "time_weighted_linear_gap_capped_30m": return SUMMARY_TIME_WEIGHTED
    case "per_reading": return SUMMARY_SHARE_OF_READINGS
    case "per_account_day": return SUMMARY_SHARE_OF_LOGGED_DAYS
    default: return nil
    }
}

/// Python `component_reference_reason`: why a component cannot be classified, or nil.
func componentReferenceReason(_ range: ResolvedRangeOut, _ field: String) -> String? {
    let second = field == "value2"
    let states = second ? [range.states.value2_low, range.states.value2_high] : [range.states.low, range.states.high]
    if states.contains("unavailable") { return "reference_unavailable" }
    let low = second ? range.value2_low : range.low
    let high = second ? range.value2_high : range.high
    // A partial override can cross the remaining fallback edge: never classify an inverted band.
    if let low, let high, low > high { return "reference_unavailable" }
    return states.contains("available") ? nil : "no_reference"
}

/// Python `component_band_complete`: the component's band has BOTH edges and can be judged.
func componentBandComplete(_ range: ResolvedRangeOut, _ field: String) -> Bool {
    let second = field == "value2"
    let low = second ? range.value2_low : range.low
    let high = second ? range.value2_high : range.high
    return componentReferenceReason(range, field) == nil && low != nil && high != nil
}

/// Python `classify_component` (B3, user-owned ranges): a verdict against the person's own edges only.
/// "normal" (within) needs BOTH edges; with one edge only the outside direction is reported (above the
/// high / below the low), otherwise there is no verdict. A blank side is "no limit stated", never an
/// invitation to assume one. An available edge is included.
func classifyComponent(_ value: Double, _ range: ResolvedRangeOut, _ field: String) -> String? {
    guard value.isFinite, componentReferenceReason(range, field) == nil else { return nil }
    let second = field == "value2"
    let low = second ? range.value2_low : range.low
    let high = second ? range.value2_high : range.high
    if let high, value > high { return "high" }
    if let low, value < low { return "low" }
    return low != nil && high != nil ? "normal" : nil
}

/// Python `classify_range`: high wins a split. `paired` forces a two-value metric (blood pressure):
/// "normal" then needs BOTH pairs. Left nil it is inferred from the range (a diastolic edge present),
/// as before. A failed conversion / inverted band on either pair is never judged.
func classifyRange(_ value: Double, _ value2: Double?, _ range: ResolvedRangeOut, paired: Bool? = nil) -> String? {
    let isPaired = paired ?? (range.states.value2_low != "absent" || range.states.value2_high != "absent")
    if !isPaired { return classifyComponent(value, range, "value") }
    if componentReferenceReason(range, "value") == "reference_unavailable"
        || componentReferenceReason(range, "value2") == "reference_unavailable" { return nil }
    let primary = classifyComponent(value, range, "value")
    let secondary = value2.flatMap { classifyComponent($0, range, "value2") }
    if primary == "high" || secondary == "high" { return "high" }
    if primary == "low" || secondary == "low" { return "low" }
    return primary == "normal" && secondary == "normal" ? "normal" : nil
}

private func inWindow(_ iso: String, _ s: SeriesSummaryOut) -> Bool {
    guard let t = isoMillis(iso), let start = summaryMillis(s.window_start), let end = summaryMillis(s.window_end_exclusive) else { return false }
    return t >= start && t < end
}

private func sameSeries(_ memberId: String, _ metric: String, _ custom: String?, _ s: SeriesSummaryOut) -> Bool {
    memberId == s.member_id && metric == s.metric_type && custom == s.custom_metric
}

/// One saved observation against the delivered canonical policy (never a display-projected
/// summary). Nil means the label is unavailable. A cumulative series is nil too: its band is a
/// per-DAY total (server basis "daily_total"), and one logged amount is not a day's total.
func readingStatus(_ reading: MeasurementOut, _ policyState: SummaryState) -> String? {
    guard case .ready(let s) = policyState, let range = s.resolved_range,
          !isCumulativeMetric(reading.metric_type, reading.custom_metric), s.daily_totals == nil,
          sameSeries(reading.member_id, reading.metric_type, reading.custom_metric, s), inWindow(reading.measured_at, s),
          let c = measurementForComputation(reading) else { return nil }
    let unitMatches = s.metric_type == "other" ? (c.unit ?? "") == (s.unit ?? "") : c.unit == range.unit
    guard unitMatches else { return nil }
    return classifyRange(c.value, c.value2, range, paired: reading.metric_type == "blood_pressure")
}

struct CaptureDraft {
    let memberId: String
    let metric: String
    let customMetric: String?
    let unit: String?
    let measuredAt: String
    let value: Double
    let value2: Double?
}

/// An unsaved draft against the same validated canonical policy; never joins saved rows.
/// Nil for a cumulative series, whose band is a per-day total (see `readingStatus`).
func captureStatus(_ draft: CaptureDraft, _ policyState: SummaryState) -> String? {
    guard case .ready(let s) = policyState, let range = s.resolved_range,
          !isCumulativeMetric(draft.metric, draft.customMetric), s.daily_totals == nil,
          sameSeries(draft.memberId, draft.metric, draft.customMetric, s), inWindow(draft.measuredAt, s) else { return nil }
    if draft.metric == "other" && (draft.unit ?? "") != (s.unit ?? "") { return nil }
    let to = range.unit ?? s.unit
    func convert(_ v: Double) -> Double? {
        if case .ok(let out) = convertMetricValueChecked(draft.metric, v, draft.unit, to) { return out }
        return nil
    }
    guard let value = convert(draft.value) else { return nil }
    var value2: Double?
    if let entered = draft.value2 {
        guard let converted = convert(entered) else { return nil }
        value2 = converted
    }
    return classifyRange(value, value2, range, paired: draft.metric == "blood_pressure")
}

enum SummaryComparison: Equatable {
    case ready(current: Double, previous: Double, delta: Double)
    case insufficient
}

private func accountDays(_ s: SeriesSummaryOut) -> Int? {
    guard let zone = TimeZone(identifier: s.tz), let a = summaryMillis(s.window_start), let b = summaryMillis(s.window_end_exclusive) else { return nil }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    let start = calendar.startOfDay(for: Date(timeIntervalSince1970: TimeInterval(a) / 1000))
    let end = calendar.startOfDay(for: Date(timeIntervalSince1970: TimeInterval(b) / 1000))
    return calendar.dateComponents([.day], from: start, to: end).day
}

/// Two adjacent, equally sized account-calendar windows of one series under one policy.
/// Delta is `current - previous` (never a relative change); anything else is insufficient.
func compareMeasurementSummaries(_ current: SeriesSummaryOut?, _ previous: SeriesSummaryOut?, _ basis: String) -> SummaryComparison {
    guard let current, let previous else { return .insufficient }
    for s in [current, previous] where !s.complete || s.policy_version != SUMMARY_POLICY_VERSION ||
        s.canonical_version != SUMMARY_CANONICAL_VERSION || s.analytics_tier != "full" {
        return .insufficient
    }
    guard current.member_id == previous.member_id, current.metric_type == previous.metric_type,
          current.custom_metric == previous.custom_metric, current.unit == previous.unit, current.tz == previous.tz,
          let end = summaryMillis(previous.window_end_exclusive), end == summaryMillis(current.window_start),
          let days = accountDays(current), days == accountDays(previous) else { return .insufficient }
    let a: Double?
    let b: Double?
    if basis == "window_mean" {
        a = current.daily_totals?.mean ?? current.mean
        b = previous.daily_totals?.mean ?? previous.mean
    } else {
        guard current.range_method == previous.range_method,
              current.percentages?.denominator_unit == previous.percentages?.denominator_unit,
              current.resolved_range == previous.resolved_range else { return .insufficient }
        a = current.percentages?.within
        b = previous.percentages?.within
    }
    guard let a, let b, a.isFinite, b.isFinite else { return .insufficient }
    return .ready(current: a, previous: b, delta: a - b)
}
