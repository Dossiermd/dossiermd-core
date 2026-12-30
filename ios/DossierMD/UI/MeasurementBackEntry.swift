import Foundation

// Measurement back-entry — the pure time, progress and import-link rules behind
// "Save & add another" and the day sheet ("Enter several readings").
// TWIN: web/src/lib/measurementBackEntry.ts ↔ Android ui/MeasurementBackEntry.kt — keep the names,
// the literal vectors (measurementBackEntry.test.ts ↔ MeasurementBackEntryLogicTest.kt ↔
// MeasurementBackEntryLogicTests.swift) and every copy string identical. Foundation only.

/// A reading's time as the person sees it in their account zone, plus the exact instant.
struct MeasurementEntryTime: Equatable {
    let instantMs: Int64
    let date: String
    let time: String
    let offsetMinutes: Int
}

/// The most rows one day sheet holds.
let MAX_DAY_READINGS = 100

let READING_SAVED_NEXT = "Reading saved. Add the next reading."
let READING_SAVED_ON_DEVICE = "Saved on this device — waiting to sync."
let MEASUREMENT_TIME_GAP = "This time doesn't exist in your timezone. Choose another time."
let MEASUREMENT_OFFSET_REQUIRED = "Choose the time offset for this repeated hour."
let MEASUREMENT_FUTURE_TIME = "Measurement time can't be in the future."
let IMPORT_UNAVAILABLE = "File import isn't available here. You can still enter readings above."
func importForPersonBanner(_ person: String) -> String {
    "Importing for \(person). Check the preview: the file may contain other measurements."
}

/// How a create attempt ends: close the editor, or keep it open for the next reading. Frozen with
/// the attempt, never sent to the server.
enum MeasurementSaveDisposition: Equatable { case close, another }

/// The canonical editor's two create layouts: one reading, or a bounded day sheet.
enum MeasurementEntryMode: Equatable { case single, day }

private func twoDigits(_ n: Int) -> String { n < 10 ? "0\(n)" : "\(n)" }

private func projectEntry(_ instantMs: Int64, _ zone: TimeZone) -> MeasurementEntryTime {
    let seconds = Int64((Double(instantMs) / 1000).rounded(.down))
    let offset = zone.secondsFromGMT(for: Date(timeIntervalSince1970: TimeInterval(seconds)))
    var utc = Calendar(identifier: .gregorian)
    utc.timeZone = TimeZone(secondsFromGMT: 0)!
    let wall = utc.dateComponents([.year, .month, .day, .hour, .minute],
                                  from: Date(timeIntervalSince1970: TimeInterval(seconds + Int64(offset))))
    let year = String(wall.year!)
    let padded = String(repeating: "0", count: max(0, 4 - year.count)) + year
    return MeasurementEntryTime(
        instantMs: instantMs,
        date: "\(padded)-\(twoDigits(wall.month!))-\(twoDigits(wall.day!))",
        time: "\(twoDigits(wall.hour!)):\(twoDigits(wall.minute!))",
        offsetMinutes: Int((Double(offset) / 60).rounded()))
}

/// The next reading's time after a kept-open save: one minute after the saved instant, never
/// after `nowMs`, projected into the account zone (`displayZone()`).
func nextMeasurementTime(savedAtMs: Int64, nowMs: Int64, zone: TimeZone) -> MeasurementEntryTime {
    projectEntry(min(savedAtMs + 60_000, nowMs), zone)
}

/// Every instant a wall date + "HH:mm" names in `zone`, earliest first: none in a DST gap or for an
/// invalid date/time, two in a repeated hour. Exact wall round-trip; never normalises a gap.
func measurementTimeOptions(date: String, time: String, zone: TimeZone) -> [MeasurementEntryTime] {
    let dateParts = date.split(separator: "-", omittingEmptySubsequences: false)
    let timeParts = time.split(separator: ":", omittingEmptySubsequences: false)
    func digits(_ s: Substring, _ count: Int) -> Int? {
        s.unicodeScalars.count == count && s.unicodeScalars.allSatisfy({ $0.value >= 48 && $0.value <= 57 }) ? Int(s) : nil
    }
    guard dateParts.count == 3, timeParts.count == 2,
          let y = digits(dateParts[0], 4), let mo = digits(dateParts[1], 2), let d = digits(dateParts[2], 2),
          let h = digits(timeParts[0], 2), let mi = digits(timeParts[1], 2), h <= 23, mi <= 59 else { return [] }
    var utc = Calendar(identifier: .gregorian)
    utc.timeZone = TimeZone(secondsFromGMT: 0)!
    guard let wallDate = utc.date(from: DateComponents(year: y, month: mo, day: d, hour: h, minute: mi)) else { return [] }
    let check = utc.dateComponents([.year, .month, .day], from: wallDate)
    guard check.year == y, check.month == mo, check.day == d else { return [] }
    let wallAsUtc = Int64(wallDate.timeIntervalSince1970)
    var instants = Set<Int64>()
    for delta in [-86_400, 0, 86_400] as [Int64] {
        let offset = Int64(zone.secondsFromGMT(for: Date(timeIntervalSince1970: TimeInterval(wallAsUtc + delta))))
        let candidate = wallAsUtc - offset
        if Int64(zone.secondsFromGMT(for: Date(timeIntervalSince1970: TimeInterval(candidate)))) == offset {
            instants.insert(candidate * 1000)
        }
    }
    return instants.sorted().map { projectEntry($0, zone) }
}

/// "UTC+01:00" / "UTC-08:00" / "UTC+05:45" — the label of a repeated-hour choice.
func utcOffsetLabel(_ offsetMinutes: Int) -> String {
    let abs = Swift.abs(offsetMinutes)
    return "UTC\(offsetMinutes < 0 ? "-" : "+")\(twoDigits(abs / 60)):\(twoDigits(abs % 60))"
}

/// The day sheet's progress line. Callers pass acknowledged counts only, never transport attempts.
func measurementDaySummary(total: Int, confirmed: Int, queued: Int, needsReview: Int = 0) -> String {
    let noun = total == 1 ? "reading" : "readings"
    var parts = ["\(confirmed) of \(total) \(noun) \(queued != 0 || needsReview != 0 ? "confirmed" : "saved")."]
    if queued != 0 { parts.append("\(queued) saved on this device — waiting to sync.") }
    if needsReview != 0 { parts.append("\(needsReview) \(needsReview == 1 ? "entry needs" : "entries need") review.") }
    let remaining = total - confirmed - queued - needsReview
    if remaining != 0 { parts.append("Retry the remaining \(remaining).") }
    return parts.joined(separator: " ")
}

/// The file importer route for one person with the series as context (never values or notes).
/// Values are encoded with the RFC 3986 unreserved set only, so `&`, `+` and `:` can never
/// split or re-read a value; `URLComponents` decodes them back exactly.
func measurementImportPath(memberId: String, seriesKey: String) -> String {
    "import-data?member=\(encodeRouteValue(memberId))&metric=\(encodeRouteValue(seriesKey))"
}

/// The history of one person's series. Twin: Android `personMetricRoute` (PersonVitalStories.kt).
func personMetricRoute(_ memberId: String, _ metric: String) -> String {
    "measurements/\(memberId)?metric=\(encodeRouteValue(metric))"
}

private func encodeRouteValue(_ value: String) -> String {
    var unreserved = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
    unreserved.insert(charactersIn: "-._~")
    return value.addingPercentEncoding(withAllowedCharacters: unreserved) ?? ""
}
