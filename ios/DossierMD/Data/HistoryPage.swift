import Foundation

// History pages. TWIN: web `web/src/lib/historyPage.ts` ↔ Android `data/HistoryPage.kt`.
// The server answers ONE newest-first page per request (`limit` 1..500, default 100) and sends
// `X-Next-Cursor` only when an older page exists; the cursor goes back with the SAME filters. There
// is no total count, so a client that stops early must say so (`complete == false`) instead of
// presenting the prefix as the whole history.

/// Rows per request: the server's maximum. A larger `limit` is a 422 `history_page_too_large`.
let historyPageLimit = 500
/// One collection walks at most this many pages before handing the rest to "Load more".
let historyMaxPages = 20
/// …or this many rows.
let historyMaxRows = 10_000
/// …or this many bytes of UTF-8 JSON (8 MiB).
let historyMaxBytes = 8_388_608
let nextCursorHeader = "X-Next-Cursor"

/// One server page: its rows, the older page's cursor (nil on the last page) and its JSON size.
struct HistoryPage<T> {
    var items: [T]
    var nextCursor: String?
    var bytes: Int = 0
}

/// What a collection gathered. `complete` is true ONLY when the server said there was nothing older;
/// otherwise `nextCursor` is where "Load more" resumes (nil when it cannot — a repeated cursor).
struct CollectedHistory<T> {
    var items: [T]
    var complete: Bool
    var nextCursor: String?

    /// This window with `next` (a continuation from `nextCursor`) appended, deduplicated by id.
    func merging(_ next: CollectedHistory<T>, idOf: (T) -> String) -> CollectedHistory<T> {
        CollectedHistory(items: dedupById(items + next.items, idOf: idOf), complete: next.complete, nextCursor: next.nextCursor)
    }

    /// For a result that may only be used whole.
    func completeOrThrow() throws -> [T] {
        guard complete else { throw IncompleteHistoryError() }
        return items
    }

    /// The same window with its rows filtered (e.g. to one person).
    func filtered(_ keep: (T) -> Bool) -> CollectedHistory<T> {
        CollectedHistory(items: items.filter(keep), complete: complete, nextCursor: nextCursor)
    }
}

/// A history that could not be read to its end inside the budget.
struct IncompleteHistoryError: Error {}

func dedupById<T>(_ items: [T], idOf: (T) -> String) -> [T] {
    var seen = Set<String>()
    return items.filter { seen.insert(idOf($0)).inserted }
}

/// Walks pages from `startCursor` (nil = the newest page) until the server reports no older page
/// (complete) or the budget — `maxPages` pages, `historyMaxRows` rows, `maxBytes` bytes — runs out
/// (incomplete, keeping the unconsumed cursor). A failed page after at least one landed returns the
/// prefix as incomplete, never as complete; a failure before ANY page landed rethrows, so the screen's
/// own read-failure state owns it. Cancellation always propagates. A cursor the server repeats stops
/// the walk as incomplete with no cursor (continuing would loop).
/// Shared rules (web historyPage.ts ↔ Android): a failed page — a 422
/// `history_page_too_large` included — is left UNCONSUMED (`nextCursor` = its cursor, so "Load more"
/// retries exactly it); a landed page is always consumed, even one that alone passes the byte budget,
/// so a walk always progresses; a short page that still carries a cursor continues.
func collectHistoryWindow<T>(
    idOf: (T) -> String,
    startCursor: String? = nil,
    maxPages: Int = historyMaxPages,
    maxBytes: Int = historyMaxBytes,
    fetchPage: (String?) async throws -> HistoryPage<T>
) async throws -> CollectedHistory<T> {
    var items: [T] = []
    var ids = Set<String>()
    var seenCursors = Set<String>()
    if let startCursor { seenCursors.insert(startCursor) }
    var cursor = startCursor
    var pages = 0
    var rows = 0
    var bytes = 0
    while true {
        if pages >= maxPages || rows >= historyMaxRows || bytes >= maxBytes {
            return CollectedHistory(items: items, complete: false, nextCursor: cursor)
        }
        let page: HistoryPage<T>
        do {
            page = try await fetchPage(cursor)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            if pages == 0 || Task.isCancelled { throw error }
            return CollectedHistory(items: items, complete: false, nextCursor: cursor)
        }
        pages += 1
        rows += page.items.count
        bytes += page.bytes
        for item in page.items where ids.insert(idOf(item)).inserted { items.append(item) }
        guard let next = page.nextCursor, !next.isEmpty else {
            return CollectedHistory(items: items, complete: true, nextCursor: nil)
        }
        guard seenCursors.insert(next).inserted else {
            return CollectedHistory(items: items, complete: false, nextCursor: nil)
        }
        cursor = next
    }
}

// MARK: - The history collections (every caller pages through these)
// `cursor` resumes a window ("Load more"); the filters must be the ones the window started with.

extension ApiService {
    func newbornLogHistory(_ familyId: String, memberId: String? = nil, start: String? = nil, end: String? = nil,
                           cursor: String? = nil) async throws -> CollectedHistory<NewbornLogOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await newbornLogs(familyId, memberId: memberId, start: start, end: end, cursor: c)
        }
    }

    func pregnancyHistory(_ familyId: String, memberId: String? = nil, cursor: String? = nil) async throws -> CollectedHistory<PregnancyOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await pregnancies(familyId, memberId: memberId, cursor: c)
        }
    }

    func pregnancyLogHistory(_ familyId: String, pregnancyId: String, start: String? = nil, end: String? = nil,
                             cursor: String? = nil) async throws -> CollectedHistory<PregnancyLogOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await pregnancyLogs(familyId, pregnancyId: pregnancyId, start: start, end: end, cursor: c)
        }
    }

    func episodeHistory(_ familyId: String, memberId: String? = nil, start: String? = nil, end: String? = nil,
                        cursor: String? = nil) async throws -> CollectedHistory<EpisodeOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await episodes(familyId, memberId: memberId, start: start, end: end, cursor: c)
        }
    }

    func geneticVariantHistory(_ familyId: String, memberId: String? = nil, cursor: String? = nil) async throws -> CollectedHistory<GeneticVariantOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await geneticVariants(familyId, memberId: memberId, cursor: c)
        }
    }

    func careProviderHistory(_ familyId: String, memberId: String? = nil, cursor: String? = nil) async throws -> CollectedHistory<CareProviderOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await careProviders(familyId, memberId: memberId, cursor: c)
        }
    }

    func insurancePolicyHistory(_ familyId: String, memberId: String? = nil, cursor: String? = nil) async throws -> CollectedHistory<InsurancePolicyOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await insurancePolicies(familyId, memberId: memberId, cursor: c)
        }
    }

    func insuranceClaimHistory(_ familyId: String, memberId: String? = nil, policyId: String? = nil,
                               cursor: String? = nil) async throws -> CollectedHistory<InsuranceClaimOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await insuranceClaims(familyId, memberId: memberId, policyId: policyId, cursor: c)
        }
    }

    func medicalExpenseHistory(_ familyId: String, memberId: String? = nil, policyId: String? = nil,
                               cursor: String? = nil) async throws -> CollectedHistory<MedicalExpenseOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await medicalExpenses(familyId, memberId: memberId, policyId: policyId, cursor: c)
        }
    }

    func foodEntryHistory(_ familyId: String, memberId: String?, start: String? = nil, end: String? = nil,
                          cursor: String? = nil) async throws -> CollectedHistory<FoodEntryOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await foodEntries(familyId, memberId: memberId, start: start, end: end, cursor: c)
        }
    }

    func workoutSessionHistory(_ familyId: String, memberId: String, start: String? = nil, end: String? = nil,
                               cursor: String? = nil, maxPages: Int = historyMaxPages) async throws -> CollectedHistory<WorkoutSessionOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor, maxPages: maxPages) { c in
            try await workoutSessions(familyId, memberId: memberId, start: start, end: end, cursor: c)
        }
    }

    /// One page at a time: the log has no end anyone reads to, so "Load more" is a page.
    func auditHistory(_ familyId: String, filter: AuditFilter, cursor: String? = nil) async throws -> CollectedHistory<AuditEntryOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor, maxPages: 1) { c in
            try await auditLog(familyId, limit: 100, cursor: c, actor: filter.actor, q: filter.query, start: filter.start, end: filter.end)
        }
    }

    func intakeSubmissionHistory(_ familyId: String, memberId: String? = nil, status: String? = nil,
                                 cursor: String? = nil) async throws -> CollectedHistory<IntakeSubmissionSummaryOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await intakeSubmissions(familyId, status: status, memberId: memberId, cursor: c)
        }
    }

    func labPanelHistory(_ familyId: String, memberId: String? = nil, cursor: String? = nil) async throws -> CollectedHistory<LabPanelOut> {
        try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await labPanels(familyId, memberId: memberId, cursor: c)
        }
    }

    /// One analyte's trend. Each server page is ascending by date WITHIN the page and later pages are
    /// OLDER, so the collected window is re-sorted oldest → newest (by date, then id) for the chart.
    func analyteTrendHistory(_ familyId: String, memberId: String, analyte: String,
                             cursor: String? = nil) async throws -> CollectedHistory<LabTrendPoint> {
        var window = try await collectHistoryWindow(idOf: { $0.id }, startCursor: cursor) { c in
            try await analyteTrend(familyId, memberId: memberId, analyte: analyte, cursor: c)
        }
        window.items = sortTrendPoints(window.items)
        return window
    }
}

/// Oldest → newest, ties by id, so a merged continuation keeps the chart's order.
func sortTrendPoints(_ points: [LabTrendPoint]) -> [LabTrendPoint] {
    points.sorted { ($0.collected_on, $0.id) < ($1.collected_on, $1.id) }
}
