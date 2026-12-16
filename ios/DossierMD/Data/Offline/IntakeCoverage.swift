import Foundation

/// A read matched by `taken_on` (legacy and the 30-day sweep).
let INTAKE_BASIS_TAKEN_ON = "taken_on"
/// A read matched by account day (`day_timezone`): timestamps in that zone, else `taken_on`.
let INTAKE_BASIS_ACCOUNT_DAY = "account_day_v1"

// TWIN: Android data/offline/IntakeCoverage.kt. Metadata belongs to the individual answer.
// `basis`/`day_timezone` are nil on metadata from before account-day coverage: that is taken_on coverage.
struct IntakeCoverage: Codable, Equatable, Sendable {
    let start: String
    let end: String
    var basis: String? = nil
    var day_timezone: String? = nil

    /// Whether this answer is complete for `day` read on `dayTimezone`'s basis. Bounds AND basis
    /// must match: taken_on coverage certifies only an unzoned read, account-day coverage only
    /// the exact same valid zone. An unknown basis or a malformed pair certifies nothing.
    func contains(_ day: String, dayTimezone: String? = nil) -> Bool {
        day >= start && day <= end && certifies(dayTimezone)
    }

    /// Whether this metadata's basis answers a read on `dayTimezone`'s basis at all.
    func certifies(_ dayTimezone: String?) -> Bool {
        guard let dayTimezone else {
            return (basis == nil || basis == INTAKE_BASIS_TAKEN_ON) && day_timezone == nil
        }
        return basis == INTAKE_BASIS_ACCOUNT_DAY && day_timezone == dayTimezone
            && TimeZone(identifier: dayTimezone) != nil
    }
}

/// Coverage a SUCCESSFUL live answer earns: its captured bounds on the request's basis. A capped
/// read (`limit`) earns none — the list carries no proof it was not truncated. One constructor for
/// the repository's direct-live branch and the fallback's live branch. TWIN: Android.
func liveIntakeCoverage(_ start: String, _ end: String, limit: Int?, dayTimezone: String?) -> IntakeCoverage? {
    if limit != nil { return nil }
    guard let dayTimezone else { return IntakeCoverage(start: start, end: end) }
    return IntakeCoverage(start: start, end: end, basis: INTAKE_BASIS_ACCOUNT_DAY, day_timezone: dayTimezone)
}
struct IntakeHistoryRead {
    let rows: [SupplementIntakeOut]
    var coverage: IntakeCoverage? = nil
}

// TWIN: Android IntakeSnapshot. Bound strings are sealed atomically with the rows.
struct IntakeSnapshot: Codable {
    let rows: [SupplementIntakeOut]
    let coverage: IntakeCoverage
}

func intakeRowsData(_ json: String) throws -> Data {
    let data = Data(json.utf8)
    if let object = try JSONSerialization.jsonObject(with: data) as? [String: Any], let rows = object["rows"] {
        return try JSONSerialization.data(withJSONObject: rows)
    }
    return data
}

func savedIntakeCoverage(_ json: String, _ stamp: Int64) -> IntakeCoverage {
    if let snapshot = try? JSONDecoder().decode(IntakeSnapshot.self, from: Data(json.utf8)) { return snapshot.coverage }
    // Legacy bounds use a conservative overlap across all device zones, never the reader's zone.
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = calendar.timeZone
    formatter.dateFormat = "yyyy-MM-dd"
    let day = Date(timeIntervalSince1970: Double(stamp) / 1000)
    return IntakeCoverage(start: formatter.string(from: calendar.date(byAdding: .day, value: -28, to: day)!),
                          end: formatter.string(from: calendar.date(byAdding: .day, value: -2, to: day)!))
}

private let evidenceInstantPattern =
    #"^[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,9})?(?:Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])\z"#

private func evidenceCivil(_ value: String) -> Bool {
    guard value.range(of: #"^[0-9]{4}-[0-9]{2}-[0-9]{2}\z"#, options: .regularExpression) != nil,
          !value.hasPrefix("0000") else { return false }
    let parts = value.split(separator: "-").compactMap { Int($0) }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    guard parts.count == 3,
          let date = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])) else { return false }
    let check = calendar.dateComponents([.year, .month, .day], from: date)
    return check.year == parts[0] && check.month == parts[1] && check.day == parts[2]
}

/// The account day an intake belongs to: a timestamp projected into `dayTimezone`, else the
/// unchanged civil `takenOn`; nil for an invalid timestamp, zone or date — never the device zone.
/// TWIN: web `intakeEvidenceDay` (lib/nutrition.ts), Android data/offline/IntakeCoverage.kt.
func intakeEvidenceDay(_ takenOn: String, _ takenAt: String?, _ dayTimezone: String) -> String? {
    guard let takenAt else { return evidenceCivil(takenOn) ? takenOn : nil }
    guard takenAt.range(of: evidenceInstantPattern, options: .regularExpression) != nil,
          evidenceCivil(String(takenAt.prefix(10))),
          let zone = TimeZone(identifier: dayTimezone) else { return nil }
    // Sub-second digits cannot move an instant across a day boundary: parse the whole seconds
    // ("YYYY-MM-DDTHH:MM:SS", already validated) with the offset ("Z" or "±HH:MM").
    let whole = String(takenAt.prefix(19)) + (takenAt.hasSuffix("Z") ? "Z" : String(takenAt.suffix(6)))
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime]
    guard let instant = formatter.date(from: whole) else { return nil }
    return isoDate(instant, in: zone)
}
