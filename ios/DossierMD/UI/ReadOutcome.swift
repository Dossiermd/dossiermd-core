import Foundation

// The read decisions of the screens that read outside `loadTask` (UI/Loadable.swift): global
// search, the DICOM/CDA viewers and member avatars. Foundation only,
// so each decision is unit-tested without a view (DossierMDTests/ReadOutcomeTests.swift).

/// How ONE bounded screen read settled.
///
/// Three outcomes, not two, because a read can end without an answer the screen should show.
/// SwiftUI cancels a `.task` when its view leaves or its id changes (a new keystroke, another
/// slice), and URLSession then reports its own task as `URLError(.cancelled)` — an ERROR, which a
/// plain `catch` took for a failed read: search flashed "No matches." under the query still being
/// typed, and a closed DICOM viewer went on to call its unsupported-format fallback and download
/// the file.
enum ReadOutcome<T> {
    case loaded(T)
    case failed(Error)
    /// The caller left or was replaced. Change nothing: the read that replaced it owns the state.
    case cancelled
}

/// Run one screen read under a hard deadline and settle it as a ``ReadOutcome``.
///
/// URLSession's own timeout is per-read INACTIVITY (Network.swift), so a link that delivers a few
/// bytes at a time never trips it and a spinner sat there until the session's 10-minute resource
/// cap. The deadline ends it as `URLError(.timedOut)`, a transport failure
/// (`OfflinePolicy.isTransportFailure`), so it reads as "couldn't reach DossierMD" everywhere.
///
/// Twin of Android `boundedRead` (ui/Screens.kt) and, under `OfflinePolicy.longRequestDeadline`,
/// of `boundedDocumentRead` (ui/Documents.kt). Behind the app lock it waits for the unlock, like
/// `LoadState.bounded`.
func boundedRead<T: Sendable>(
    _ deadline: TimeInterval = OfflinePolicy.readDeadline,
    _ work: @escaping @Sendable () async throws -> T
) async -> ReadOutcome<T> {
    do {
        try await HiddenShell.awaitShown()
        let value = try await OfflinePolicy.withDeadline(deadline, work)
        // An answer that landed after the caller left belongs to nobody.
        if Task.isCancelled { return .cancelled }
        guard let value else { return .failed(URLError(.timedOut)) }
        return .loaded(value)
    } catch {
        // The caller's cancellation, however the work reported it (`URLError(.cancelled)`
        // included), is never a failure to show.
        if Task.isCancelled || error is CancellationError { return .cancelled }
        if isAppLocked(error) {
            return await HiddenShell.pauseForLock() ? await boundedRead(deadline, work) : .cancelled
        }
        return .failed(error)
    }
}

// MARK: - Global search (Screens/SearchScreen.swift)

/// What the search screen's results area shows.
enum SearchPhase: Equatable {
    case loading, failed, noMatches, results
}

/// The debounced search's results, settled from one bounded read. Twin of the Android
/// SearchScreen's `hits` / `truncated` / `loading` / `error` state.
struct SearchRead: Equatable {
    private(set) var hits: [SearchHit] = []
    private(set) var truncated = false
    private(set) var loading = false
    private(set) var failed = false

    /// `.failed` is not `.noMatches`: a search that never reached DossierMD used to say
    /// "No matches." — a false negative about somebody's records.
    var phase: SearchPhase {
        if loading { return .loading }
        if failed { return .failed }
        return hits.isEmpty ? .noMatches : .results
    }

    /// The query is too short to search.
    mutating func clear() {
        hits = []
        truncated = false
        loading = false
        failed = false
    }

    /// A search is on its way (a keystroke settling, or Retry).
    mutating func begin() {
        loading = true
        failed = false
    }

    mutating func settle(_ outcome: ReadOutcome<SearchResults>) {
        switch outcome {
        case .cancelled:
            // A newer keystroke (or the screen leaving) replaced this search. Writing here put
            // "No matches." and `loading = false` under the search that replaced it.
            return
        case .loaded(let results):
            hits = results.hits
            truncated = results.truncated
            failed = false
        case .failed:
            hits = []
            failed = true
        }
        loading = false
    }
}

// MARK: - Document viewers (Screens/DicomViewer.swift, Screens/CdaViewer.swift)

/// What a document viewer shows once its bytes' read and their decode have settled.
enum DocumentPreviewStep<Decoded> {
    case ready(Decoded)
    /// The bytes arrived and do not decode: the ONLY case the caller's download fallback is for.
    case unsupported
    /// The bytes never arrived: "Couldn't load" and Retry. `try?` used to turn a failed fetch into
    /// nil bytes, and nil bytes decode to nothing, so an offline tap on a scan said "can't be
    /// previewed", started a download that failed too, and then said "downloaded".
    case fetchFailed
}

/// ``loadDocumentPreview``'s default bound, named so a test pins it: a whole document gets the
/// transfer budget, never the screen-read one. Twin: Android `boundedDocumentRead`
/// (ui/Documents.kt).
let DOCUMENT_PREVIEW_DEADLINE: TimeInterval = OfflinePolicy.longRequestDeadline

/// Read one whole document under the long-request deadline and decode it off the main actor.
/// nil when the read was cancelled (the viewer closed, another slice was chosen): the caller
/// changes nothing and calls no fallback.
///
/// The long bound, not the screen-read one: a document is limited only by the upload cap, and a
/// CR/DX slice is a whole radiograph, so tens of megabytes on one bar legitimately take minutes.
/// Twin of Android `boundedDocumentRead` + the viewers' `SliceState.Failed` (ui/DicomViewer.kt).
func loadDocumentPreview<Decoded: Sendable>(
    deadline: TimeInterval = DOCUMENT_PREVIEW_DEADLINE,
    read: @escaping @Sendable () async throws -> Data,
    decode: @escaping @Sendable (Data) -> Decoded?
) async -> DocumentPreviewStep<Decoded>? {
    switch await boundedRead(deadline, read) {
    case .cancelled:
        return nil
    case .failed:
        return .fetchFailed
    case .loaded(let bytes):
        let decoded = await Task.detached(priority: .userInitiated) { decode(bytes) }.value
        if Task.isCancelled { return nil }
        guard let decoded else { return .unsupported }
        return .ready(decoded)
    }
}

extension DocumentPreviewStep {
    /// What the series viewer may keep of this slice (a stored nil = decoded-but-unsupported).
    /// A fetch failure is never kept: it was cached as "unsupported", so a slice that failed once
    /// on a bad link could not be seen again until it scrolled out of the window.
    func remember(in cache: inout [String: Decoded?], as id: String) {
        switch self {
        case .ready(let decoded): cache.updateValue(decoded, forKey: id)
        case .unsupported: cache.updateValue(nil, forKey: id)
        case .fetchFailed: break
        }
    }
}

// MARK: - Member avatars (UI/MemberAvatar.swift)

/// The negative side of the avatar cache: which member's photo could not REACH DossierMD, when,
/// and under which `OfflineState.recoveryVersion`. Twin of Android `AvatarFailure` /
/// `avatarFailures` / `failedRecently` (ui/MemberAvatar.kt).
final class AvatarFailures: @unchecked Sendable {
    private struct Failure {
        let recoveryVersion: Int
        let at: Date
    }

    // Same bound as the positive cache.
    private static let limit = 64
    private let lock = NSLock()
    private var entries: [String: Failure] = [:]

    /// Remember a read that could not reach DossierMD. Only that class: a recovery sweep is what
    /// repairs it, whereas a JSON 401/403 or a 404 is the server answering, and a cancelled read
    /// (the row scrolled away) says nothing about the photo at all.
    func note<T>(_ outcome: ReadOutcome<T>, for memberId: String, recoveryVersion: Int, at: Date) {
        guard case .failed(let error) = outcome, OfflinePolicy.isUnreachable(error) else { return }
        lock.lock()
        defer { lock.unlock() }
        if entries[memberId] == nil, entries.count >= Self.limit,
           let oldest = entries.min(by: { $0.value.at < $1.value.at })?.key {
            entries.removeValue(forKey: oldest)
        }
        entries[memberId] = Failure(recoveryVersion: recoveryVersion, at: at)
    }

    /// Whether `memberId`'s photo failed under this `recoveryVersion` less than
    /// `OfflinePolicy.recoveryRetryMax` ago (the slowest the recovery loop itself retries).
    ///
    /// Bounded in time as well as by the sweep because the photo is not a vaulted read: a failure
    /// on it alone (a 502 while a server restarts, a read that ran out its deadline) never takes
    /// the app offline, so no sweep follows, and a version-only entry would show "no photo" for the
    /// rest of the process. A clock stepped backwards asks again rather than suppressing.
    func failedRecently(_ memberId: String, recoveryVersion: Int, now: Date) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard let failure = entries[memberId], failure.recoveryVersion == recoveryVersion else { return false }
        return (0 ..< OfflinePolicy.recoveryRetryMax).contains(now.timeIntervalSince(failure.at))
    }

    /// A new photo was uploaded: ask for it at once.
    func remove(_ memberId: String) {
        lock.lock()
        defer { lock.unlock() }
        entries.removeValue(forKey: memberId)
    }
}
