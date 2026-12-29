import Foundation

import Observation

// Twins: web/src/lib/utils.ts ↔ Android ui/DateFormat.kt.
// Exact display contract: tests/fixtures/account_format_v1.json.
struct AccountFormatPreferences {
    var country: String? = nil
    var date_style: String? = nil
    var time_style: String? = nil
    var timezone: String? = nil
}
struct DisplayRuntime { let locale: String; let timezone: String }
struct FormatContext: Equatable {
    let country: String?
    let dateStyle: String
    let timeStyle: String
    let dateOrder: String
    let hourCycle: String
    var timezone: String
}
func deviceDisplayRuntime() -> DisplayRuntime {
    DisplayRuntime(locale: Locale.current.identifier.replacingOccurrences(of: "_", with: "-"), timezone: TimeZone.current.identifier)
}
private func validZone(_ raw: String?) -> String? { raw.flatMap { TimeZone(identifier: $0)?.identifier } }
func resolveFormatContext(_ prefs: AccountFormatPreferences, _ runtime: DisplayRuntime) -> FormatContext {
    let country = prefs.country.flatMap { $0.isEmpty ? nil : $0 }
    let policy: (String, String)
    if let country { policy = COUNTRY_FORMATS[country] ?? COUNTRY_FORMATS["GB"]! }
    else {
        let language = runtime.locale.split(separator: "-").first.map(String.init) ?? ""
        let valid = Locale.availableIdentifiers.contains { $0.split(separator: "_").first.map(String.init) == language }
        let locale = Locale(identifier: valid ? runtime.locale : "en-GB")
        let pattern = DateFormatter.dateFormat(fromTemplate: "yMMdd", options: 0, locale: locale) ?? "dd/MM/yyyy"
        let positions = [("d", pattern.firstIndex(of: "d")), ("m", pattern.firstIndex(of: "M")), ("y", pattern.firstIndex(of: "y"))]
        let order = positions.sorted { ($0.1 ?? pattern.endIndex) < ($1.1 ?? pattern.endIndex) }.map { $0.0 }.joined()
        let time = DateFormatter.dateFormat(fromTemplate: "jm", options: 0, locale: locale) ?? "HH:mm"
        policy = (["dmy", "mdy", "ymd"].contains(order) ? order : "dmy", time.contains("h") || time.contains("K") ? "h12" : "h24")
    }
    let date = ["dmy", "mdy", "ymd", "long"].contains(prefs.date_style ?? "") ? prefs.date_style! : "auto"
    let time = ["h12", "h24"].contains(prefs.time_style ?? "") ? prefs.time_style! : "auto"
    return FormatContext(country: country, dateStyle: date, timeStyle: time,
        dateOrder: date == "long" ? "dmy" : date == "auto" ? policy.0 : date,
        hourCycle: time == "auto" ? policy.1 : time,
        timezone: validZone(prefs.timezone) ?? validZone(runtime.timezone) ?? "UTC")
}
@Observable private final class ConfirmedDateFormat {
    var preferences = AccountFormatPreferences()
    var runtime = deviceDisplayRuntime()
    var context = resolveFormatContext(AccountFormatPreferences(), deviceDisplayRuntime())
}
/// Observable confirmed account state; all UI publication occurs on the main thread.
enum DateFormatPrefs {
    private static let state = ConfirmedDateFormat()
    static var context: FormatContext { state.context }
    static func apply(_ prefs: AccountFormatPreferences, runtime: DisplayRuntime = deviceDisplayRuntime()) {
        state.preferences = prefs; state.runtime = runtime; state.context = resolveFormatContext(prefs, runtime)
    }
    static func clear() { apply(AccountFormatPreferences()) }
    static var dateStyle: String {
        get { context.dateStyle }
        set { var prefs = state.preferences; prefs.date_style = newValue; apply(prefs, runtime: state.runtime) }
    }
    static var timeStyle: String {
        get { context.timeStyle }
        set { var prefs = state.preferences; prefs.time_style = newValue; apply(prefs, runtime: state.runtime) }
    }
    static var timeZone: String? {
        get { validZone(state.preferences.timezone) }
        set { var prefs = state.preferences; prefs.timezone = newValue; apply(prefs, runtime: state.runtime) }
    }
}

/// User temperature-unit preference (account default from /me; mirrors the web
/// `setUserTempUnit`/`tempUnitLabel` in web/src/lib/utils.ts).
enum TempUnitPrefs {
    private static let key = "dm.temp_unit"

    /// "c" | "f"; anything else normalises to "c".
    static var unit: String {
        get { UserDefaults.standard.string(forKey: key) ?? "c" }
        set { UserDefaults.standard.set(newValue == "f" ? "f" : "c", forKey: key) }
    }

    static func set(_ raw: String?) {
        unit = raw == "f" ? "f" : "c"
    }
}

/// The user's synced measurement unit system ("metric" | "imperial"). Applied app-wide from
/// the account's `me.unit_system` on session load — the twin of the web `Me.unit_system`.
enum UnitSystemPrefs {
    private static let key = "dm.unit_system"

    static var system: String {
        get { UserDefaults.standard.string(forKey: key) ?? "metric" }
        set { UserDefaults.standard.set(newValue == "imperial" ? "imperial" : "metric", forKey: key) }
    }

    static func set(_ raw: String?) {
        system = raw == "imperial" ? "imperial" : "metric"
    }
}

/// The user's temperature unit, "c" | "f".
func tempUnit() -> String { TempUnitPrefs.unit }

/// "°C" | "°F" — the label/unit string used for temperature fields, charts and conversions.
func tempUnitLabel() -> String { TempUnitPrefs.unit == "f" ? "°F" : "°C" }

/// The resolved zone; the raw account preference remains available as DateFormatPrefs.timeZone.
func displayZone(_ context: FormatContext = DateFormatPrefs.context) -> TimeZone {
    TimeZone(identifier: context.timezone) ?? TimeZone(secondsFromGMT: 0)!
}
/// Noon on a civil day in the display zone: the instant of a chart point that stands for a whole
/// day, so every date formatter names that day. Twins: web `civilNoonIso` (utils.ts) ↔ Android.
func civilNoonIso(_ day: String, context: FormatContext = DateFormatPrefs.context) -> String {
    guard let utc = parseIsoDate(day) else { return day }
    var zoned = utcCalendar; zoned.timeZone = displayZone(context)
    var c = utcCalendar.dateComponents([.year, .month, .day], from: utc); c.hour = 12
    guard let noon = zoned.date(from: c) else { return day }
    return ISO8601DateFormatter().string(from: noon)
}
func dayFirst(_ context: FormatContext = DateFormatPrefs.context) -> Bool { context.dateOrder == "dmy" }
private var utcCalendar: Calendar {
    var cal = Calendar(identifier: .gregorian); cal.timeZone = TimeZone(secondsFromGMT: 0)!; return cal
}
private func parseIsoDate(_ value: String) -> Date? {
    guard value.range(of: #"^\d{4}-\d{2}-\d{2}$"#, options: .regularExpression) != nil else { return nil }
    let parts = value.split(separator: "-").compactMap { Int($0) }
    guard parts.count == 3, parts[0] > 0,
          let date = utcCalendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])) else { return nil }
    let check = utcCalendar.dateComponents([.year, .month, .day], from: date)
    return check.year == parts[0] && check.month == parts[1] && check.day == parts[2] ? date : nil
}
/// The civil date of an instant in `zone`. There is no default zone: a day a person reads or records
/// is the account's (`today()`, or `displayZone()` here), never silently the device's.
func isoDate(_ date: Date = Date(), in zone: TimeZone) -> String {
    var cal = utcCalendar; cal.timeZone = zone
    let c = cal.dateComponents([.year, .month, .day], from: date)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}
func todayAt(_ nowMs: Int64, context: FormatContext) -> String {
    isoDate(Date(timeIntervalSince1970: Double(nowMs) / 1000), in: displayZone(context))
}
private func dateText(_ date: Date, context: FormatContext, civil: Bool = false, short: Bool = false, withYear: Bool = true) -> String {
    var cal = utcCalendar; if !civil { cal.timeZone = displayZone(context) }
    let c = cal.dateComponents([.year, .month, .day], from: date)
    let y = c.year!, m = c.month!, d = c.day!
    if short || context.dateStyle == "long" {
        let month = fmtMonthName(m)
        switch context.dateOrder {
        case "mdy": return withYear ? "\(month) \(d), \(y)" : "\(month) \(d)"
        case "ymd": return withYear ? "\(y) \(month) \(d)" : "\(month) \(d)"
        default: return withYear ? "\(d) \(month) \(y)" : "\(d) \(month)"
        }
    }
    switch context.dateOrder {
    case "mdy": return String(format: "%02d/%02d/%04d", m, d, y)
    case "ymd": return String(format: "%04d-%02d-%02d", y, m, d)
    default: return String(format: "%02d/%02d/%04d", d, m, y)
    }
}
private func displayDate(_ value: String) -> (Date, Bool)? {
    if let date = parseIsoDate(value) { return (date, true) }
    return isoMillis(value).map { (Date(timeIntervalSince1970: Double($0) / 1000), false) }
}
func fmtDate(_ value: String?, context: FormatContext = DateFormatPrefs.context) -> String {
    guard let value, !value.isEmpty else { return "" }
    guard let (date, civil) = displayDate(value) else { return "Date unavailable" }
    return dateText(date, context: context, civil: civil)
}
func fmtShortDate(_ value: String?, context: FormatContext = DateFormatPrefs.context) -> String {
    guard let value, !value.isEmpty else { return "" }
    guard let (date, civil) = displayDate(value) else { return "Date unavailable" }
    return dateText(date, context: context, civil: civil, short: true, withYear: false)
}
func fmtShortDate(_ millis: Int64, context: FormatContext = DateFormatPrefs.context) -> String {
    dateText(Date(timeIntervalSince1970: Double(millis) / 1000), context: context, short: true, withYear: false)
}
func fmtInstant(_ millis: Int64, context: FormatContext = DateFormatPrefs.context) -> String {
    let date = Date(timeIntervalSince1970: Double(millis) / 1000)
    var cal = utcCalendar; cal.timeZone = displayZone(context)
    let c = cal.dateComponents([.hour, .minute], from: date)
    return "\(dateText(date, context: context)) \(clockText(c.hour!, c.minute!, context))"
}
// Existing scoped-chart call sites retain an explicit zone while keeping the account styles.
func fmtInstant(_ millis: Int64, in zone: TimeZone) -> String {
    var context = DateFormatPrefs.context; context.timezone = zone.identifier
    return fmtInstant(millis, context: context)
}
func fmtDay(_ millis: Int64, context: FormatContext = DateFormatPrefs.context) -> String {
    dateText(Date(timeIntervalSince1970: Double(millis) / 1000), context: context)
}
func fmtShortDay(_ millis: Int64, nowMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000), context: FormatContext = DateFormatPrefs.context) -> String {
    var cal = utcCalendar; cal.timeZone = displayZone(context)
    let date = Date(timeIntervalSince1970: Double(millis) / 1000)
    let now = Date(timeIntervalSince1970: Double(nowMs) / 1000)
    return dateText(date, context: context, short: true, withYear: cal.component(.year, from: date) != cal.component(.year, from: now))
}
/// [fmtShortDay] for a wire value, as web `formatShortDay(value: string, now)` (twin: Android
/// `fmtShortDay(value: String, …)`): a civil "YYYY-MM-DD" stays that day (never shifted through a
/// zone — `enough_until` is one), an instant is read in the account zone; anything else is
/// "Date unavailable". The year shows only when it isn't this year in the account zone.
func fmtShortDay(_ value: String, nowMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000), context: FormatContext = DateFormatPrefs.context) -> String {
    guard let (date, civil) = displayDate(value) else { return "Date unavailable" }
    var dayCal = utcCalendar; if !civil { dayCal.timeZone = displayZone(context) }
    // This year in the account zone, read off today's ISO date (zero-padded "YYYY-…").
    let thisYear = Int(todayAt(nowMs, context: context).prefix(4))
    return dateText(date, context: context, civil: civil, short: true,
                    withYear: dayCal.component(.year, from: date) != thisYear)
}
private func clockText(_ hour: Int, _ minute: Int, _ context: FormatContext) -> String {
    if context.hourCycle == "h24" { return String(format: "%02d:%02d", hour, minute) }
    return "\(hour % 12 == 0 ? 12 : hour % 12):\(String(format: "%02d", minute)) \(hour < 12 ? "AM" : "PM")"
}
func fmtTime(_ hhmm: String, context: FormatContext = DateFormatPrefs.context) -> String {
    if hhmm.isEmpty { return "" }
    guard hhmm.range(of: #"^\d{2}:\d{2}$"#, options: .regularExpression) != nil else { return "Time unavailable" }
    let p = hhmm.split(separator: ":").compactMap { Int($0) }
    guard p.count == 2, p[0] < 24, p[1] < 60 else { return "Time unavailable" }
    return clockText(p[0], p[1], context)
}
/// Strict ISO offset timestamp validation also protects date-only rendering from normalization.
func isoMillis(_ iso: String) -> Int64? {
    guard iso.range(of: #"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:\d{2})$"#, options: .regularExpression) != nil,
          parseIsoDate(String(iso.prefix(10))) != nil else { return nil }
    let clock = String(iso.dropFirst(11).prefix(5))
    guard fmtTime(clock, context: resolveFormatContext(AccountFormatPreferences(country: "GB"), DisplayRuntime(locale: "en-GB", timezone: "UTC"))) != "Time unavailable" else { return nil }
    if iso.count > 19, iso[iso.index(iso.startIndex, offsetBy: 16)] == ":",
       (Int(iso.dropFirst(17).prefix(2)) ?? 60) > 59 { return nil }
    if !iso.hasSuffix("Z") {
        let offset = iso.suffix(5).split(separator: ":").compactMap { Int($0) }
        guard offset.count == 2, offset[0] <= 18, offset[1] < 60,
              offset[0] != 18 || offset[1] == 0 else { return nil }
    }
    let normalized = iso[iso.index(iso.startIndex, offsetBy: 16)] == ":" ? iso : String(iso.prefix(16)) + ":00" + String(iso.dropFirst(16))
    let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    let plain = ISO8601DateFormatter()
    guard let date = f.date(from: normalized) ?? plain.date(from: normalized) else { return nil }
    return Int64((date.timeIntervalSince1970 * 1000).rounded())
}
func fmtDateTime(_ iso: String?, context: FormatContext = DateFormatPrefs.context) -> String {
    guard let iso, !iso.isEmpty else { return "" }
    guard let millis = isoMillis(iso) else { return "Date unavailable" }
    return fmtInstant(millis, context: context)
}
func fmtMonthName(_ month: Int, short: Bool = true) -> String {
    let months = short ? ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        : ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    return (1...12).contains(month) ? months[month - 1] : "Date unavailable"
}
// ISO weekday numbering (Monday = 1). Twin: Android fmtWeekdayName.
func fmtWeekdayName(_ weekday: Int, short: Bool = true) -> String {
    let names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    guard (1...7).contains(weekday) else { return "Date unavailable" }
    return short ? String(names[weekday - 1].prefix(3)) : names[weekday - 1]
}
func fmtCalendarHeading(_ day: String, context: FormatContext = DateFormatPrefs.context) -> String {
    guard let (date, civil) = displayDate(day) else { return "Date unavailable" }
    var cal = utcCalendar; if !civil { cal.timeZone = displayZone(context) }
    let c = cal.dateComponents([.year, .month], from: date)
    let month = fmtMonthName(c.month!, short: false)
    return context.dateOrder == "ymd" ? "\(c.year!) \(month)" : "\(month) \(c.year!)"
}


// Twins: web utils.formatDate({weekday: "long", day: "numeric", month: "long", year?}) ↔ Android fmtDayHeading.
func fmtDayHeading(_ day: String, context: FormatContext = DateFormatPrefs.context, includeYear: Bool = false) -> String {
    guard let (date, civil) = displayDate(day) else { return "Date unavailable" }
    var cal = utcCalendar; if !civil { cal.timeZone = displayZone(context) }
    let c = cal.dateComponents([.weekday, .day, .month, .year], from: date)
    let weekday = fmtWeekdayName(c.weekday! == 1 ? 7 : c.weekday! - 1, short: false)
    let month = fmtMonthName(c.month!, short: false)
    let fields: String
    switch context.dateOrder {
    case "dmy": fields = "\(c.day!) \(month)" + (includeYear ? " \(c.year!)" : "")
    case "ymd": fields = (includeYear ? "\(c.year!) " : "") + "\(month) \(c.day!)"
    default: fields = "\(month) \(c.day!)" + (includeYear ? ", \(c.year!)" : "")
    }
    return "\(weekday), \(fields)"
}

// Import-only candidates. Twins: web legacyFormatPreferences.ts ↔ Android TokenStore.kt.
struct LegacyFormatPreferences: Equatable { let dateStyle: String; let timeStyle: String }
func legacyFormatPreferences(_ date: String?, _ time: String?) -> LegacyFormatPreferences? {
    let d = ["dmy", "mdy", "ymd", "long"].contains(date ?? "") ? date! : "auto"
    let t = ["h12", "h24"].contains(time ?? "") ? time! : "auto"
    return d == "auto" && t == "auto" ? nil : LegacyFormatPreferences(dateStyle: d, timeStyle: t)
}
