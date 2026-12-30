import SwiftUI

// Port of android ui/OfflineState.kt.

/// Global offline-mode state — raised by the data layer whenever a
/// read is served from the encrypted offline vault, cleared by the next answer once the exit
/// dwell allows (``markReachable()``). Same singleton pattern as [SupportRefresh]/[ExportsRefresh]
/// (App/AppSignals.swift); @MainActor, so the data layer hops onto the main actor to write (the
/// Compose snapshot-state "safe from IO threads" parity).
@MainActor final class OfflineState: ObservableObject {
    static let shared = OfflineState()

    @Published private(set) var offline = false

    /// The phone itself is on a network, so while ``offline`` it is DossierMD that does not answer: its
    /// server is down, or a VPN it sits behind is off. Set from ``NetworkStatus``. TWIN: Android `hasInternet`.
    @Published var hasInternet = false

    // TWIN: Android OfflineState. A read invalidation, never a draft/view identity.
    @Published private(set) var recoveryVersion = 0

    /// `synced_at` (epoch ms) of the snapshot being shown, for the "data as of" banner.
    @Published private(set) var snapshotAt: Int64?

    /// Transient "Saved offline — will sync" confirmation from the repository's quick-log
    /// path — the iOS stand-in for Android's application-context Toast (the shell binds it
    /// to the `.toast` helper so no call site needs its own offline UI).
    @Published var toast: String?

    /// The clock the retry window and the exit dwell are measured on. A test seam.
    var now: () -> Date = { Date() }

    /// When ``retry()`` was last armed, or nil.
    private var retryArmedAt: Date?

    /// A ``retry()`` the user asked for, still waiting for an answer.
    ///
    /// It says ONE thing: the known-offline short-circuit is suspended, so a call it gates is
    /// attempted instead of being answered inside the app. It does NOT say the app is online:
    /// ``offline`` stays true, so the banner and the recovery loop carry on, and the next genuine
    /// answer is still an ordinary exit that bumps ``recoveryVersion``.
    ///
    /// Cleared by the attempt's own outcome, and expires on its own after
    /// ``OfflinePolicy/readDeadline`` — the longest a single attempt it opened can run — so a
    /// token nothing answered cannot suspend the short-circuit (or the dwell) for ever. ``now``
    /// is a wall clock, so a clock stepped backwards expires the token too: otherwise it would
    /// stay armed until the clock caught up — an hour, for an hour's step.
    var retryArmed: Bool {
        guard let at = retryArmedAt else { return false }
        return (0 ..< OfflinePolicy.readDeadline).contains(now().timeIntervalSince(at))
    }

    /// The ONE question an offline short-circuit asks: may this call be answered without trying?
    /// A short-circuit that reads ``offline`` instead can never be passed by a ``retry()``: the
    /// retried call is answered exactly as it was a moment earlier. Twin of Android `shortCircuit`.
    var shortCircuit: Bool { offline && !retryArmed }

    /// The shortest an offline episode may last before AUTOMATIC evidence (``markReachable()``)
    /// may end it. Also where the dwell starts again after a quiet spell (``flapWindow``).
    ///
    /// The ladder from here to ``maxDwell`` is the recovery loop's own backoff ladder (2 → 4 → 8
    /// → 16 → 30 s), so the app never leaves offline faster than recovery would have retried.
    /// Twin: Android `OfflineState.MIN_DWELL_MS` — keep the three numbers and the rule identical.
    static let minDwell: TimeInterval = OfflinePolicy.recoveryRetryInitial

    /// The longest the dwell grows to on a link that keeps flapping.
    static let maxDwell: TimeInterval = OfflinePolicy.recoveryRetryMax

    /// Going offline again this soon after leaving is a FLAP, and doubles the next dwell.
    ///
    /// Comfortably longer than the slowest way the same bad link trips offline again after an
    /// exit — a vaulted read's ``OfflinePolicy/vaultAttemptDeadline`` (12 s), restarted by the
    /// recovery sweep — and short enough that one blip an hour later starts again from ``minDwell``.
    static let flapWindow: TimeInterval = 60

    // Dwell bookkeeping.
    private var offlineSince = Date.distantPast
    private var lastExitAt: Date?
    private var dwell = OfflineState.minDwell

    /// Read the mounted screens again although the connection never went: what refused them is
    /// settled (new family keys). TWIN: Android `refreshReads`.
    func refreshReads() { recoveryVersion += 1 }

    /// The same after an unlock with the screens still mounted. Offline, the recovery itself reads
    /// again. TWIN: Android `refreshAfterUnlock`.
    func refreshAfterUnlock() { if !offline { recoveryVersion += 1 } }

    /// Entering offline is immediate — one stalled vaulted read or one captured write is enough.
    /// Only LEAVING is damped (``markReachable()``).
    func markOffline(_ syncedAtEpochMs: Int64?) {
        if let at = syncedAtEpochMs, at > 0 { snapshotAt = at }
        if !offline {
            // The dwell is stamped on ENTRY only. Every vault-served read re-marks offline, so a
            // stamp refreshed here would push the exit back for as long as reads kept coming.
            let entered = now()
            // `0 ..<`: a wall clock stepped backwards must not make the last exit look recent.
            if let exit = lastExitAt, (0 ..< Self.flapWindow).contains(entered.timeIntervalSince(exit)) {
                dwell = min(dwell * 2, Self.maxDwell)
            } else {
                dwell = Self.minDwell
            }
            offlineSince = entered
        }
        offline = true
        // Answered, by a failure: the short-circuit goes back on so the next read is served from
        // the vault immediately instead of paying a socket timeout to learn the same thing.
        retryArmedAt = nil
    }

    /// AUTHORITATIVE return online: a sign-in or unlock that just loaded the session, a sign-out
    /// that wiped the vault — and every test that resets this singleton. Clears at once and
    /// forgets the flap history, because what follows is a fresh start rather than the next lap
    /// of the same link.
    ///
    /// Automatic evidence — a background read or the recovery loop answering — goes through
    /// ``markReachable()`` instead, which may not end a young episode.
    func markOnline() {
        goOnline()
        lastExitAt = nil
        dwell = Self.minDwell
    }

    /// AUTOMATIC evidence that DossierMD answered: ends the offline episode only once it has
    /// lasted the current dwell, or at once when the answer is to a ``retry()`` the user asked
    /// for. Returns whether the app is online afterwards.
    ///
    /// This is the hysteresis the flag lacked. On a slow link one heavy read ran out its vault
    /// attempt and flipped the app offline; recovery's small reads answered a second later; the
    /// flag cleared, ``recoveryVersion`` re-ran every mounted read, the heavy one stalled again —
    /// a ~12 s cycle, indefinitely. Entering stays immediate; leaving waits out the dwell, and a
    /// quick re-entry doubles it up to ``maxDwell``.
    ///
    /// A refusal changes nothing, so the caller that needs the exit must ask again later — the
    /// recovery loop waits out ``dwellRemaining()`` and re-reads. Discardable because a background
    /// read only reports its answer and has nothing to do on a refusal.
    @discardableResult func markReachable() -> Bool {
        if offline, !retryArmed, dwellRemaining() > 0 { return false }
        let wasOffline = offline
        goOnline()
        if wasOffline { lastExitAt = now() }
        return true
    }

    /// How long before ``markReachable()`` may end this episode: 0 when online, when the user's
    /// ``retry()`` is armed, or once the dwell has passed.
    ///
    /// ``now`` is a wall clock, which NTP, the carrier or the user can step. A clock stepped
    /// BACKWARDS reads as the dwell having passed. Clamping the answer to the dwell is not enough:
    /// the recovery loop would wait out the clamped 2 s, ask again, get 2 s again, and hold the app
    /// offline for as long as the step. Leaving early is the safe error — the next failure
    /// re-enters offline at once. A clock stepped forwards also only ends the dwell early.
    func dwellRemaining() -> TimeInterval {
        guard offline, !retryArmed else { return 0 }
        let elapsed = now().timeIntervalSince(offlineSince)
        return elapsed < 0 ? 0 : max(dwell - elapsed, 0)
    }

    /// The one offline→online transition: ``recoveryVersion`` bumps exactly once per episode.
    private func goOnline() {
        retryArmedAt = nil
        if offline {
            PrivateOmitted.shared.backOnline()
            offline = false
            snapshotAt = nil
            recoveryVersion += 1
        }
    }

    /// The user asked again: lift the dwell and suspend the short-circuit (``shortCircuit``) so the
    /// reissued calls are attempted.
    ///
    /// Deliberately does NOT clear ``offline`` — that would claim something the app has not
    /// learned yet: the next genuine answer would then bump nothing (every other mounted read
    /// would miss the recovery sweep), and the recovery loop, which stops once the app is online,
    /// would stop before anything had answered.
    ///
    /// A no-op when already online — an ordinary retry on a healthy network changes no global
    /// state.
    func retry() {
        if offline { retryArmedAt = now() }
    }
}

/// A screen's "Try again" after a failed read: arm ``OfflineState/retry()`` first, then re-read.
/// Bumping the screen's refresh counter alone left the re-read short-circuited while the app was
/// known-offline, answered exactly as it was a moment earlier. Twin of Android's read-error
/// retries (ListReadStates.kt:132/:169), which arm the retry token.
@MainActor func retryRead(_ reread: () -> Void) {
    OfflineState.shared.retry()
    reread()
}

// TWIN: Android queuedWrites. Local clock/age parks are not server refusals.
struct QueuedWrites {
    var waiting = 0
    var needsReview = 0
    var locallyParked = 0
}
func queuedWrites(_ entries: [OfflineQueue.PendingWrite]) -> QueuedWrites {
    QueuedWrites(waiting: entries.filter { $0.willReplay }.count,
        needsReview: entries.filter { $0.confirmedId == nil && $0.retryBlockedReason == nil && $0.failureStatus != nil }.count,
        locallyParked: entries.filter { $0.confirmedId == nil && $0.retryBlockedReason != nil }.count)
}

/// Twins: Android `OfflineState.CANNOT_REACH_SERVER`, web `CANNOT_REACH_SERVER` (components/OfflineBanner.tsx).
let CANNOT_REACH_SERVER = "Can't reach your DossierMD server"

/// The banner's sentence. Say what it means, not just that it happened: this is a medical record, and
/// "some of this may be out of date" is the part that changes what a user does with what's on screen.
func offlineBannerText(hasInternet: Bool, savedAt: String?) -> String {
    (hasInternet ? CANNOT_REACH_SERVER : "Not connected") + (savedAt
        .map { " — showing saved data from \($0)" }
        ?? " — showing saved data, which may not be the latest")
}

/// Slim banner while reads are served from the vault (shell-owned, at the top of MainShell —
/// the Android under-the-top-app-bar placement).
struct OfflineBanner: View {
    @ObservedObject private var state = OfflineState.shared
    var onRetry: (() -> Void)? = nil
    var writes: QueuedWrites = QueuedWrites()

    var body: some View {
        if state.offline {
            HStack(spacing: 8) {
                Image(systemName: "icloud.slash")
                    .font(.system(size: 13))
                    .accessibilityHidden(true)
                Text(offlineBannerText(hasInternet: state.hasInternet, savedAt: state.snapshotAt.map { fmtInstant($0) }))
                    .font(.caption.weight(.medium))
                if writes.waiting > 0 { Text("\(writes.waiting) waiting to sync").font(.caption) }
                if writes.needsReview > 0 { Text("\(writes.needsReview) need review").font(.caption) }
                if writes.locallyParked > 0 { Text("\(writes.locallyParked) awaiting history review").font(.caption) }
                // Arms the retry before `onRetry`, so no call site can forget it: without it the
                // tap only woke the recovery loop, which then sat out the exit dwell
                // (`markReachable`). Twin: Android OfflineBanner.
                if let onRetry { Button("Retry") { state.retry(); onRetry() } }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16)
            .padding(.vertical, 6)
            .foregroundStyle(Color.brandMutedFg)
            .background(Color.brandMuted)
        }
    }
}
