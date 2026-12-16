import Foundation

struct ExplanationRead { let out: ExplanationOut; var savedAt: Int64? = nil; var isSaved = false }
struct ExplanationOpening { var preview: SourcePreviewOut? = nil; var saved: ExplanationRead? = nil; var comparison: ExplanationRead? = nil }

/// ONE reader call from a screen, under the OUTER `OfflinePolicy.readDeadline` (the access's own
/// network budget is the inner one). Past it the call is "could not reach DossierMD",
/// `URLError(.timedOut)`; a caller that left gets `CancellationError`. Twin of `boundedRead`.
func boundedExplanationRead<T: Sendable>(_ work: @escaping @Sendable () async throws -> T) async throws -> T {
    guard let value = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, work) else { throw URLError(.timedOut) }
    return value
}

/// Shared reader-selection path for cached ordinary results and comparisons. Connectivity
/// indicators are not authorization: only the guarded artifact read may choose saved fallback.
func selectCachedExplanation(_ family: String, _ cached: ExplanationRead, _ source: SourceRef, _ member: String?, read: (String, String) async throws -> ExplanationRead) async throws -> ExplanationRead {
    let selected = try await read(family,cached.out.id)
    guard selected.out.id == cached.out.id else { throw ExplanationJSONError.invalid }
    if let primary = selected.out.result?.sources.first {
        guard primary.family_id == family, primary.source == source, member == nil || primary.member_id == member else { throw ExplanationJSONError.invalid }
    }
    return selected
}

/// State shared by mounted discovery, polling and authoritative cache revocation.
struct RecordExplanationReading {
    var id: String?
    var read: ExplanationRead?
    var evidence: EvidenceBlock?
    var original: SourceRef?
    mutating func openOriginal() { original = evidence?.source }
    mutating func opened(_ opening: ExplanationOpening) {
        id = id ?? opening.saved?.out.id ?? opening.preview?.latest_result_id
        read = opening.saved?.out.id == id ? opening.saved : nil
        evidence = nil
    }
    mutating func discard() { id = nil; read = nil; evidence = nil; original = nil }
}

/// The reader's status line, and `readFailed`: the last read could not reach DossierMD, so the
/// reason copy is withheld. One model of who may retire a line, name for name with the Android
/// twin `RecordExplanationStatus` (ui/RecordExplanation.kt), pinned by the same steps in
/// `testTheReaderStatusLineHasOneLifetime` and Android's `the reader status line has one lifetime`:
/// - A write clears the line when it starts (`writeStarted`). If it fails it says its own outcome
///   whatever else moved meanwhile, unless the reader was withdrawn since it started
///   (`withdrawnSince`; only `withdrawn`, which the reader's `invalidate()` calls, moves that): the
///   withdrawal's own line says why.
/// - A discovery clears the line when it starts (`discoveryStarted`). When it lands it retires only
///   a read failure said before it started, never a line said while it ran (`discoveryLanded`).
/// - A poll tick that lands retires only a failed read's line (`pollLanded`). A write's outcome or a
///   notice stays, or a tick every 2 s while an explanation generates would wipe it unread.
struct RecordExplanationStatus {
    private(set) var line: String?
    private(set) var readFailed = false
    private var lineIsRead = false
    /// How many lines have been said; `failedAt` is the count when `readFailed` was last set.
    private var said = 0
    private var failedAt = 0
    private var withdrawals = 0
    /// A write's outcome or a notice about what changed.
    mutating func say(_ line: String?) { self.line = line; lineIsRead = false; said += 1 }
    /// A discovery or poll read failed; `unreachable` when DossierMD could not be asked.
    mutating func failedRead(_ line: String, unreachable: Bool) { self.line = line; lineIsRead = true; readFailed = unreachable; said += 1; failedAt = said }
    /// Returns the mark its `discoveryLanded(since:)` takes.
    mutating func discoveryStarted() -> Int { line = nil; lineIsRead = false; return said }
    mutating func discoveryLanded(since mark: Int) { if failedAt <= mark { readFailed = false } }
    mutating func pollLanded() {
        readFailed = false
        if lineIsRead { line = nil; lineIsRead = false }
    }
    /// The reader's content was withdrawn (`invalidate()`).
    mutating func withdrawn() { withdrawals += 1 }
    /// Returns the mark its `withdrawnSince` takes.
    mutating func writeStarted() -> Int { say(nil); return withdrawals }
    func withdrawnSince(_ mark: Int) -> Bool { withdrawals != mark }
}

// Twin: Android RecordExplanationAccess. No queued writes or prefetching.
final class RecordExplanationAccess {
    private let api: ApiService
    private let vault: OfflineVault?
    /// The network budget of ONE read or discovery that can answer from a saved copy. An INNER
    /// bound, strictly shorter than the screen's `OfflinePolicy.readDeadline`, as the vault
    /// fallback's is: otherwise on a network that
    /// never answers the screen's timer wins and the saved copy is never read. ONE budget for the
    /// whole call, because discovery that falls back re-reads the artifact, and two full attempts
    /// would outlast the screen. Injectable so a test can stall the network without waiting 12 s.
    private let attemptBudget: TimeInterval
    private var cache: RecordExplanationCache? { vault.map(RecordExplanationCache.init) }
    init(_ api: ApiService, _ vault: OfflineVault?, attemptBudget: TimeInterval = OfflinePolicy.vaultAttemptDeadline) {
        self.api = api; self.vault = vault; self.attemptBudget = attemptBudget
    }
    /// One network attempt inside what is left of the budget ending at `deadline`. Past it the
    /// attempt is "could not reach DossierMD" (`URLError(.timedOut)`), as in OfflineFallbackApi;
    /// a caller that left gets `CancellationError` from `withDeadline`.
    private func attempt<T: Sendable>(_ deadline: Date, _ call: @escaping @Sendable () async throws -> T) async throws -> T {
        let remaining = deadline.timeIntervalSinceNow
        guard remaining > 0, let value = try await OfflinePolicy.withDeadline(remaining, call) else { throw URLError(.timedOut) }
        return value
    }
    private func stamp(_ family: String) throws -> OfflineVault.ScopeStamp? {
        let stamp = vault?.scopeStamp()
        if let active = stamp?.family, active != family { throw CancellationError() }
        return stamp
    }
    private func check(_ stamp: OfflineVault.ScopeStamp?) throws {
        if let stamp { try vault?.withScope(stamp) {} }
    }
    /// Only DossierMD's own denial revokes a saved copy: a 401/403 must be its JSON
    /// (`OfflinePolicy.isApiRejection`). A captive portal's or proxy's HTML 403 means "we could not
    /// ask", and evicting on it deleted the saved explanation at the moment it was needed.
    private func revocation(_ e: ApiError) -> Bool {
        if OfflinePolicy.isApiRejection(e) || apiNotFound(e) { return true }
        let body = try? JSONSerialization.jsonObject(with: Data(e.body.utf8)) as? [String: String]
        return e.status == 422 && body?["detail"] == "excluded_from_processing"
    }
    /// DossierMD's own "not found" is JSON, as its 401/403 is (`isApiRejection`). A reverse proxy's
    /// or an older server's HTML 404 on the route says nothing about the saved copies.
    private func apiNotFound(_ e: ApiError) -> Bool { e.status == 404 && explanationAnswered(e) }
    private func authorized<T>(_ stamp: OfflineVault.ScopeStamp?, _ revision: Int64?, _ action: () throws -> T) throws -> T {
        try check(stamp)
        if let stamp, let revision, let cache { return try cache.withRevision(stamp, revision, action) }
        return try action()
    }
    func read(_ family: String, _ id: String) async throws -> ExplanationRead {
        let stamp = try stamp(family)
        return try await readCaptured(family, id, stamp, try stamp.flatMap { try cache?.revision($0) }, Date().addingTimeInterval(attemptBudget))
    }
    // The saved copy answers only when DossierMD could not be asked ([explanationTransportFailure]).
    // What DossierMD said itself surfaces, and a decode failure or a cancellation never authorizes it.
    private func readCaptured(_ family: String, _ id: String, _ stamp: OfflineVault.ScopeStamp?, _ revision: Int64?, _ deadline: Date) async throws -> ExplanationRead {
        try authorized(stamp, revision) {}
        do {
            let out = try await attempt(deadline) { [api] in try await api.explanation(family, id) }
            return try authorized(stamp, revision) {
                if let stamp { try cache?.put(stamp, out) }
                return ExplanationRead(out: out)
            }
        } catch {
            guard explanationTransportFailure(error) else {
                if let error = error as? ApiError {
                    try check(stamp)
                    if let stamp, revocation(error) { try cache?.removeIds(stamp, [id]) }
                }
                throw error
            }
            try Task.checkCancellation()
            try check(stamp)
            return try authorized(stamp, revision) {
                guard let stamp, let saved = try cache?.get(stamp, id) else { throw error }
                return ExplanationRead(out: saved.out, savedAt: saved.savedAt, isSaved: true)
            }
        }
    }
    func open(_ family: String, _ source: SourceRef) async throws -> ExplanationOpening {
        let stamp = try stamp(family)
        let revision = try stamp.flatMap { try cache?.revision($0) }
        let deadline = Date().addingTimeInterval(attemptBudget)
        do {
            let preview = try await attempt(deadline) { [api] in try await api.explanationSource(family, source.kind.rawValue, source.id) }
            return try authorized(stamp, revision) { ExplanationOpening(preview: preview) }
        } catch {
            guard explanationTransportFailure(error) else {
                if let error = error as? ApiError {
                    try check(stamp)
                    if let stamp, revocation(error) { try cache?.removeSource(stamp, source) }
                }
                throw error
            }
            try Task.checkCancellation()
            try check(stamp)
            guard let stamp else { throw error }
            let normal = try authorized(stamp, revision) { try cache?.primary(stamp, source) }
            let comparison = normal == nil ? try authorized(stamp, revision) { try cache?.comparison(stamp, source) } : nil
            guard let entry = normal ?? comparison else { throw error }
            // What is left of the same budget: a reachable denial still outranks the saved copy.
            let saved = try await readCaptured(family, entry.out.id, stamp, revision, deadline)
            try check(stamp)
            return normal != nil ? ExplanationOpening(saved: saved) : ExplanationOpening(comparison: saved)
        }
    }
    func saveQuestions(_ family: String, _ id: String, _ indices: [Int]) async throws -> ExplanationRead {
        let stamp = try stamp(family); let revision = try stamp.flatMap { try cache?.revision($0) }
        do {
            let response = try await api.saveExplanationQuestions(family, id, SavedQuestionsUpdate(indices: indices))
            try authorized(stamp, revision) {
                guard response.id == id else { throw ExplanationJSONError.invalid }
                if !explanationCacheEligible(response), let stamp { try cache?.removeIds(stamp, [id]) }
            }
            if response.result == nil { return ExplanationRead(out: response) }
            // A mutation response is not permission to display plaintext: a fresh authorized GET.
            // The PUT landed, so a confirming read DossierMD did not answer (a transport failure, a
            // 5xx, a proxy's page, an unreadable body) leaves the save unconfirmed, a timed-out
            // URLError as a deadline is, never "couldn't save". Its own answer still surfaces, and
            // revokes below. Twin: Android saveQuestions (InterruptedIOException).
            let confirmed: ExplanationOut
            do { confirmed = try await api.explanation(family, id) }
            catch let error where !explanationCancelled(error) && !explanationAnswered(error) { throw URLError(.timedOut) }
            return try authorized(stamp, revision) {
                guard confirmed.id == id else { throw ExplanationJSONError.invalid }
                if let stamp { try cache?.put(stamp, confirmed) }
                return ExplanationRead(out: confirmed)
            }
        } catch let error as ApiError {
            try authorized(stamp, revision) { if let stamp, revocation(error) { try cache?.removeIds(stamp, [id]) } }
            throw error
        }
    }
    func savedQuestions(_ family: String, _ member: String, _ cursor: String? = nil) async throws -> SavedQuestionsPage {
        let stamp = try stamp(family); let revision = try stamp.flatMap { try cache?.revision($0) }
        do {
            let page = try await api.savedExplanationQuestions(family, member, cursor)
            return try authorized(stamp, revision) {
                guard page.items.allSatisfy({ out in explanationCacheEligible(out) && out.result!.sources.allSatisfy { $0.family_id == family && $0.member_id == member } && !out.result!.saved_question_indices.isEmpty }) else { throw ExplanationJSONError.invalid }
                for out in page.items { if let stamp { try cache?.put(stamp, out) } }
                return page
            }
        } catch let error as ApiError {
            try authorized(stamp, revision) { if let stamp, revocation(error), let ids = try cache?.questions(stamp, member).map({ $0.out.id }) { try cache?.removeIds(stamp, ids) } }
            throw error
        }
    }
    func savedQuestionsOffline(_ family: String, _ member: String) throws -> [ExplanationRead] {
        guard let stamp = try stamp(family) else { return [] }
        return try cache?.questions(stamp, member).map { ExplanationRead(out: $0.out, savedAt: $0.savedAt, isSaved: true) } ?? []
    }
    func savedComparison(_ family: String, _ source: SourceRef) throws -> ExplanationRead? {
        // Discovery only. Selecting this candidate must use selectCachedExplanation/read.
        guard let stamp = try stamp(family), let entry = try cache?.comparison(stamp, source) else { return nil }
        return ExplanationRead(out: entry.out, savedAt: entry.savedAt, isSaved: true)
    }
    func savedPrimary(_ family: String, _ source: SourceRef) throws -> ExplanationRead? {
        // TWIN: Android data/RecordExplanationAccess.kt savedPrimary.
        // Copy authority only: this accessor never attempts the live source or catches its refusal.
        guard let stamp = try stamp(family), let entry = try cache?.primary(stamp, source) else { return nil }
        return ExplanationRead(out: entry.out, savedAt: entry.savedAt, isSaved: true)
    }
    func delete(_ family: String, _ id: String) async throws {
        let stamp = try stamp(family)
        try await api.deleteExplanation(family, id)
        try check(stamp)
        if let stamp { try cache?.removeIds(stamp, [id]) }
    }
    func revalidate() async throws {
        guard let vault, let cache else { return }
        let stamp = vault.scopeStamp()
        guard let family = stamp.family else { return }
        let ids = try cache.allIds(stamp)
        for start in stride(from: 0, to: ids.count, by: 100) {
            let batch = Array(ids[start..<min(start + 100, ids.count)])
            let revision = try cache.revision(stamp)
            do {
                let statuses = try await api.explanationCacheStatus(family, batch)
                try authorized(stamp, revision) { try cache.reconcile(stamp, batch, statuses) }
            } catch let error as ApiError {
                try authorized(stamp, revision) {
                    // DossierMD's own denial only (see [revocation]): a portal's HTML 403 emptied every saved id.
                    if OfflinePolicy.isApiRejection(error) || apiNotFound(error) { try cache.removeIds(stamp, ids) }
                }
                throw error
            }
        }
    }
}
func explanationPollInterval(_ state: ExplanationOutState, _ elapsedMs: Int64, _ visible: Bool, _ online: Bool) -> Int64? {
    guard visible, online, [.queued, .working].contains(state) else { return nil }
    return elapsedMs >= 30000 ? 10000 : 2000
}
func explanationReasonCopy(_ reason: ExplanationReason?) -> String {
    switch reason {
    case .excluded_from_processing: return "This source is marked private and cannot be processed."
    case .no_readable_text: return "No readable text is available for this source."
    case .selection_required: return "Choose at least one readable passage from the primary record."
    case .source_changed: return "The source changed after this explanation was saved."
    case .provider_unavailable: return "This saved explanation is temporarily unavailable. You can reread it or view basic details."
    case .invalid_model_output: return "The explanation could not be completed safely."
    case .model_context_limit: return "The selected content is too long. Choose fewer passages and try again."
    case .cancelled: return "The explanation was cancelled because the source or access changed."
    case nil: return "This explanation is unavailable."
    }
}
let SAVED_EXPLANATION_BANNER = "Saved explanation — current record not checked while offline"
/// The ONE gate for answering from a saved copy: DossierMD could not be asked
/// (`OfflinePolicy.isUnreachable` — a transport failure or the budget, any 5xx, an appliance's
/// non-JSON 401/403). A cancellation is not one (the caller left), and neither is a body that fails
/// to decode: here that is a DecodingError/ExplanationJSONError, never a URLError, so unlike the
/// Android twin no carve-out is needed. Twin: Android `explanationTransportFailure`.
func explanationTransportFailure(_ error: Error) -> Bool { OfflinePolicy.isUnreachable(error) }
/// A reader call that ended in a cancellation has nothing to report: the caller left, or the
/// saved-copy fence (`OfflineVault.withScope`, `RecordExplanationCache.withRevision`) saw the scope
/// or the saved copies change mid-call. A change that revokes announces itself through
/// `recordExplanationAuthorizationChanged`; this call's answer is only stale. Twin: Android rethrows
/// `CancellationException` in every reader catch.
func explanationCancelled(_ error: Error) -> Bool { error is CancellationError || (error as? URLError)?.code == .cancelled }
/// DossierMD itself refused: an `ApiError` in JSON, as all of its answers are (the content-type rule
/// of `OfflinePolicy.isApiRejection`), and not `OfflinePolicy.isUnreachable`. Only this withdraws what
/// the reader shows, drops a related record or revokes a saved copy. A cancellation, an unreachable
/// server, a proxy's HTML page and an unreadable answer are failed reads. Twin: Android
/// `recheckExplanationSource`.
func explanationAnswered(_ error: Error) -> Bool {
    guard let api = error as? ApiError, api.contentType?.range(of: "json", options: .caseInsensitive) != nil else { return false }
    return !OfflinePolicy.isUnreachable(api)
}

enum ExplanationRecheck { case current(SourceSnapshot?), unchecked, cancelled }
/// A related or earlier record re-checked by discovery. `.unchecked` when DossierMD could not be
/// asked (see `explanationAnswered`; a discovery answered from the saved copy included), so the
/// record stays as it was instead of reading as "no longer available". `.cancelled` when the check
/// was (`explanationCancelled`: the caller left, or the saved-copy fence moved mid-check), which
/// discovery ends on silently, never "Couldn't check the related records.". Twin: Android
/// `recheckExplanationSource`, which rethrows the fence's CancellationException.
func recheckExplanationSource(_ open: @escaping @Sendable () async throws -> ExplanationOpening) async -> ExplanationRecheck {
    do {
        let opening = try await boundedExplanationRead(open)
        return opening.preview == nil ? .unchecked : .current(opening.preview?.source)
    } catch { return explanationCancelled(error) ? .cancelled : explanationAnswered(error) ? .current(nil) : .unchecked }
}

enum SavedOriginal { case passages(SourceSnapshot), unchecked, denied }
/// What an Original opened from a saved copy (offline, or a historical explanation) shows: the
/// owner's saved passages when they are this person's. Offline alone is not a denial: with no saved
/// passages for the source it is not checked, as on Android (`allowed = saved || …`). A historical
/// owner without the source, or passages of another family or person, is.
func savedOriginal(_ owner: ExplanationOut?, _ source: SourceRef, _ family: String, _ member: String) -> SavedOriginal {
    guard let value = owner?.result?.sources.first(where: { $0.source == source }) else {
        return owner?.state == .historical || owner?.result?.historical == true ? .denied : .unchecked
    }
    return value.family_id == family && value.member_id == member ? .passages(value) : .denied
}

/// The saved questions shown when DossierMD could not be asked (offline, or unreachable): this
/// device's saved copies. None saved is not "none": nothing was checked, so `cause` surfaces
/// as a failed read.
func savedQuestionsNotChecked(_ saved: [ExplanationRead], _ cause: Error) throws -> [ExplanationOut] {
    guard !saved.isEmpty else { throw cause }
    return saved.map(\.out)
}
