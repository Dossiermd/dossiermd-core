import Foundation

/// Rejected locally before dispatch. TWIN: Android data/offline/KnownOfflineApi.kt KnownOfflineException.
/// An ordinary URLError (including failed refresh after a 401) cannot establish non-dispatch.
struct KnownOfflineError: Error {
    /// Refused because the app lock covers the open login (``TokenStore/lockedInPlace``). It says
    /// nothing about the connection: no saved copy answers for it and the app is not marked offline.
    /// TWIN: Android `AppLockedException`.
    var appLocked = false
}

func isAppLocked(_ error: Error?) -> Bool { (error as? KnownOfflineError)?.appLocked == true }

/// DossierMD could not be reached, and the copy saved on this device is there but cannot be opened.
/// Still "unreachable" to `OfflinePolicy.isTransportFailure`. TWIN: Android `SavedCopyUnreadableException`.
struct SavedCopyUnreadableError: Error {}

/// Thrown by `ApiService` in place of DossierMD's JSON 426 `client_upgrade_required` (exactly
/// `isClientUpgradeRequired`; any other 426 stays an ordinary `ApiError`). It counts as a transport
/// failure on purpose, so every caller treats the request as "could not ask"
/// (``OfflinePolicy/isUnreachable(_:)``): a read falls back to the vault, a quick-log is queued, a
/// replay drain stops with every entry live, and a refresh is unreachable (tokens kept). Never a
/// session rejection, and no 4xx `ApiError` for a refusal rule to park.
/// TWIN: Android data/Network.kt `ClientUpgradeRequiredException` (ADR-0062).
struct ClientUpgradeRequiredError: Error {}

/// The ONE rule for what a failed request means for the **session**, plus the deadlines that stop
/// the app waiting on a network that isn't answering.
///
/// Port of `data/offline/OfflinePolicy.kt` — pure by design, so the decision that can cost a user
/// their account and their offline snapshot is unit-testable without a device. Keep the rule and
/// the deadline numbers identical to the Kotlin twin (pinned in `OfflinePolicyTests`).
enum OfflinePolicy {
    // TWIN: Android OfflinePolicy.retryBlockReason; elapsed milliseconds, never medical dates.
    static let FORM_RETRY_MAX_AGE_MS: Int64 = 6 * 86_400_000
    /// A week inside the year the server keeps a queued kind's receipt (`QUEUE_RETENTION_DAYS`,
    /// app/services/idempotency.py): resent after that, an entry whose answer was lost would be saved
    /// twice. Pinned by tests/test_idempotency.py.
    static let QUEUE_RETRY_MAX_AGE_MS: Int64 = 358 * 86_400_000

    /// How far the phone's clock may step back and the entry still be sent. A network time correction
    /// between two attempts is ordinary; parking an entry for it would stop a dose from ever being sent.
    /// An age can come out too low by at most this, which both limits above leave room for.
    static let CLOCK_STEP_BACK_MS: Int64 = 86_400_000

    static func retryBlockReason(_ capturedAtEpochMs: Int64?, _ lastObservedAtEpochMs: Int64?, _ nowEpochMs: Int64,
        _ elapsedAgeMs: Int64? = nil, maxAgeMs: Int64 = QUEUE_RETRY_MAX_AGE_MS) -> String? {
        guard let capture = capturedAtEpochMs, capture > 0 else { return "clock" }
        if let last = lastObservedAtEpochMs, last < capture { return "clock" }
        if let elapsed = elapsedAgeMs, elapsed < 0 { return "clock" }
        let latest = lastObservedAtEpochMs ?? capture
        if nowEpochMs < latest - CLOCK_STEP_BACK_MS { return "clock" }
        return max(nowEpochMs - capture, latest - capture, elapsedAgeMs ?? 0) >= maxAgeMs ? "expired" : nil
    }

    /// Check only after DossierMD's successful live /me read, never a vault fallback or failure.
    /// TWIN: android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt `vaultFamilyStillMember`.
    static func vaultFamilyStillMember(_ vaultFamilyId: String?, _ memberships: [String]) -> Bool {
        guard let vaultFamilyId else { return true }
        return memberships.contains(vaultFamilyId)
    }

    /// How long a session restore (cold start, or after a biometric/PIN unlock) waits for the
    /// network before opening from the encrypted vault instead.
    ///
    /// This is what stops the lock screen freezing on a hospital network that associates but never
    /// routes: there, nothing fails fast — each request runs to `timeoutIntervalForRequest` — so
    /// without a deadline the user watches a dead screen through five of them in a row. A healthy
    /// network answers well inside this, so the online path is unchanged.
    static let sessionDeadline: TimeInterval = 4

    /// Hard cap on ONE read at a SCREEN call site (`UI/Loadable.swift` and the bespoke bounded
    /// reads). Generous — this is a backstop against an unbounded stall, not a latency target.
    /// This is the OUTER bound; the vault's own network attempt is ``vaultAttemptDeadline``.
    static let readDeadline: TimeInterval = 20

    /// Hard cap on the network attempt made INSIDE `OfflineFallbackApi` before the encrypted
    /// snapshot answers instead — and therefore strictly shorter than ``readDeadline``.
    ///
    /// The ordering is the whole point, not the number. With one shared bound the screen's timer,
    /// installed first, wins a tie and cancels the fallback mid-attempt — so on a network that
    /// associates but never routes, the one condition the vault exists for, the snapshot on disk
    /// was never read and every later read paid the full deadline again. The 8 s gap is for
    /// reading and decrypting the snapshot inside the outer bound, and 12 s is still above the
    /// 10 s URLSession inactivity timeout (Network.swift), so an answer that is merely slow gets
    /// its chance.
    static let vaultAttemptDeadline: TimeInterval = 12

    /// Hard cap on the network-first attempt of ONE quick-log write before it is captured into
    /// the offline queue instead. Below the 10 s URLSession
    /// inactivity timeout by design: DNS and a network that never routes don't fail fast, so
    /// without it "Saving…" sat out the socket timeout before the entry was queued.
    static let writeDeadline: TimeInterval = 6

    /// Hard cap on ONE user-blocking write that is not a quick-log (the intake submit, voice
    /// apply). Strictly longer than ``writeDeadline``, so a form that saves through the quick-log
    /// path still lets the capture win the race and queue the entry instead of reporting a failure.
    static let formWriteDeadline: TimeInterval = 20

    /// Hard cap on a request that legitimately moves a lot of bytes or does real server-side work:
    /// document uploads and the backup/archive downloads. Twin of web `LONG_REQUEST_TIMEOUT_MS`.
    /// The session's 10 s inactivity timer is the wrong bound at both ends: it never fires while a
    /// slow upload is still progressing, and it fires before a server that builds the whole ZIP
    /// first has sent a byte.
    static let longRequestDeadline: TimeInterval = 300

    // TWIN: Android OfflinePolicy; recovery can outlive the 4-second startup UI budget.
    static let recoveryDeadline: TimeInterval = 20
    static let recoveryRetryInitial: TimeInterval = 2
    static let recoveryRetryMax: TimeInterval = 30

    /// True when a response said this session is no longer valid (HTTP 401/403).
    ///
    /// Everything else — no network, DNS failure, a timeout, a 5xx, a captive portal answering
    /// HTML that fails to decode — means "we couldn't reach DossierMD right now" and must NEVER
    /// clear tokens or wipe the offline vault. Offline is precisely when that snapshot matters,
    /// and a signed-out user with no signal cannot sign back in.
    ///
    /// This reads ANY 401/403 as a rejection — a captive portal's HTML 403 included — so it stays
    /// the rule only for sites that decide what to RENDER. A site where a rejection DESTROYS the
    /// session (clears the tokens, wipes the vault or the unsynced write queue) must use
    /// ``isApiRejection(_:)``.
    static func isSessionRejected(_ error: Error?) -> Bool {
        guard let api = error as? ApiError else { return false }
        return (api.status == 401 || api.status == 403) && !isSecurityHold(api)
    }

    /// True for the 403 `{code:"security_hold"}` a session on a new device gets from a sensitive
    /// change. It says "not yet", about that one change: the session is valid,
    /// so a screen must keep its form and show `detail.message`, and ``isSessionRejected(_:)`` is
    /// false. It stays an ``isApiRejection(_:)``: DossierMD answered, so nothing queues and no
    /// vault answers. Android twin: same name.
    static func isSecurityHold(_ error: Error?) -> Bool {
        guard let api = error as? ApiError, api.status == 403, isApiRejection(api) else { return false }
        return api.structuredDetail?["code"] as? String == "security_hold"
    }

    /// DossierMD itself said the person asked for is gone (404) or not this login's to see (403).
    /// Android twin: same name.
    static func isPersonRefusal(_ error: Error?) -> Bool {
        isApiRejection(error, statusCodes: [403, 404]) && !isSecurityHold(error)
    }

    /// True when a 401/403 came from DossierMD ITSELF rather than from a network appliance in
    /// front of it.
    ///
    /// Hotel, hospital and airport captive portals answer with their own sign-in page — a `403`
    /// in `text/html`, no `detail` — and so does a self-hosted reverse-proxy auth gate. Reading
    /// that as the server ending the session wiped the offline vault and the un-replayed write
    /// queue at the one moment they matter. Our API (FastAPI) answers every error as JSON, so the
    /// content type is the discriminator; a response with no content type is not our API either.
    ///
    /// Twin of Android `OfflinePolicy.isApiRejection`.
    static func isApiRejection(_ error: Error?, statusCodes: Set<Int> = [401, 403]) -> Bool {
        guard let api = error as? ApiError, statusCodes.contains(api.status),
              let contentType = api.contentType else { return false }
        return contentType.range(of: "json", options: .caseInsensitive) != nil
    }

    /// True when the request got no answer at all: any `URLError` (no network, DNS, TLS, a
    /// timeout) except `.cancelled`, or the distinct pre-dispatch known-offline sentinel.
    ///
    /// URLSession reports a cancelled task as `URLError(.cancelled)`, and SwiftUI cancels a
    /// screen's read as soon as the user navigates away. Counting that as "offline" served the
    /// vault and marked the whole app offline, which started a recovery loop; for a write it
    /// queued a request that may already have reached the server, to be sent a second time.
    ///
    /// Also ``ClientUpgradeRequiredError`` (ADR-0062): DossierMD's 426 `client_upgrade_required`
    /// is about this build, never about the request, so it reads as "could not ask".
    static func isTransportFailure(_ error: Error?) -> Bool {
        if error is KnownOfflineError || error is ClientUpgradeRequiredError || error is SavedCopyUnreadableError { return true }
        guard let url = error as? URLError else { return false }
        return url.code != .cancelled
    }

    /// True when this failure means "we could not ask DossierMD", whatever shape it arrived in —
    /// the ONE gate for answering a read from the vault snapshot and for capturing a write into
    /// the offline queue.
    ///
    /// Three shapes: a transport failure (``isTransportFailure(_:)``); any 5xx, which is a proxy
    /// or load balancer saying the server behind it is down or restarting, or the server failing
    /// mid-request; and a 401/403 that did NOT come from our API (``isApiRejection(_:)`` false).
    /// Everything else — 400/404/409/422, a JSON 401/403, a 2xx body that fails to decode — is
    /// DossierMD answering, and must surface now: a validation error queued for replay only
    /// fails again later, out of sight. Deciding this by `URLError` alone meant a proxy's 502
    /// during a server restart skipped both the vault and the queue.
    ///
    /// Twin of Android `OfflinePolicy.isUnreachable`.
    static func isUnreachable(_ error: Error?) -> Bool {
        if isTransportFailure(error) { return true }
        guard let api = error as? ApiError else { return false }
        return api.status >= 500 || ((api.status == 401 || api.status == 403) && !isApiRejection(api))
    }

    /// Run `work` with a hard deadline, returning nil if it doesn't finish in time.
    ///
    /// The deadline bounds the CALLER, whatever the work does. The work runs in its own task and
    /// races a timer: the first to finish settles the result and the other is cancelled. This
    /// used to be a task group, and a task group cannot return until every child has finished —
    /// so work that ignored cancellation (a waiter parked on another task's token refresh) held a
    /// 4-second session restore until that work ended by itself. Abandoned work is therefore
    /// cancelled, not awaited, and may still be winding down after this returns.
    ///
    /// A thrown error propagates (callers still need to tell a 401 from a dropped socket — see
    /// ``isApiRejection(_:)`` and ``isUnreachable(_:)``). A cancelled caller gets a
    /// `CancellationError` straight away, never a nil that would read as "timed out".
    static func withDeadline<T: Sendable>(
        _ seconds: TimeInterval,
        _ work: @escaping @Sendable () async throws -> T,
        scheduler: any DeadlineScheduler = SystemDeadlineScheduler.shared
    ) async throws -> T? {
        let race = DeadlineRace<T>()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                race.start(continuation, seconds: seconds, scheduler: scheduler, work: work)
            }
        } onCancel: {
            race.settle(.failure(CancellationError()))
        }
    }
}

/// The one-shot outcome of ``OfflinePolicy/withDeadline(_:_:)``: whichever of the work, the timer
/// or the caller's cancellation arrives first resumes the caller, and the rest are ignored.
private final class DeadlineRace<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<T?, Error>?
    private var outcome: Result<T?, Error>?
    private var worker: Task<Void, Never>?
    private var timer: DeadlineCancellation?

    func start(
        _ continuation: CheckedContinuation<T?, Error>,
        seconds: TimeInterval,
        scheduler: any DeadlineScheduler,
        work: @escaping @Sendable () async throws -> T
    ) {
        lock.lock()
        // The caller was cancelled before the race began: answer at once and start nothing.
        if let outcome {
            lock.unlock()
            continuation.resume(with: outcome)
            return
        }
        self.continuation = continuation
        lock.unlock()
        let worker = Task {
            do { self.settle(.success(try await work())) } catch { self.settle(.failure(error)) }
        }
        installWorker(worker)
        // A scheduler may fire inline. Register outside the lock, cancel late handles too.
        installTimer(scheduler.schedule(after: seconds) { self.settle(.success(nil)) })
    }

    private func installWorker(_ value: Task<Void, Never>) {
        lock.lock()
        let settled = outcome != nil
        if !settled { worker = value }
        lock.unlock()
        if settled { value.cancel() }
    }
    private func installTimer(_ value: DeadlineCancellation) {
        lock.lock()
        let settled = outcome != nil
        if !settled { timer = value }
        lock.unlock()
        if settled { value.cancel() }
    }

    func settle(_ result: Result<T?, Error>) {
        lock.lock()
        guard outcome == nil else {
            lock.unlock()
            return
        }
        outcome = result
        let continuation = self.continuation, worker = self.worker, timer = self.timer
        self.continuation = nil
        self.worker = nil
        self.timer = nil
        lock.unlock()
        worker?.cancel()
        timer?.cancel()
        continuation?.resume(with: result)
    }
}

// TWIN: Android RetryClock. Invalid/overflowing OS times become an untrustworthy sentinel.
struct RetryClock {
    let wallMs: () -> Int64
    let monotonicMs: () -> Int64
    static let system = RetryClock(
        wallMs: { milliseconds(Date().timeIntervalSince1970) },
        // Counts the time the phone sleeps (systemUptime does not): a reading can wait hours in a pocket.
        monotonicMs: { Int64(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1_000_000) }
    )
    private static func milliseconds(_ seconds: TimeInterval) -> Int64 {
        let value = seconds * 1000
        guard value.isFinite, value >= 0, value < Double(Int64.max) else { return -1 }
        return Int64(value)
    }
}

// TWIN: Android OfflinePolicy.kt. No clock policy or timeout values change here.
struct DeadlineCancellation: Sendable {
    private let action: @Sendable () -> Void
    init(_ action: @escaping @Sendable () -> Void) { self.action = action }
    func cancel() { action() }
}
protocol DeadlineScheduler: Sendable {
    func schedule(after: TimeInterval, fire: @escaping @Sendable () -> Void) -> DeadlineCancellation
}
struct SystemDeadlineScheduler: DeadlineScheduler {
    static let shared = SystemDeadlineScheduler()
    func schedule(after: TimeInterval, fire: @escaping @Sendable () -> Void) -> DeadlineCancellation {
        let item = DispatchWorkItem(block: fire)
        DispatchQueue.global().asyncAfter(deadline: .now() + after, execute: item)
        return DeadlineCancellation { item.cancel() }
    }
}
