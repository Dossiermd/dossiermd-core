import XCTest
@testable import DossierMD

/// iOS half: the reads that bypass `loadTask` — global search,
/// the DICOM/CDA viewers, the DICOM series viewer and member avatars (`UI/ReadOutcome.swift`).
///
/// Each screen used to turn every way a read can end into the same thing: a failure, a
/// cancellation and a stall all read as "No matches.", as "can't be previewed — downloaded", or
/// as a photo asked for again on every appearance. These pin the decisions the screens now make.
///
/// Twins: Android `SearchReadDeadlineTest.kt`, `DocumentSliceDeadlineTest.kt`,
/// `AvatarRedesignTest.kt` (the avatar negative cache).
final class ReadOutcomeTests: XCTestCase {

    func testAProjectionCannotAdoptAnotherOwnersLoadedReadOrError() {
        let loaded: LoadState<[Int]> = .loaded([71])
        XCTAssertNil(scopedRead(loaded, readScope: "person-A", owner: "person-B").value)
        XCTAssertTrue(scopedRead(loaded, readScope: nil, owner: "person-B").isLoading)
        XCTAssertEqual(scopedRead(loaded, readScope: "person-A", owner: "person-A").value, [71])
        let failed: LoadState<[Int]> = .failed("Could not read")
        XCTAssertTrue(scopedRead(failed, readScope: "person-A", owner: "person-B").isLoading)
        XCTAssertEqual(scopedRead(failed, readScope: "person-A", owner: "person-A").error, "Could not read")
        let empty: LoadState<[Int]> = .loaded([])
        XCTAssertEqual(scopedRead(empty, readScope: "person-B", owner: "person-B").value, [])
    }

    // --- helpers ---

    /// Waits `seconds` and IGNORES cancellation: what a body read the caller cannot interrupt
    /// looks like to it (a link trickling bytes keeps URLSession's inactivity timer from firing).
    private static func hang(_ seconds: TimeInterval) async {
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { done.resume() }
        }
    }

    /// What URLSession does when the task running it is cancelled: throw `URLError(.cancelled)`,
    /// an error rather than a `CancellationError`.
    private static func cancelledLikeURLSession() async throws {
        do {
            try await Task.sleep(nanoseconds: 5_000_000_000)
        } catch {
            throw URLError(.cancelled)
        }
    }

    private final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var count = 0
        var value: Int {
            lock.lock()
            defer { lock.unlock() }
            return count
        }
        func bump() {
            lock.lock()
            count += 1
            lock.unlock()
        }
    }

    private func hit(_ title: String) -> SearchHit {
        SearchHit(kind: "record", id: title, title: title, subtitle: nil, member_id: nil)
    }

    // --- boundedRead ---

    func testAStalledReadFailsAtTheDeadlineAsATransportFailure() async {
        let started = Date()
        let outcome = await boundedRead(0.2) { () async throws -> Int in
            await Self.hang(30)
            return 1
        }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "the deadline must end the read, not wait for it")
        guard case .failed(let error) = outcome else { return XCTFail("expected a failure, got \(outcome)") }
        XCTAssertTrue(
            OfflinePolicy.isTransportFailure(error),
            "a read the client gave up on reads as 'couldn't reach DossierMD', got \(error)"
        )
    }

    func testAnAnsweredErrorIsAFailureNotACancellation() async {
        let outcome = await boundedRead { () async throws -> Int in
            throw ApiError.http(status: 404, body: #"{"detail":"Not found"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        guard case .failed(let error) = outcome else { return XCTFail("expected a failure, got \(outcome)") }
        XCTAssertEqual((error as? ApiError)?.status, 404)
    }

    func testALeftReadIsCancelledNotFailedEvenWhenURLSessionReportsAnError() async {
        let read = Task {
            await boundedRead { () async throws -> Int in
                try await Self.cancelledLikeURLSession()
                return 1
            }
        }
        try? await Task.sleep(nanoseconds: 50_000_000)
        read.cancel()
        let outcome = await read.value
        guard case .cancelled = outcome else { return XCTFail("a read the caller left must not report, got \(outcome)") }
    }

    // --- 14a: global search ---

    func testClearingSearchRetiresThePreviousTruncationWarning() {
        var search = SearchRead()
        search.settle(.loaded(SearchResults(hits: [], truncated: true)))
        XCTAssertEqual(search.phase, .noMatches)
        XCTAssertTrue(search.truncated)
        search.clear()
        XCTAssertFalse(search.truncated)
        XCTAssertTrue(search.hits.isEmpty)
    }

    func testAFailedSearchIsNotNoMatches() async {
        var search = SearchRead()
        search.begin()
        let outcome = await boundedRead { () async throws -> SearchResults in
            throw URLError(.notConnectedToInternet)
        }
        search.settle(outcome)
        XCTAssertEqual(search.phase, .failed, "a search that never reached DossierMD is not 'No matches.'")
        XCTAssertFalse(search.loading)
        XCTAssertTrue(search.hits.isEmpty)
    }

    func testAStalledSearchGivesUpAtTheReadDeadlineAndOffersRetry() async {
        var search = SearchRead()
        search.begin()
        let late = SearchResults(hits: [hit("late")], truncated: false)
        let outcome = await boundedRead(0.2) { () async throws -> SearchResults in
            await Self.hang(30)
            return late
        }
        search.settle(outcome)
        XCTAssertEqual(search.phase, .failed)
        // Retry starts the next search from a clean slate.
        search.begin()
        XCTAssertEqual(search.phase, .loading)
        XCTAssertFalse(search.failed)
    }

    func testACancelledSearchChangesNothing() async {
        var search = SearchRead()
        search.begin()
        search.settle(.loaded(SearchResults(hits: [hit("Asthma")], truncated: true)))
        // The next keystroke's search is on its way; the previous one is cancelled under it.
        search.begin()
        let before = search
        let superseded = Task {
            await boundedRead { () async throws -> SearchResults in
                try await Self.cancelledLikeURLSession()
                return SearchResults()
            }
        }
        try? await Task.sleep(nanoseconds: 50_000_000)
        superseded.cancel()
        search.settle(await superseded.value)
        XCTAssertEqual(search, before, "a superseded search must not write under the one that replaced it")
        XCTAssertEqual(search.phase, .loading, "no 'No matches.' flash while the next search runs")
    }

    func testACompletedEmptySearchIsNoMatches() {
        var search = SearchRead()
        search.begin()
        search.settle(.loaded(SearchResults(hits: [], truncated: false)))
        XCTAssertEqual(search.phase, .noMatches)
        search.begin()
        search.settle(.loaded(SearchResults(hits: [hit("Asthma")], truncated: true)))
        XCTAssertEqual(search.phase, .results)
        XCTAssertTrue(search.truncated)
    }

    // --- 14b: document viewers ---

    func testAFetchFailureIsNotUnsupported() async {
        let decodes = Counter()
        let offline = await loadDocumentPreview(
            read: { throw URLError(.notConnectedToInternet) },
            decode: { _ -> String? in decodes.bump(); return "image" }
        )
        guard case .fetchFailed? = offline else {
            return XCTFail("no bytes is not an unsupported format, got \(String(describing: offline))")
        }
        let proxy = await loadDocumentPreview(
            read: { throw ApiError.http(status: 503, body: "<html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil) },
            decode: { _ -> String? in decodes.bump(); return "image" }
        )
        guard case .fetchFailed? = proxy else {
            return XCTFail("a proxy 503 is not an unsupported format, got \(String(describing: proxy))")
        }
        XCTAssertEqual(decodes.value, 0, "nothing arrived, so nothing may be decoded")
    }

    func testUndecodableBytesAreUnsupported() async {
        let step = await loadDocumentPreview(read: { Data([0x00, 0x01]) }, decode: { _ -> String? in nil })
        guard case .unsupported? = step else { return XCTFail("expected unsupported, got \(String(describing: step))") }
        let ready = await loadDocumentPreview(read: { Data([0x00]) }, decode: { _ -> String? in "narrative" })
        guard case .ready("narrative")? = ready else { return XCTFail("expected ready, got \(String(describing: ready))") }
    }

    func testACancelledFetchDoesNothing() async {
        let decodes = Counter()
        let viewer = Task {
            await loadDocumentPreview(
                read: {
                    try await Self.cancelledLikeURLSession()
                    return Data()
                },
                decode: { _ -> String? in decodes.bump(); return nil }
            )
        }
        try? await Task.sleep(nanoseconds: 50_000_000)
        viewer.cancel()
        let step = await viewer.value
        XCTAssertNil(step, "a closed viewer must neither show a failure nor call its download fallback")
        XCTAssertEqual(decodes.value, 0)
    }

    func testAStalledDocumentFailsAtItsDeadlineAndOffersRetry() async {
        let started = Date()
        let step = await loadDocumentPreview(
            deadline: 0.2,
            read: {
                await Self.hang(30)
                return Data([0x00])
            },
            decode: { _ -> String? in "image" }
        )
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
        guard case .fetchFailed? = step else { return XCTFail("expected fetchFailed, got \(String(describing: step))") }
    }

    func testTheDocumentDeadlineIsLongerThanTheScreenReadDeadline() {
        // A whole document (a CR/DX slice is a whole radiograph) needs the transfer budget; the
        // 20 s screen cap made exactly the big scans unviewable on a slow link.
        XCTAssertGreaterThan(OfflinePolicy.longRequestDeadline, OfflinePolicy.readDeadline)
    }

    func testADocumentPreviewWaitsTheLongRequestBudgetLikeAndroid() {
        // loadDocumentPreview's default: dropping it to the screen-read bound is the regression
        // Android's boundedDocumentRead warns about (ui/Documents.kt), and no other test notices.
        XCTAssertEqual(DOCUMENT_PREVIEW_DEADLINE, OfflinePolicy.longRequestDeadline)
        XCTAssertEqual(DOCUMENT_PREVIEW_DEADLINE, 300)
    }

    func testASeriesFetchFailureIsNotCached() async {
        var cache: [String: String?] = [:]
        let failed = await loadDocumentPreview(read: { throw URLError(.timedOut) }, decode: { _ -> String? in "slice" })
        failed?.remember(in: &cache, as: "slice-1")
        XCTAssertNil(cache.index(forKey: "slice-1"), "a failed fetch must be read again, not remembered as unsupported")

        let undecodable = await loadDocumentPreview(read: { Data([0x00]) }, decode: { _ -> String? in nil })
        undecodable?.remember(in: &cache, as: "slice-2")
        XCTAssertNotNil(cache.index(forKey: "slice-2"), "a decoded-but-unsupported slice is remembered")
        XCTAssertEqual(cache["slice-2"], .some(.none))

        let ready = await loadDocumentPreview(read: { Data([0x00]) }, decode: { _ -> String? in "pixels" })
        ready?.remember(in: &cache, as: "slice-3")
        XCTAssertEqual(cache["slice-3"], .some("pixels"))
    }

    // --- 15: member avatars ---

    private let t0 = Date(timeIntervalSince1970: 1_000_000)
    private let proxy503: ReadOutcome<Data> = .failed(ApiError.http(status: 503, body: "", contentType: "text/html", requestId: nil, retryAfterSeconds: nil))

    func testAFailedAvatarIsNotRefetchedUntilTheNextRecovery() {
        let failures = AvatarFailures()
        failures.note(proxy503, for: "m1", recoveryVersion: 3, at: t0)
        // However often the row re-enters the screen inside the window, under the same sweep.
        XCTAssertTrue(failures.failedRecently("m1", recoveryVersion: 3, now: t0))
        XCTAssertTrue(failures.failedRecently("m1", recoveryVersion: 3, now: t0 + (OfflinePolicy.recoveryRetryMax - 1)))
        XCTAssertFalse(failures.failedRecently("m2", recoveryVersion: 3, now: t0), "one member's failure is not another's")
    }

    func testARecoveryBumpRetriesAFailedAvatar() {
        let failures = AvatarFailures()
        failures.note(proxy503, for: "m1", recoveryVersion: 3, at: t0)
        XCTAssertFalse(
            failures.failedRecently("m1", recoveryVersion: 4, now: t0 + 1),
            "the recovery sweep must re-read a failed avatar like every other mounted read"
        )
    }

    func testAnAvatarThatFailedWhileTheAppStayedOnlineIsAskedAgainOnceTheRetryWindowPasses() {
        let failures = AvatarFailures()
        failures.note(proxy503, for: "m1", recoveryVersion: 3, at: t0)
        XCTAssertFalse(
            failures.failedRecently("m1", recoveryVersion: 3, now: t0 + OfflinePolicy.recoveryRetryMax),
            "a failure the app never went offline over is followed by no sweep, so it must lapse"
        )
    }

    func testACancelledAvatarReadIsNeverRemembered() async {
        let failures = AvatarFailures()
        failures.note(ReadOutcome<Data>.cancelled, for: "m1", recoveryVersion: 3, at: t0)
        failures.note(ReadOutcome<Data>.failed(URLError(.cancelled)), for: "m2", recoveryVersion: 3, at: t0)
        let left = Task {
            await boundedRead { () async throws -> Data in
                try await Self.cancelledLikeURLSession()
                return Data()
            }
        }
        try? await Task.sleep(nanoseconds: 50_000_000)
        left.cancel()
        failures.note(await left.value, for: "m3", recoveryVersion: 3, at: t0)
        XCTAssertFalse(failures.failedRecently("m1", recoveryVersion: 3, now: t0))
        XCTAssertFalse(failures.failedRecently("m2", recoveryVersion: 3, now: t0))
        XCTAssertFalse(
            failures.failedRecently("m3", recoveryVersion: 3, now: t0),
            "a row scrolled away says nothing about the photo"
        )
    }

    func testAStalledAvatarReadIsRemembered() async {
        let failures = AvatarFailures()
        let outcome = await boundedRead(0.2) { () async throws -> Data in
            await Self.hang(30)
            return Data()
        }
        failures.note(outcome, for: "m1", recoveryVersion: 3, at: t0)
        XCTAssertTrue(failures.failedRecently("m1", recoveryVersion: 3, now: t0 + 1))
    }

    func testAnAnsweredAvatarErrorIsNotRememberedAsUnreachable() {
        let failures = AvatarFailures()
        let rejected: ReadOutcome<Data> = .failed(ApiError.http(status: 401, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        let missing: ReadOutcome<Data> = .failed(ApiError.http(status: 404, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        failures.note(rejected, for: "m1", recoveryVersion: 3, at: t0)
        failures.note(missing, for: "m2", recoveryVersion: 3, at: t0)
        XCTAssertFalse(
            failures.failedRecently("m1", recoveryVersion: 3, now: t0),
            "DossierMD answered; the next appearance may ask again"
        )
        XCTAssertFalse(failures.failedRecently("m2", recoveryVersion: 3, now: t0))
    }

    func testInvalidatingAFailedAvatarAsksForTheNewPhotoAtOnce() {
        let failures = AvatarFailures()
        failures.note(proxy503, for: "m1", recoveryVersion: 3, at: t0)
        failures.remove("m1")
        XCTAssertFalse(failures.failedRecently("m1", recoveryVersion: 3, now: t0 + 1))
    }

    func testAClockSteppedBackwardsAsksAgainRatherThanSuppressing() {
        let failures = AvatarFailures()
        failures.note(proxy503, for: "m1", recoveryVersion: 3, at: t0)
        XCTAssertFalse(failures.failedRecently("m1", recoveryVersion: 3, now: t0 - 3600))
    }
}
