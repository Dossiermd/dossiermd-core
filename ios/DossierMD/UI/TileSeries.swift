import Foundation

/*
 * Where the at-a-glance measurement cards get their data. A dense series used to be read in full
 * just to draw a small line. The index names every series and holds its newest readings (a small
 * history comes back whole); day buckets draw the lines it cannot. A bucket is never a headline:
 * it has no reading identity and cannot pair a systolic with its own diastolic.
 * TWIN: web lib/tileSeries.ts ↔ Android ui/TileSeries.kt.
 */

/// The server's default `GET /measurements` window, which the raw cards have always read.
let tileWindowDays: Double = 90

/// Leaves the raw fallback and its saved copy room inside `OfflinePolicy.readDeadline`.
private let tileBucketsDeadline: TimeInterval = 6

private let daySeconds: TimeInterval = 86_400

/// One line per series; a custom series with two units is two scales. The bucket's half of
/// `measurementComputationKey`.
func tileSeriesKey(_ d: MeasurementDailyOut) -> String {
    guard d.metric_type == "other" else { return d.metric_type }
    let custom = d.custom_metric ?? ""
    let series = custom.isEmpty ? d.metric_type : promotedMetricFor(custom) ?? "other:\(custom)"
    return series + "\u{001f}\(d.unit ?? "")"
}

/// The inclusive UTC dates of the last `tileWindowDays` days.
func tileFetchWindow(_ now: Date = Date()) -> (start: String, end: String) {
    let utc = TimeZone(secondsFromGMT: 0)!
    return (isoDate(now.addingTimeInterval(-tileWindowDays * daySeconds), in: utc), isoDate(now, in: utc))
}

/// Can the buckets draw every line?
func tileBucketsDraw(_ coverage: RollupCoverage?, _ days: [MeasurementDailyOut]) -> Bool {
    canRenderBuckets(coverage) && coverage?.truncated != true && !days.contains { $0.mixed_units }
}

struct TileLine: Equatable {
    let values: [Double]
    let count: Int
    let excluded: Int
}

/// One series' line from its day buckets; `count` and `excluded` describe the whole window, as a
/// raw line's do. `unit` is the account's display unit, or nil to keep the bucket's own.
func bucketTileLine(_ days: [MeasurementDailyOut], _ latest: MeasurementOut, _ unit: String?) -> TileLine {
    let key = measurementComputationKey(latest)
    let cumulative = isCumulativeMetric(latest.metric_type, latest.custom_metric)
    let own = days.filter { tileSeriesKey($0) == key }.sorted { $0.day < $1.day }
    let shown = own.compactMap { d in unit.map { measurementDailyForDisplay(d, $0) } ?? d }
    return TileLine(
        values: shown.compactMap { bucketToPoint($0, cumulative: cumulative)?.value },
        count: own.reduce(0) { $0 + $1.n_total },
        excluded: own.reduce(0) { $0 + $1.excluded_unconvertible }
    )
}

/// One person's readings for the cards that draw every series.
struct PersonReadings: Equatable {
    /// Every reading when `days` is nil; else each series' first and newest ones.
    var readings: [MeasurementOut]
    /// Day buckets for the lines `readings` cannot draw; empty when neither they nor the raw
    /// window could be read, so only latest figures are shown.
    var days: [MeasurementDailyOut]? = nil
}

/// Where a card's chart may stamp its buckets. A UTC day's midday can fall past the account's next
/// midnight, where the chart stops, so the newest day would not be drawn. TWIN: Android ui/TileSeries.kt.
func cardBucketWindow(zone: TimeZone = displayZone(), now: Date = Date()) -> MeasurementWindow {
    measurementFetchBounds(TimeRangeSel(preset: "all"), zone: zone, now: now)
}

/// A card's chart point for a bucket. A day's total stands on its own date, or two UTC days would be
/// added into one local day; only what the account's today already holds of tomorrow's joins it. TWIN: Android ui/TileSeries.kt.
func cardBucketPoint(_ d: MeasurementDailyOut, cumulative: Bool, zone: TimeZone = displayZone(), now: Date = Date()) -> MeasurementOut? {
    // An hour has begun, so it is never past the chart's edge.
    if d.grain == "hour" { return bucketToPoint(d, cumulative: cumulative) }
    guard var point = bucketToPoint(d, cumulative: cumulative, within: cardBucketWindow(zone: zone, now: now)) else { return nil }
    if cumulative {
        // West of UTC the newest UTC day may be the account's tomorrow; what it holds belongs to today.
        let day = min(d.day, isoDate(now, in: zone))
        let own = measurementFetchBounds(TimeRangeSel(preset: "custom", start: day, end: day), zone: zone, now: now)
        point.measured_at = ISO8601DateFormatter().string(from: own.startInstant.addingTimeInterval(12 * 3600))
    }
    return point
}

/// The window a bucketed card draws by the hour, or nil for days: a short one, whose days are too few
/// points for a trend, and any window of day totals, which only hours can cut at the account's midnight.
/// TWIN: Android ui/TileSeries.kt.
func cardHourWindow(_ shown: MeasurementWindow?, cumulative: Bool) -> MeasurementWindow? {
    guard let shown else { return nil }
    if cumulative { return clampMeasurementWindow(shown, maxDays: hourMaxDays) }
    return (shown.calendarDays ?? Int.max) <= rawMaxDays ? shown : nil
}

/// The inclusive UTC dates `window` touches.
private func utcDates(_ window: MeasurementWindow) -> (start: String, end: String) {
    let utc = TimeZone(identifier: "UTC")!
    return (isoDate(window.startInstant, in: utc), isoDate(window.endExclusiveInstant.addingTimeInterval(-0.001), in: utc))
}

/// One dense series' hour buckets over `window` (`cardHourWindow`); nil when they cannot draw it, empty when it holds nothing. TWIN: Android ui/TileSeries.kt.
func hourBuckets(_ api: ApiService, _ familyId: String, _ latest: MeasurementOut, _ window: MeasurementWindow) async throws -> [MeasurementDailyOut]? {
    let dates = utcDates(window)
    let daily = try await api.measurementsDaily(
        familyId, memberId: latest.member_id, metricType: latest.metric_type, customMetric: latest.custom_metric, grain: "hour",
        start: dates.start, end: dates.end
    )
    let key = measurementComputationKey(latest)
    // The request is whole UTC dates: an hour before the window would draw a part of a day as its total.
    let own = daily.days.filter { tileSeriesKey($0) == key && bucketWithin($0, window) }
    return tileBucketsDraw(daily.coverage, own) ? own : nil
}

/// How one bucketed series' chart is drawn over the shown window: its `readings`, else its `hours` (empty: it holds nothing), else
/// the day buckets the card already has (both nil). TWIN: Android ui/TileSeries.kt.
struct CardLine {
    var readings: [MeasurementOut]? = nil
    var hours: [MeasurementDailyOut]? = nil
}

/// Readings when the window holds few enough of them (`shouldPromoteToRaw`: a daily weight is not an
/// hourly mean), hours where `cardHourWindow` asks for them. `days` are the series' own buckets for the
/// last `tileWindowDays` days, so an older window is read by the hour to count it. Pass `rawApi`: the saved
/// copy is thinned. The server's refusal is thrown, never drawn over.
/// TWIN: Android ui/TileSeries.kt.
func cardLine(_ api: ApiService, _ familyId: String, _ latest: MeasurementOut, _ days: [MeasurementDailyOut],
              _ shown: MeasurementWindow, cumulative: Bool, now: Date = Date()) async throws -> CardLine {
    let window = clampMeasurementWindow(shown, maxDays: Int(tileWindowDays))
    let dates = utcDates(window)
    let key = measurementComputationKey(latest)
    // Without the readings, the buckets are drawn and named as buckets.
    func readings(maxPoints: Int? = rawPromoteMaxReadings) async throws -> [MeasurementOut]? {
        let rows = try await unlessRefused {
            try await api.measurements(familyId, memberId: latest.member_id, metricType: latest.metric_type,
                                       customMetric: latest.custom_metric, start: window.start, end: window.end,
                                       maxPoints: maxPoints, tz: window.tz)
        }
        let own = (rows ?? []).filter { measurementComputationKey($0) == key }.sorted { $0.measured_at < $1.measured_at }
        return own.isEmpty ? nil : own
    }
    let held = dates.start >= tileFetchWindow(now).start
    let few = held && shouldPromoteToRaw(days.filter { $0.day >= dates.start && $0.day <= dates.end })
    if few, let rows = try await readings() { return CardLine(readings: rows) }
    // Where midnight is not on the hour (India), no bucket ends with the day: its total needs every reading.
    let offTheHour = [window.startInstant, window.endExclusiveInstant].contains { Int($0.timeIntervalSince1970) % 3600 != 0 }
    if cumulative, offTheHour, let rows = try await readings(maxPoints: nil) { return CardLine(readings: rows) }
    // Without the hours, the day buckets are drawn and named as days.
    var hours: [MeasurementDailyOut]? = nil
    if let hourWindow = held ? cardHourWindow(shown, cumulative: cumulative) : window {
        let read = try await unlessRefused { try await hourBuckets(api, familyId, latest, hourWindow) }
        hours = read ?? nil
    }
    if !few, let hours, shouldPromoteToRaw(hours), let rows = try await readings() { return CardLine(readings: rows) }
    // The card's own days say nothing about an older window.
    if !held && hours == nil { throw URLError(.cannotLoadFromNetwork) }
    return CardLine(hours: held && hours?.isEmpty == true ? nil : hours)
}

/// `work`'s answer, or nil when it failed for any reason but the server's refusal: signed out, not
/// allowed, or a reading that can't be opened is an answer, not a reason to draw something else.
private func unlessRefused<T: Sendable>(_ work: @escaping @Sendable () async throws -> T) async throws -> T? {
    do {
        return try await OfflinePolicy.withDeadline(tileBucketsDeadline, work)
    } catch {
        if Task.isCancelled || error is CancellationError { throw CancellationError() }
        if let api = error as? ApiError, [401, 403, 409].contains(api.status) { throw error }
        return nil
    }
}

/// The buckets a series' line needs, or nil when `rows` already holds every one of its readings.
/// TWIN: Android ui/TileSeries.kt.
func lineDays(_ rows: [MeasurementOut], _ days: [MeasurementDailyOut]?) -> [MeasurementDailyOut]? {
    guard let days, let first = rows.first else { return nil }
    let key = measurementComputationKey(first)
    let own = days.filter { tileSeriesKey($0) == key }
    let total = own.reduce(0) { $0 + $1.n_total }
    return total >= 1 && total <= rows.count ? nil : own
}

/// What a card says where a series' line could not be read. TWIN: Android ui/TileSeries.kt.
let LINE_UNAVAILABLE = "The trend isn't available right now. Open Measurements to see it."
/// Time in range needs every reading, and the saved copy is thinned. TWIN: Android ui/TileSeries.kt.
let GLUCOSE_NEEDS_CONNECTION = "Individual glucose analytics need a connection."
/// A bucketed cumulative tile whose latest day has no delivered total. TWIN: web MeasurementSparklines.
let DAY_TOTAL_UNAVAILABLE = "Latest total unavailable in this window"

/// Does the index's 90 days hold all of this window? A longer or earlier one needs the raw read.
func indexHolds(_ window: MeasurementWindow, now: Date = Date()) -> Bool {
    window.startInstant >= now.addingTimeInterval(-tileWindowDays * daySeconds) && window.endExclusiveInstant >= now
}

extension DossierMDRepository {
    /// Day buckets that can draw every line of `start`...`end`, or nil when they can't be used.
    func tileBuckets(_ familyId: String, _ memberId: String, start: String, end: String) async throws -> [MeasurementDailyOut]? {
        do {
            let api = self.api
            guard let daily = try await OfflinePolicy.withDeadline(tileBucketsDeadline, {
                try await api.measurementsDaily(familyId, memberId: memberId, grain: "day", start: start, end: end)
            }) else { return nil }
            return tileBucketsDraw(daily.coverage, daily.days) ? daily.days : nil
        } catch {
            if Task.isCancelled || error is CancellationError { throw CancellationError() }
            return nil
        }
    }

    /// The person page's one measurements read. The raw 90-day window is read only when the index
    /// is not whole and the buckets cannot draw (an unbuilt, rebuilding or truncated cache, mixed
    /// units, a failed read). TWIN: Android ui/TileSeries.kt `personReadings`.
    func personReadings(_ familyId: String, _ memberId: String) async throws -> PersonReadings {
        let started = Date()
        let index = try await api.measurementIndex(familyId, memberId: memberId)
        if index.complete { return PersonReadings(readings: index.readings) }
        let window = tileFetchWindow()
        if let days = try await tileBuckets(familyId, memberId, start: window.start, end: window.end) {
            return PersonReadings(readings: index.readings, days: days)
        }
        let left = OfflinePolicy.readDeadline - 1 - Date().timeIntervalSince(started)
        do {
            if let raw = try await OfflinePolicy.withDeadline(max(left, 0.001), { try await self.measurements(familyId, memberId) }) {
                return PersonReadings(readings: raw)
            }
        } catch {
            if Task.isCancelled || error is CancellationError { throw CancellationError() }
            if let api = error as? ApiError, [401, 403, 409].contains(api.status) { throw error }
        }
        return PersonReadings(readings: index.readings, days: [])
    }
}
