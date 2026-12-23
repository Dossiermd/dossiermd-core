import Foundation

// The activity log's filters and its JSON export: every entry matching the filters, or an error
// and no file. TWIN: web `lib/auditExport.ts` ↔ Android `ui/AuditScreen.kt` `readAuditExport`
// (the limit, the copy and the file's shape are identical).

let auditExportMaxRows = 50_000
let AUDIT_EXPORT_TOO_LARGE = "Narrow the date range for this export."
let AUDIT_EXPORT_FAILED = "Export couldn't finish. Narrow the date range or try again."

/// The filters one read of the log uses, and the `filters` object in the exported file. A cursor
/// continues only the exact filters it came from, so every later page reuses this value.
struct AuditFilter: Encodable, Equatable {
    var actor: String?
    var query: String?
    var start: String?
    var end: String?
}

/// The range's bounds as instants in the account's time zone. `end` is nil for "all".
func auditFilter(actor: String, query: String, range: TimeRangeSel, zone: TimeZone = displayZone(), now: Date = Date()) -> AuditFilter {
    var filter = AuditFilter(actor: actor == "all" ? nil : actor, query: query.isEmpty ? nil : query)
    let (first, last) = rangeBounds(range, today: isoDate(now, in: zone))
    guard let first else { return filter }
    let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: first, end: last), zone: zone, now: now)
    filter.start = window.start
    filter.end = now < window.endExclusiveInstant ? auditInstant(now) : window.end
    return filter
}

func auditInstant(_ date: Date) -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f.string(from: date)
}

struct AuditExportTooLarge: Error {}

private struct AuditExportFile: Encodable {
    let family_id: String
    let filters: AuditFilter
    let entries: [AuditEntryOut]
}

/// `filter.end` is fixed by the caller, so entries recorded while the pages load stay out.
func readAuditExport(
    familyId: String,
    filter: AuditFilter,
    readPage: (_ cursor: String?, _ limit: Int) async throws -> HistoryPage<AuditEntryOut>
) async throws -> Data {
    var entries: [AuditEntryOut] = []
    var cursor: String?
    repeat {
        let page = try await readPage(cursor, historyPageLimit)
        try Task.checkCancellation()
        entries += page.items
        if entries.count > auditExportMaxRows { throw AuditExportTooLarge() }
        cursor = page.nextCursor
    } while cursor != nil
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
    return try encoder.encode(AuditExportFile(family_id: familyId, filters: filter, entries: entries))
}
