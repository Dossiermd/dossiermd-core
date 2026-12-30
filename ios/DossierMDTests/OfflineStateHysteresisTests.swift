import XCTest
@testable import DossierMD

/// Hysteresis on the global offline flag.
///
/// On a slow link one heavy read ran out its vault attempt and flipped the whole app offline;
/// recovery's small reads answered a second later and flipped it back; `recoveryVersion` re-ran
/// every mounted read, the heavy one stalled again: a ~12 s cycle, indefinitely.
///
/// The rule pinned here: ENTERING offline stays immediate, automatic evidence may only LEAVE after
/// a dwell that doubles on a flap, and a retry the user asked for that is answered leaves at once.
/// Pure: ``OfflineState/now`` is the clock.
///
/// Twin of `android/app/src/test/java/com/dossiermd/OfflineStateHysteresisTest.kt`, name for name;
/// the three constants and the rule must match.
final class OfflineStateHysteresisTests: XCTestCase {
    private var clock = Date(timeIntervalSince1970: 1_000_000)
    /// About a millisecond (Android steps 1 ms), but exact in binary floating point, so stepping
    /// the clock to one tick short of a boundary and then onto it lands exactly on it.
    private let tick: TimeInterval = 1.0 / 1024

    @MainActor private var state: OfflineState { OfflineState.shared }

    // Nonisolated overrides that hop to the main actor, and `async` tests: a `@MainActor`
    // override of XCTest's nonisolated `setUp()` is rejected ("different actor isolation from
    // nonisolated overridden declaration"), and swift-corelibs-xctest's test discovery cannot
    // call a synchronous `@MainActor` test. Both shapes are also valid on Darwin XCTest.
    override func setUp() async throws {
        try await super.setUp()
        await MainActor.run {
            OfflineState.shared.now = { [unowned self] in self.clock }
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            OfflineState.shared.markOnline()
            OfflineState.shared.now = { Date() }
        }
        try await super.tearDown()
    }

    /// One offline episode that is left the moment the current dwell allows; returns its dwell.
    @MainActor private func flap(gapBefore: TimeInterval) -> TimeInterval {
        clock += gapBefore
        state.markOffline(nil)
        let dwell = state.dwellRemaining()
        clock += dwell
        XCTAssertTrue(state.markReachable())
        return dwell
    }

    @MainActor func testTheDwellConstantsMatchTheAndroidTwin() async {
        XCTAssertEqual(2, OfflineState.minDwell)
        XCTAssertEqual(30, OfflineState.maxDwell)
        XCTAssertEqual(60, OfflineState.flapWindow)
        // The dwell ladder IS the recovery loop's backoff ladder.
        XCTAssertEqual(OfflinePolicy.recoveryRetryInitial, OfflineState.minDwell)
        XCTAssertEqual(OfflinePolicy.recoveryRetryMax, OfflineState.maxDwell)
    }

    @MainActor func testOneStalledReadStillFlipsTheAppAtOnce() async {
        state.markOffline(1_234)
        XCTAssertTrue(state.offline, "entering offline is never damped")
        XCTAssertTrue(state.shortCircuit)
    }

    @MainActor func testAnAutomaticAnswerCannotEndOfflineBeforeTheMinimumDwell() async {
        state.markOffline(1_234)
        let version = state.recoveryVersion

        clock += OfflineState.minDwell - tick
        XCTAssertFalse(state.markReachable(), "inside the dwell")
        XCTAssertTrue(state.offline)
        XCTAssertEqual(version, state.recoveryVersion, "a refused exit sweeps nothing")
        XCTAssertEqual(1_234, state.snapshotAt, "and keeps the dated snapshot")

        clock += tick
        XCTAssertTrue(state.markReachable())
        XCTAssertFalse(state.offline)
        XCTAssertEqual(version + 1, state.recoveryVersion, "exactly one sweep for the episode")
    }

    @MainActor func testAFlipCannotRepeatFasterThanTheMinimumDwell() async {
        XCTAssertEqual(OfflineState.minDwell, flap(gapBefore: 0))
        // Back offline 12 s later: the heavy read stalling again once the sweep re-ran it.
        clock += OfflinePolicy.vaultAttemptDeadline
        state.markOffline(nil)
        clock += OfflineState.minDwell
        XCTAssertFalse(state.markReachable(), "a flap doubles the dwell")
        clock += OfflineState.minDwell
        XCTAssertTrue(state.markReachable())
    }

    @MainActor func testAFlappingLinkDoublesTheDwellUpToTheCap() async {
        let gap = OfflinePolicy.vaultAttemptDeadline
        let dwells = [flap(gapBefore: 0)] + (0 ..< 6).map { _ in flap(gapBefore: gap) }
        XCTAssertEqual([2, 4, 8, 16, 30, 30, 30], dwells)
        XCTAssertEqual(OfflinePolicy.recoveryRetryMax, OfflineState.maxDwell)
    }

    @MainActor func testAQuietSpellStartsTheNextEpisodeFromTheMinimum() async {
        _ = flap(gapBefore: 0)
        _ = flap(gapBefore: OfflinePolicy.vaultAttemptDeadline)
        XCTAssertEqual(OfflineState.minDwell, flap(gapBefore: OfflineState.flapWindow))
    }

    @MainActor func testReMarkingOfflineWhileOfflineDoesNotPushTheExitBack() async {
        // Every vault-served read re-marks offline; if that restarted the dwell, a screen that
        // kept reading from the snapshot could hold the app offline for ever.
        state.markOffline(1_234)
        clock += OfflineState.minDwell - tick
        state.markOffline(1_234)
        clock += tick
        XCTAssertTrue(state.markReachable())
    }

    @MainActor func testAnAnsweredUserRetryEndsOfflineAtOnce() async {
        state.markOffline(1_234)
        let version = state.recoveryVersion
        state.retry()
        XCTAssertEqual(0, state.dwellRemaining(), "the user's retry lifts the dwell")
        XCTAssertTrue(state.markReachable())
        XCTAssertFalse(state.offline)
        XCTAssertFalse(state.retryArmed)
        XCTAssertEqual(version + 1, state.recoveryVersion)
    }

    @MainActor func testAnAnswerWhileOnlineChangesNothing() async {
        let version = state.recoveryVersion
        XCTAssertTrue(state.markReachable())
        XCTAssertEqual(0, state.dwellRemaining())
        XCTAssertEqual(version, state.recoveryVersion)
    }

    @MainActor func testAnAuthoritativeReturnOnlineForgetsTheFlapHistory() async {
        _ = flap(gapBefore: 0)
        _ = flap(gapBefore: OfflinePolicy.vaultAttemptDeadline)
        // A sign-in, an unlock or a sign-out is a fresh start, not the next lap of the same link.
        state.markOnline()
        XCTAssertEqual(OfflineState.minDwell, flap(gapBefore: OfflinePolicy.vaultAttemptDeadline))
    }

    /// The dwell is measured on the wall clock, which NTP, the carrier or the user can step. A
    /// clamp on the value reported at any one moment is not enough: the recovery loop would wait
    /// 2 s, see 2 s again, and repeat until the wall clock caught up — an hour, for an hour's step.
    @MainActor func testAClockSteppedBackwardsCannotHoldOfflineLongerThanTheDwell() async {
        state.markOffline(nil)
        clock -= 3_600
        XCTAssertLessThanOrEqual(state.dwellRemaining(), OfflineState.minDwell)
        clock += OfflineState.minDwell
        XCTAssertEqual(0, state.dwellRemaining())
        XCTAssertTrue(state.markReachable(), "an hour of clock skew held the app offline")
    }

    /// A clock stepped back must not double the next dwell by making the last exit look recent.
    @MainActor func testAClockSteppedBackwardsIsNotAFlap() async {
        _ = flap(gapBefore: 0)
        clock -= 3_600
        state.markOffline(nil)
        XCTAssertEqual(OfflineState.minDwell, state.dwellRemaining())
    }

    /// The same step must not leave a user's retry armed for the hour either: an armed retry lifts
    /// the known-offline short-circuit, so every read would pay a network attempt again.
    @MainActor func testAClockSteppedBackwardsExpiresAnArmedRetry() async {
        state.markOffline(nil)
        state.retry()
        clock -= 3_600
        XCTAssertFalse(state.retryArmed, "a retry cannot outlive its own deadline because the clock moved")
        XCTAssertTrue(state.shortCircuit)
    }

    // --- The retry token the dwell exemption rides on (new on iOS; twin of Android `retryArmed`) ---

    @MainActor func testARetryDoesNotClaimTheAppIsOnline() async {
        state.markOffline(1_234)
        let version = state.recoveryVersion
        state.retry()
        XCTAssertTrue(state.offline, "the banner and the recovery loop must carry on")
        XCTAssertTrue(state.retryArmed)
        XCTAssertFalse(state.shortCircuit, "the retried call must be attempted, not served locally")
        XCTAssertEqual(version, state.recoveryVersion)
    }

    @MainActor func testAFailedRetryPutsTheShortCircuitAndTheDwellBack() async {
        state.markOffline(1_234)
        state.retry()
        // Answered, by a failure.
        state.markOffline(1_234)
        XCTAssertFalse(state.retryArmed)
        XCTAssertTrue(state.shortCircuit)
        XCTAssertFalse(state.markReachable(), "the dwell is back in force")
    }

    @MainActor func testAnUnansweredRetryExpiresAfterTheReadDeadline() async {
        state.markOffline(1_234)
        state.retry()
        clock += OfflinePolicy.readDeadline - tick
        XCTAssertTrue(state.retryArmed)
        clock += tick
        XCTAssertFalse(state.retryArmed, "a token nobody answered must not suspend the short-circuit for ever")
        XCTAssertTrue(state.shortCircuit)
    }

    @MainActor func testARetryWhileOnlineIsANoOp() async {
        state.retry()
        XCTAssertFalse(state.retryArmed)
        state.markOffline(nil)
        XCTAssertTrue(state.shortCircuit, "an earlier healthy-network retry must not leak into the next episode")
    }

    // --- A screen's "Try again" (`retryRead`; twin of Android's read-error retries) ---

    @MainActor func testARetryReadArmsTheShortCircuitWhileOffline() async {
        state.markOffline(1_234)
        var reread = false
        retryRead { reread = true }
        XCTAssertTrue(state.retryArmed, "a screen's Try again stayed short-circuited while known-offline")
        XCTAssertFalse(state.shortCircuit)
        XCTAssertTrue(reread)
    }

    @MainActor func testARetryReadWhileOnlineOnlyRereads() async {
        var reread = false
        retryRead { reread = true }
        XCTAssertTrue(reread)
        XCTAssertFalse(state.retryArmed)
        XCTAssertFalse(state.offline)
    }

    /// Twin: Android OfflineBannerTest `aPhoneWithInternetIsToldThatTheServerDoesNotAnswer`.
    func testTheBannerBlamesTheServerOnlyWhileThePhoneIsOnANetwork() {
        XCTAssertEqual(offlineBannerText(hasInternet: true, savedAt: "09:41"),
                       "Can't reach your DossierMD server — showing saved data from 09:41")
        XCTAssertEqual(offlineBannerText(hasInternet: false, savedAt: nil),
                       "Not connected — showing saved data, which may not be the latest")
    }
}
