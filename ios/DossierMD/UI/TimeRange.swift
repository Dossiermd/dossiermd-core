import SwiftUI

// Twin of `web/src/lib/timeRange.ts` + `web/src/components/TimeRangeChips.tsx` (Android
// ui/TimeRange.kt) — the ONE shared time-range model & selector for every chart/analytics
// window (7D / 14D / 30D / 90D / 1Y / All + a custom date range), so the glucose card, sleep,
// nutrition, exercise, and measurements screens all offer the SAME selector. Keep in lockstep
// with the web file — the preset day counts are the `rangeFetchBounds` twin.
//
// Civil dates ride as ISO "YYYY-MM-DD" strings (the LocalDate substitution): lexicographic
// comparison IS chronological for that shape, and day arithmetic runs on a fixed UTC calendar
// so DST can never shift a day.

struct TimeRangeSel: Equatable, Hashable {
    var preset: String = "30d" // 7d | 14d | 30d | 90d | 1y | all | custom
    var start: String? = nil // YYYY-MM-DD, only when preset == "custom"
    var end: String? = nil
}

struct RangePreset {
    let key: String
    let label: String
    let days: Int64?
}

let TIME_RANGE_PRESETS: [RangePreset] = [
    RangePreset(key: "7d", label: "7D", days: 7),
    RangePreset(key: "14d", label: "14D", days: 14),
    RangePreset(key: "30d", label: "30D", days: 30),
    RangePreset(key: "90d", label: "90D", days: 90),
    RangePreset(key: "1y", label: "1Y", days: 365),
    RangePreset(key: "all", label: "All", days: nil),
]

let DEFAULT_RANGE = TimeRangeSel(preset: "30d")

// -- Civil-date helpers (fixed UTC calendar; ISO "YYYY-MM-DD" in/out) --

private let rangeCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

private func civilDate(_ iso: String) -> Date? {
    let parts = iso.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
          (1...12).contains(m), (1...31).contains(d)
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    return rangeCalendar.date(from: comps)
}

private func civilIso(_ date: Date) -> String {
    let c = rangeCalendar.dateComponents([.year, .month, .day], from: date)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

func minusDays(_ iso: String, _ days: Int64) -> String {
    guard let d = civilDate(iso),
          let shifted = rangeCalendar.date(byAdding: .day, value: -Int(days), to: d)
    else { return iso }
    return civilIso(shifted)
}

// rangeDaysBetween (not daysBetween): CycleScreen.swift has an internal daysBetween with the
// same parameters and a non-optional return — return-type-only overloads make calls ambiguous.
private func rangeDaysBetween(_ startIso: String, _ endIso: String) -> Int? {
    guard let s = civilDate(startIso), let e = civilDate(endIso) else { return nil }
    return rangeCalendar.dateComponents([.day], from: s, to: e).day
}

// Measurement-only half-open UTC window. TWIN: web timeRange.ts ↔ Android ui/TimeRange.kt.
struct MeasurementWindow {
    let start: String
    let end: String
    let tz: String
    let startDate: String
    let endDate: String
    let calendarDays: Int?
    let startInstant: Date
    let endExclusiveInstant: Date
    func contains(_ instant: Date) -> Bool { instant >= startInstant && instant < endExclusiveInstant }
}

private func measurementDates(_ start: String, _ end: String, _ zone: TimeZone, all: Bool = false) -> MeasurementWindow {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    func midnight(_ iso: String) -> Date {
        let parts = iso.split(separator: "-").map { Int($0)! }
        return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))!
    }
    let first = midnight(start)
    // Advance the civil date before resolving its midnight: a midnight gap can normalise
    // the selected date to 01:00, which must not carry into the following day.
    let nextDate = rangeCalendar.date(byAdding: .day, value: 1, to: civilDate(end)!)!
    let after = midnight(civilIso(nextDate))
    let f = ISO8601DateFormatter()
    return MeasurementWindow(start: f.string(from: first), end: f.string(from: after), tz: zone.identifier,
        startDate: start, endDate: end, calendarDays: all ? nil : rangeDaysBetween(start, end)! + 1,
        startInstant: first, endExclusiveInstant: after)
}

func measurementFetchBounds(_ sel: TimeRangeSel, zone: TimeZone = displayZone(), now: Date = Date()) -> MeasurementWindow {
    if sel.preset == "custom" {
        let start = sel.start!, end = sel.end! // Callers validate custom fields before resolving.
        return measurementDates(min(start, end), max(start, end), zone)
    }
    let today = isoDate(now, in: zone)
    let days = TIME_RANGE_PRESETS.first { $0.key == sel.preset }?.days
    return measurementDates(days.map { minusDays(today, $0 - 1) } ?? "1900-01-01", today, zone, all: days == nil)
}

/// Editable custom dates may be incomplete. TWIN: Android editableMeasurementWindow.
func validMeasurementRange(_ sel: TimeRangeSel) -> Bool {
    sel.preset != "custom" || [sel.start, sel.end].allSatisfy { value in
        guard let value, value.range(of: #"^\d{4}-\d{2}-\d{2}$"#, options: .regularExpression) != nil,
              let date = civilDate(value) else { return false }
        return civilIso(date) == value
    }
}

func editableMeasurementWindow(_ sel: TimeRangeSel, zone: TimeZone = displayZone(), now: Date = Date()) -> MeasurementWindow? {
    validMeasurementRange(sel) ? measurementFetchBounds(sel, zone: zone, now: now) : nil
}

struct MeasurementRequestBounds {
    let start: String?
    let end: String?
    let tz: String
}

/// A bound the resolver refuses — thrown, never trapped: a stamp read back from a decrypted
/// payload (a legacy naive sleep span, a "+0000" offset) must fail its read, not the app.
/// TWIN: web timeRange.ts RangeError, Android ui/TimeRange.kt's parse exception.
struct MeasurementWindowError: LocalizedError {
    var errorDescription: String? { "Choose valid measurement dates and a time zone." }
}

func measurementRequestBounds(start: String? = nil, end: String? = nil, tz: String? = nil) throws -> MeasurementRequestBounds {
    let zone: TimeZone
    if let tz, !tz.isEmpty {
        guard let named = TimeZone(identifier: tz) else { throw MeasurementWindowError() }
        zone = named
    } else { zone = displayZone() }
    func resolve(_ value: String?, end: Bool) throws -> String? {
        guard let value else { return nil }
        if value.range(of: "^\\d{4}-\\d{2}-\\d{2}$", options: .regularExpression) != nil {
            guard validMeasurementRange(TimeRangeSel(preset: "custom", start: value, end: value)) else { throw MeasurementWindowError() }
            let w = measurementDates(value, value, zone)
            return end ? w.end : w.start
        }
        guard value.range(of: "T.*(Z|[+-]\\d{2}:\\d{2})$", options: .regularExpression) != nil,
              measurementInstant(value) != nil else { throw MeasurementWindowError() }
        return value
    }
    return MeasurementRequestBounds(start: try resolve(start, end: false), end: try resolve(end, end: true), tz: zone.identifier)
}

/// Instant membership independent of the reading's stored offset. TWIN: Android measurementContains.
func measurementContains(_ value: String, _ win: MeasurementWindow) -> Bool {
    inMeasurementWindow(value, win.start, win.end)
}

func clampMeasurementWindow(_ win: MeasurementWindow, maxDays: Int) -> MeasurementWindow {
    let floor = minusDays(win.endDate, Int64(maxDays - 1))
    return win.startDate >= floor ? win : measurementDates(floor, win.endDate, TimeZone(identifier: win.tz)!)
}

private func isMidnight(_ c: DateComponents) -> Bool {
    let fields: [Int?] = [c.hour, c.minute, c.second, c.nanosecond]
    return fields.allSatisfy { $0 == 0 }
}

func measurementBucketBounds(_ win: MeasurementWindow) -> (start: String, end: String)? {
    let start = rangeCalendar.dateComponents([.hour, .minute, .second, .nanosecond], from: win.startInstant)
    let end = rangeCalendar.dateComponents([.hour, .minute, .second, .nanosecond], from: win.endExclusiveInstant)
    guard isMidnight(start), isMidnight(end) else { return nil }
    return (civilIso(win.startInstant), minusDays(civilIso(win.endExclusiveInstant), 1))
}

// -- Range model (Android/web twins) --

/// Resolve a selection to `(start, end)` ISO dates; `start == nil` means all-time.
func rangeBounds(_ sel: TimeRangeSel, today: String = isoDate()) -> (start: String?, end: String) {
    if sel.preset == "custom", let start = sel.start, let end = sel.end,
       civilDate(start) != nil, civilDate(end) != nil {
        return start <= end ? (start, end) : (end, start)
    }
    let days = TIME_RANGE_PRESETS.first { $0.key == sel.preset }?.days
    if let days {
        return (minusDays(today, days), today)
    }
    return (nil, today)
}

/// Is a calendar date (ISO "YYYY-MM-DD") within the selected range?
func inRange(_ date: String, _ sel: TimeRangeSel, today: String = isoDate()) -> Bool {
    let (start, end) = rangeBounds(sel, today: today)
    return (start == nil || date >= start!) && date <= end
}

/// Is an ISO timestamp (or date) within the selected range? Lenient on parse failure.
func inRangeInstant(_ measuredAt: String, _ sel: TimeRangeSel) -> Bool {
    // An ISO timestamp's civil date IS its first 10 chars (the Kotlin
    // OffsetDateTime.toLocalDate() / take(10) branches collapse for this shape).
    let d = String(measuredAt.prefix(10))
    guard civilDate(d) != nil else { return true }
    return inRange(d, sel)
}

/// The presets a page may auto-fit to, narrowest first. 7D is deliberately absent: auto-fit
/// only ever WIDENS a platform's default window, it never narrows what a person is shown.
let AUTO_FIT_PRESETS = ["14d", "30d", "90d", "1y", "all"]

private let FIT_DAY_MS: Int64 = 86_400_000

/// The narrowest preset at or above `floor` whose window contains the series' newest reading —
/// the window the Measurements screen opens on, so it never opens on "No readings in this
/// range" over a history that exists. `latestMs` nil (no readings known) keeps `floor`.
///
/// The boundary is deliberately one day INSIDE the preset (`days - 1`): the fetch floor is a
/// calendar date the server reads in its own zone, so a reading exactly N days old can land on
/// either side of it — auto-fit must never pick a window whose fetch then misses the reading.
/// Epoch arithmetic only, no time zones, so the twins can't disagree about a boundary.
///
/// `floor` is the platform's own default window: web opens at 14D, iOS and Android at 90D and
/// pass "90d". Twin: web `autoFitPreset` / android `autoFitPreset`.
func autoFitPreset(
    _ latestMs: Int64?,
    now: Int64 = Int64(Date().timeIntervalSince1970 * 1000),
    floor: String = "14d"
) -> String {
    let from = AUTO_FIT_PRESETS.firstIndex(of: floor) ?? 0
    guard let latestMs else { return AUTO_FIT_PRESETS[from] }
    for key in AUTO_FIT_PRESETS[from...] {
        // "all" has no day count — it always contains the reading.
        guard let days = TIME_RANGE_PRESETS.first(where: { $0.key == key })?.days else { return key }
        if latestMs >= now - (days - 1) * FIT_DAY_MS { return key }
    }
    return "all"
}

/// "in the last 30 days" / "in the last year" / "in this date range" — how an empty-window
/// message names the window it looked in. Twin: web `windowPhrase` / android `windowPhrase`.
func windowPhrase(_ sel: TimeRangeSel) -> String {
    if sel.preset == "custom" { return "in this date range" }
    if sel.preset == "1y" { return "in the last year" }
    guard let days = TIME_RANGE_PRESETS.first(where: { $0.key == sel.preset })?.days else {
        return "on record"
    }
    return "in the last \(days) days"
}

/// Does the series' newest reading PREDATE the chosen window's start? Only then is
/// the window provably empty, so only then may an empty chart say "No X readings in this window ·
/// latest … on …". A newest reading AFTER a custom range's end proves nothing: older readings can
/// still sit inside that range, hidden only by the ≤366-day fetch clamp or a coverage fallback.
/// "All" has no start, so nothing predates it. The floor is UTC midnight — where the naive
/// "…T00:00:00" fetch bound starts. Twin: android `ui/TimeRange.kt` newestPredatesWindow; web
/// MeasurementsPage computes the same test inline (`emptyWindow`).
func newestPredatesWindow(_ newestMs: Int64?, _ sel: TimeRangeSel, today: String = isoDate()) -> Bool {
    guard let newestMs, let start = rangeBounds(sel, today: today).start else { return false }
    return newestMs < dateStartMillis(start)
}

/// The button that jumps an empty window to one holding readings: "Show 90 days", "Show 1 year",
/// "Show all". Twin: web `showWindowLabel` / android `showWindowLabel`.
func showWindowLabel(_ preset: String) -> String {
    if preset == "1y" { return "Show 1 year" }
    if preset == "all" { return "Show all" }
    guard let days = TIME_RANGE_PRESETS.first(where: { $0.key == preset })?.days else {
        return "Show all"
    }
    return "Show \(days) days"
}

/// Number of days the range covers (for "last N days" fetches); nil for all/custom.
func rangeDays(_ sel: TimeRangeSel) -> Int64? {
    if sel.preset == "custom" { return nil }
    return TIME_RANGE_PRESETS.first { $0.key == sel.preset }?.days ?? nil
}

/// For day-anchored trend charts (nutrition/exercise) that need a bar count: presets → their
/// days; 1Y/All → 365; Custom → its span (capped at 366).
func trendDaysFor(_ sel: TimeRangeSel) -> Int {
    if let days = rangeDays(sel) { return Int(days) }
    if sel.preset == "custom", sel.start != nil, sel.end != nil {
        let (s, e) = rangeBounds(sel)
        if let s, let span = rangeDaysBetween(s, e) {
            return min(max(span + 1, 1), 366)
        }
    }
    return 365 // "all"
}

// -- The one shared selector --

/// The one shared selector: preset chips (7D/14D/30D/90D/1Y/All) + a "Custom" chip. Picking
/// "Custom" morphs the row **in place** into from/to date fields (with a close button to
/// return to the presets), animated. Twin of web `TimeRangeChips.tsx` / Android TimeRange.kt.
struct TimeRangeChips: View {
    let value: TimeRangeSel
    let onChange: (TimeRangeSel) -> Void
    // Remember the last non-custom preset so the close button restores it.
    @State private var lastPreset: String

    init(value: TimeRangeSel, onChange: @escaping (TimeRangeSel) -> Void) {
        self.value = value
        self.onChange = onChange
        self._lastPreset = State(initialValue: value.preset == "custom" ? "30d" : value.preset)
    }

    var body: some View {
        Group {
            if value.preset == "custom" {
                // Custom range — occupies the space the presets did, with a close button.
                HStack(alignment: .bottom, spacing: 8) {
                    DateField("From", value: value.start ?? "") { d in
                        var next = value
                        next.preset = "custom"
                        next.start = d
                        onChange(next)
                    }
                    .frame(maxWidth: .infinity)
                    DateField("To", value: value.end ?? "") { d in
                        var next = value
                        next.preset = "custom"
                        next.end = d
                        onChange(next)
                    }
                    .frame(maxWidth: .infinity)
                    Button {
                        onChange(TimeRangeSel(preset: lastPreset))
                    } label: {
                        Image(systemName: "xmark")
                            .padding(.bottom, 12)
                    }
                    .accessibilityLabel("Exit custom range")
                }
                .transition(.opacity.combined(with: .move(edge: .trailing)))
            } else {
                ChipRow(
                    options: TIME_RANGE_PRESETS.map { ($0.key, $0.label) } + [("custom", "Custom")],
                    selected: value.preset
                ) { key in
                    if key == "custom" {
                        let today = isoDate()
                        onChange(TimeRangeSel(
                            preset: "custom",
                            start: value.start ?? minusDays(today, 14),
                            end: value.end ?? today
                        ))
                    } else {
                        onChange(TimeRangeSel(preset: key))
                    }
                }
            }
        }
        .animation(.default, value: value.preset == "custom")
        .onChange(of: value.preset) { _, preset in
            if preset != "custom" { lastPreset = preset }
        }
    }
}

/// The words a [RangeMenu] shows: "90 days", never "90D". TWIN: Android `rangeMenuLabel`,
/// web `RangeMenu.tsx`.
func rangeMenuLabel(_ preset: String) -> String {
    switch preset {
    case "7d": return "7 days"
    case "14d": return "14 days"
    case "30d": return "30 days"
    case "90d": return "90 days"
    case "1y": return "1 year"
    case "all": return "All time"
    default: return preset
    }
}

/// The time range as one pill that opens a list, where a full row of `TimeRangeChips` would push
/// the health data down. Custom shows the same From/To row. TWIN: Android `RangeMenu`, web `RangeMenu.tsx`.
struct RangeMenu: View {
    let value: TimeRangeSel
    let onChange: (TimeRangeSel) -> Void
    // The close button on the custom row goes back to the preset it came from.
    @State private var lastPreset = "30d"

    var body: some View {
        Group {
            if value.preset == "custom" {
                TimeRangeChips(value: value) { onChange($0.preset == "custom" ? $0 : TimeRangeSel(preset: lastPreset)) }
            } else {
                MenuPicker(
                    label: "Time range",
                    showLabel: false,
                    options: TIME_RANGE_PRESETS.map { ($0.key, rangeMenuLabel($0.key)) } + [("custom", "Custom…")],
                    selected: value.preset
                ) { key in
                    let today = isoDate()
                    onChange(key == "custom"
                        ? TimeRangeSel(preset: "custom", start: minusDays(today, 14), end: today)
                        : TimeRangeSel(preset: key))
                }
            }
        }
        .onChange(of: value.preset, initial: true) { _, preset in
            if preset != "custom" { lastPreset = preset }
        }
    }
}
