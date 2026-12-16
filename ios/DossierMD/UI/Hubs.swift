import Foundation

// DIY condition hubs — the shared client twins T1–T6, identical in behaviour and copy to web
// `web/src/lib/hubs.ts` and Android `ui/Hubs.kt`. Pinned by the `// Hubs` block of TwinLogicTests.swift ↔
// web `hubs.test.ts` ↔ Android TwinLogicTest.kt on the SAME vectors. Presentation only: every
// number a tile shows is computed server-side (app/services/hubs/).

// MARK: - The grid

/// A tile's placement: the grid's column count and how many of them this tile spans.
struct HubColumns: Equatable {
    let columns: Int
    let span: Int
}

/// desktop ≥ 1024, tablet ≥ 600, phone < 600 (points on iOS).
func hubBreakpoint(_ widthPx: Int) -> String {
    if widthPx >= 1024 { return "desktop" }
    if widthPx >= 600 { return "tablet" }
    return "phone"
}

/// Desktop 4 columns (¼ = 1, ½ = 2, full = 4), tablet 2 (¼ and ½ = 1, full = 2), phone 1
/// (everything full, in order). A missing or unknown width reads as `half`.
func hubColumns(_ width: String?, _ breakpoint: String) -> HubColumns {
    let w = (width == "quarter" || width == "full") ? width! : "half"
    switch breakpoint {
    case "desktop": return HubColumns(columns: 4, span: w == "quarter" ? 1 : (w == "full" ? 4 : 2))
    case "tablet": return HubColumns(columns: 2, span: w == "full" ? 2 : 1)
    default: return HubColumns(columns: 1, span: 1)
    }
}

// MARK: - Tile status copy

/// The one sentence a non-ok tile shows (nil for `ok`/`client`). `{have}`/`{need}` come from
/// `detail`; a missing detail falls back to the generic insufficient line; an unknown status reads
/// as the `unavailable` default.
func tileStatusMessage(_ status: String, _ reason: String?, _ detail: TileDetail?) -> String? {
    let have = detail?.have
    let need = detail?.need
    switch status {
    case "ok", "client":
        return nil
    case "empty":
        return "No data in this window yet."
    case "insufficient":
        if reason == "not_enough_days", let have, let need {
            return "Not enough overlapping days yet — \(have) of \(need)."
        }
        if reason == "not_enough_readings", let have, let need {
            return "Not enough readings to compare yet — \(have) of \(need)."
        }
        return "Not enough data yet."
    case "forbidden":
        switch reason ?? "" {
        case "journal_private": return "This journal is private."
        case "private_item": return "Hidden because it's marked private."
        default: return "You don't have access to this."
        }
    case "unavailable":
        switch reason ?? "" {
        case "window_too_long": return "Only available for windows up to 90 days."
        case "too_much_data": return "Too much data for this window — choose a shorter one."
        case "rollups_incomplete": return "Still preparing long-range data — try a shorter window."
        case "reference_missing": return "Something this tile uses no longer exists."
        case "no_reference_band": return "No reference range is set for this series."
        default: return "This tile couldn't be loaded."
        }
    default:
        return "This tile couldn't be loaded."
    }
}

// MARK: - Correlation wording

/// Fixed caption on every correlation tile (compliance wellness posture — never causal).
let CORRELATION_CAPTION = "An association, not a cause."

func correlationStrengthLabel(_ strength: String, _ direction: String, _ likelyChance: Bool) -> String {
    if likelyChance || strength == "none" { return "No clear link" }
    if direction != "positive" && direction != "negative" { return "No clear link" }
    let s: String
    switch strength {
    case "weak": s = "Weak"
    case "moderate": s = "Moderate"
    case "strong": s = "Strong"
    default: return "No clear link"
    }
    return "\(s) \(direction) link"
}

// MARK: - Tile kinds

let TILE_KIND_LABELS: [String: String] = [
    "stat": "Number",
    "chart": "Chart",
    "adherence": "Adherence",
    "lab_trend": "Lab trend",
    "sleep": "Sleep",
    "mood": "Mood",
    "appointments": "Appointments",
    "note": "Note",
    "overlay": "Overlay chart",
    "correlation": "Correlation",
    "compare": "Compare periods",
    "glucose": "Glucose (time in range)",
    "insulin": "Insulin",
    "carbs": "Carbs",
    "triggers": "Trigger finder",
    "stand_test": "Stand test",
    "episodes": "Episodes",
    "assessment": "Questionnaire scores",
    "documents": "Documents",
    "screening": "Screening",
    "medications": "Medications",
]

/// One labelled group of the "Add tile" sheet (an ordered list of `{label, kinds}`).
struct TileKindGroup: Equatable {
    let label: String
    let kinds: [String]
}

let TILE_KIND_GROUPS: [TileKindGroup] = [
    TileKindGroup(label: "At a glance", kinds: ["stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note"]),
    TileKindGroup(label: "Analysis", kinds: ["overlay", "correlation", "compare"]),
    TileKindGroup(
        label: "Condition panels",
        kinds: ["glucose", "insulin", "carbs", "triggers", "stand_test", "episodes", "assessment",
                "documents", "screening", "medications"]
    ),
]

/// Creating these is gated by the `hub_builder` flag; viewing them never is.
let ANALYSIS_KINDS: Set<String> = ["overlay", "correlation", "compare"]

func tileKindLabel(_ kind: String) -> String { TILE_KIND_LABELS[kind] ?? kind }

// MARK: - Accessible names

/// `v` rounded HALF AWAY FROM ZERO on the number's DECIMAL text (0.425 → 0.43, -0.425 → -0.43) —
/// never on its binary value, where 0.425 is 0.42499…. Kotlin: BigDecimal.valueOf + HALF_UP.
private func hubRounded(_ v: Double, _ decimals: Int) -> Decimal {
    var d = Decimal(string: "\(v)") ?? Decimal(v)
    var r = Decimal()
    NSDecimalRound(&r, &d, decimals, .plain)
    return r
}

/// `v` to exactly `decimals` places, half away from zero.
func hubFixed(_ v: Double, _ decimals: Int) -> String {
    let s = NSDecimalNumber(decimal: hubRounded(v, decimals)).stringValue
    guard decimals > 0 else { return s }
    let parts = s.split(separator: ".", maxSplits: 1)
    let frac = parts.count > 1 ? String(parts[1]) : ""
    return String(parts[0]) + "." + frac + String(repeating: "0", count: max(0, decimals - frac.count))
}

/// At most one decimal, trailing `.0` dropped, half away from zero (82.0 → "82", 82.45 → "82.5").
func hubNumber(_ v: Double) -> String {
    NSDecimalNumber(decimal: hubRounded(v, 1)).stringValue
}

private let hubIsoPlain = ISO8601DateFormatter()

private let hubNaive: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = TimeZone(identifier: "UTC")!
    f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
    return f
}()

private let hubUtcCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

/// Epoch millis of a server timestamp: offset/`Z` datetimes, naive datetimes (read as UTC) and
/// bare dates (UTC midnight). 0 when unparseable.
func hubInstantMs(_ iso: String) -> Int64 {
    // Parse whole seconds and truncate the fractional text explicitly. Foundation can round a
    // six-digit fraction onto tomorrow; Android Instant.toEpochMilli never does.
    var whole = iso
    var millis: Int64 = 0
    if let dot = iso.firstIndex(of: ".") {
        let digits = iso[iso.index(after: dot)...].prefix { $0.isNumber }
        millis = Int64((String(digits) + "000").prefix(3)) ?? 0
        whole = String(iso[..<dot]) + String(iso[iso.index(after: dot)...].dropFirst(digits.count))
    }
    if let d = hubIsoPlain.date(from: whole)
        ?? (whole.count >= 19 ? hubNaive.date(from: String(whole.prefix(19))) : nil) {
        return Int64((d.timeIntervalSince1970 * 1000).rounded()) + millis
    }
    let p = iso.prefix(10).split(separator: "-")
    guard p.count == 3, let y = Int(p[0]), let m = Int(p[1]), let d = Int(p[2]) else { return 0 }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    return hubUtcCalendar.date(from: comps).map { Int64($0.timeIntervalSince1970 * 1000) } ?? 0
}

/// Civil dates of a resolver window in the RESPONSE timezone, including saved hub data.
/// TWIN: Android ui/Hubs.kt hubWindowDates.
func hubWindowDates(_ window: ResolvedWindow, _ tz: String) -> (start: String, end: String) {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = TimeZone(identifier: tz) ?? TimeZone(secondsFromGMT: 0)!
    f.dateFormat = "yyyy-MM-dd"
    func day(_ iso: String) -> String {
        f.string(from: Date(timeIntervalSince1970: Double(hubInstantMs(iso)) / 1000))
    }
    return (day(window.start), day(window.end))
}

/// Swift substitution for LocalDate.atStartOfDay(zone): inclusive request bounds in the
/// resolver's zone. Shared by the raw-glucose and episode panels, never device-local slices.
func hubRequestBounds(_ selection: TimeRangeSel, _ tz: String) -> (start: String?, end: String) {
    let zone = TimeZone(identifier: tz) ?? TimeZone(secondsFromGMT: 0)!
    let dates = rangeBounds(selection, today: isoDate(Date(), in: zone))
    let civil = DateFormatter()
    civil.locale = Locale(identifier: "en_US_POSIX")
    civil.timeZone = zone
    civil.calendar = Calendar(identifier: .gregorian)
    civil.dateFormat = "yyyy-MM-dd"
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    let instant = ISO8601DateFormatter()
    instant.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    let endDay = civil.date(from: dates.end)!
    let end = calendar.date(byAdding: .day, value: 1, to: endDay)!.addingTimeInterval(-0.001)
    return (dates.start.map { instant.string(from: civil.date(from: $0)!) }, instant.string(from: end))
}

/// Preset days, or elapsed custom days rounded to the nearest whole day. Zone-free; DST's
/// 23/25-hour days still round correctly. TWIN: committed Android ui/Hubs.kt.
func tileWindowPhrase(_ window: ResolvedWindow) -> String {
    if window.preset == "all" { return "all time" }
    if let key = window.preset, let days = TIME_RANGE_PRESETS.first(where: { $0.key == key })?.days {
        return "\(days) days"
    }
    let days = Int64((Double(hubInstantMs(window.end) - hubInstantMs(window.start)) / 86_400_000).rounded())
    return "\(days) days"
}

private func grainWord(_ grain: String?) -> String {
    switch grain {
    case "hour": return "hourly ranges"
    case "day": return "daily values"
    default: return "readings"
    }
}

/// The text alternative for a tile's chart / figure (VoiceOver reads it; web `aria-label`).
func tileDescription(_ kind: String, _ title: String, _ result: TileResult, _ ref: SeriesRef? = nil, locale: String? = nil) -> String {
    if result.status != "ok" {
        guard let msg = tileStatusMessage(result.status, result.reason, result.detail) else { return title }
        return "\(title): \(msg)"
    }
    switch kind {
    case "stat":
        guard let s = result.stat, let v = s.value else { return title }
        if ref?.domain == "lab", s.stat != "count", s.stat != "in_range_pct" {
            return "\(title): \(statValueText(s, ref, locale: locale))"
        }
        let body = s.value2.map { "\(hubNumber(v))/\(hubNumber($0))" } ?? hubNumber(v)
        guard let unit = s.unit, !unit.trimmingCharacters(in: .whitespaces).isEmpty else { return "\(title): \(body)" }
        return "\(title): \(body) \(unit)"
    case "correlation":
        guard let c = result.correlation else { return title }
        let label = correlationStrengthLabel(c.strength, c.direction, c.likely_chance)
        guard let r = c.r else { return "\(title): \(label), \(c.n) days." }
        return "\(title): \(label), r = \(hubFixed(r, 2)), \(c.n) days."
    case "compare":
        guard let cmp = result.compare else { return title }
        return "\(title): \(cmp.rows.count) series compared."
    case "chart", "overlay":
        let series = result.series?.series ?? []
        guard let first = series.first else { return title }
        return "\(title): \(series.map { $0.label }.joined(separator: ", ")), \(grainWord(first.grain)) " +
            "over \(tileWindowPhrase(result.window))."
    default:
        return title
    }
}

// MARK: - Editor / hub copy

enum HubCopy {
    static let CUSTOMIZE = "Customize"
    static let DONE = "Done"
    static let ADD_TILE = "Add tile"
    static let SAVE = "Save"
    static let CANCEL = "Cancel"
    static let REMOVE_TILE = "Remove tile"
    static let MOVE_UP = "Move up"
    static let MOVE_DOWN = "Move down"
    static let SIZE = "Size"
    static let SHARE = "Share"

    /// Web only — never rendered on iOS (recorded parity exception).
    static let PRINT = "Print"
    static let NEW_HUB = "New hub"
    static let START_FROM_TEMPLATE = "Start from a template"
    static let ADD_FIRST_TILE = "Add your first tile"
    static let HIDE_HUB = "Hide this hub"
    static let SHOW_HIDDEN = "Show hidden hubs"
    static let REVERT_TO_TEMPLATE = "Revert to template"
    static let CONFLICT_TITLE = "Someone else changed this hub"
    static let LOAD_THEIRS = "Load theirs"
    static let KEEP_MINE = "Keep mine"
    static let LEFT_OUT = "Left out of the shared view"
    static let DROP_JOURNAL = "Journals are never shared"
    static let DROP_PRIVATE = "Marked private"
    static let SHARE_BLOCKED = "This hub contains information from a private condition and cannot be shared."
    static let OFFLINE = "Editing needs a connection."
    static let OWN_WINDOW = "Own window"

    static let INDEX_READ = "Dashboards for your recorded conditions, with related readings, results and documents."
    static let INDEX_BUILD = "Start from a condition template or build your own dashboard."
    static let FIRST_HUB_TITLE = "Build your first hub"
    static let FIRST_HUB_BODY = "Start from a condition template or build your own dashboard."
    static let EMPTY_HUB_TITLE = "This hub has no tiles yet"
    static let EMPTY_BUILD_BODY = "Add available readings, results and panels, or start from a condition template."
    static let EMPTY_LIST_READ = "No hubs for {person} yet."
    static let EMPTY_LIST_EDIT = "No hubs for {person} yet. Add a supported ongoing condition to see its dashboard."
    static let EMPTY_LIST_BUILD = "No hubs for {person} yet. Start from a condition template or build your own dashboard."
    static let ALL_HIDDEN = "All hubs for {person} are hidden."
    static let NO_VISIBLE_TILES = "No tiles are available in this view."
    static let MORE_READ = "Dashboards are available for supported recorded conditions."
    static let MORE_EDIT = "Add a supported ongoing condition for {person} to see its dashboard."
    static let ADD_CONDITION = "Add condition for {person}"
    static let BLANK_HUB_BODY = "Name this dashboard, then add the available tiles you want."
    static let TEMPLATE_BODY = "The template is a starting layout. You can customize its available tiles."
    static let TEMPLATE_DEFAULT_NAME = "This dashboard will be called “{title}”."
    static let NO_SELECTABLE_ITEMS = "No items are available to select."
    static let LOADING_CHOICES = "Loading available data…"
    static let CHOICES_READ_ERROR = "Couldn't load available data."
    static let PANEL_SETTINGS = "This panel uses available recorded data for this person."
    static let LOADING_TEMPLATES = "Loading templates…"
    static let TEMPLATES_READ_ERROR = "Couldn't load the templates."
    static let NO_TEMPLATES = "No templates are available."
    static let LOADING_TILE = "Loading this tile…"
    static let TILE_READ_ERROR = "Couldn't load this tile"
    static let NO_INSULIN = "No insulin doses recorded in this period."
    static let RECORD_INSULIN = "Record insulin"
    static let NO_CARBS = "No carbohydrate entries recorded in this period."
    static let ADD_FOOD = "Add food"
    static let NO_LABS = "No results recorded in this period."
    static let ADD_LABS = "Add lab results"
    static let NO_DOCUMENTS = "No documents linked to this condition."
    static let LINK_DOCUMENT = "Link a document"
    static let NO_NUMERIC_LABS = "No numeric results are available to chart in this period."
    static let DOCUMENT_NEEDS_CONDITION = "This dashboard has no linked condition for its documents."
    static let VIEW_PERSON = "View {person}'s record"
    static let ACTION_PERSON = "{action} for {person}"
    static let HELP_BUILDER = "When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles."
    static let HELP_TEMPLATES = "Supported ongoing conditions can provide a dashboard from a template."
    static let HELP_CATEGORY = "View recorded dashboards and, when available, customize their tiles."
    static let TRIGGER_WINDOW = "Trigger analysis uses the last 180 days; the selected hub window does not apply."
    static let STAND_WINDOW = "Stand-test summary uses all recorded tests; the selected hub window does not apply."
    static let ARCHIVE_INTRO = "Saved dashboards as they were when this archive was made."
    static let ARCHIVE_EMPTY = "No saved dashboards in this archive."

    static let EDIT_TILE = "Edit tile"
    static let DELETE_HUB = "Delete hub"
    static let SHOW_THIS_HUB = "Show this hub"
    static let HUB_NAME = "Hub name"
    static let WIDTH_QUARTER = "Quarter width"
    static let WIDTH_HALF = "Half width"
    static let WIDTH_FULL = "Full width"
    static let HEIGHT_SHORT = "Short"
    static let HEIGHT_TALL = "Tall"
    static let STAT_LATEST = "Latest"
    static let STAT_MEAN = "Average"
    static let STAT_MIN = "Lowest"
    static let STAT_MAX = "Highest"
    static let STAT_COUNT = "Count"
    static let STAT_IN_RANGE = "In range"
    static let COMPARE_PREVIOUS = "Previous period"
    static let COMPARE_CUSTOM = "Custom periods"
    static let COMPARE_REGIMEN = "Before and after a change"
    static let BEFORE = "Before"
    static let AFTER = "After"
    static let LAG_SAME_DAY = "Same day"
    static let LAG_NEXT_DAY = "Next day"
    static let DAY_BASIS_LOCAL = "Days are counted in your time zone."
    static let DAY_BASIS_UTC = "Days are counted in UTC."
    static let MARKER_EPISODES = "Episodes"
    static let MARKER_REGIMEN = "Medication changes"
    static let MARKER_NOTES = "Chart notes"

    /// The lag-1 correlation sentence; `y` is the second series' label, verbatim.
    static func lagSentence(_ y: String) -> String { "Each day is paired with the next day's \(y)." }
}

// Capability and presentation twins: web/src/lib/hubs.ts ↔ Android ui/Hubs.kt.
func hubCanBuild(_ canEdit: Bool, _ builderOn: Bool, _ readiness: String) -> Bool {
    readiness == "resolved" && canEdit && builderOn
}

func hubEmptyListMessage(_ person: String, _ canEdit: Bool, _ canBuild: Bool) -> String {
    (canBuild ? HubCopy.EMPTY_LIST_BUILD : canEdit ? HubCopy.EMPTY_LIST_EDIT : HubCopy.EMPTY_LIST_READ)
        .replacingOccurrences(of: "{person}", with: person)
}

func tilePresentationState(_ status: String?, _ loading: Bool, _ failed: Bool, _ hasContent: Bool?) -> String {
    if status == "forbidden" { return "unavailable" }
    if failed { return "error" }
    if status == nil && loading { return "loading" }
    if status == "empty" { return "empty" }
    if status == "ok" || status == "client" {
        if let hasContent { return hasContent ? "populated" : "empty" }
        return status == "client" ? "loading" : "unavailable"
    }
    return "unavailable"
}

func hubUsesConfiguredHeight(_ state: String, _ editing: Bool) -> Bool { editing || state == "populated" }
