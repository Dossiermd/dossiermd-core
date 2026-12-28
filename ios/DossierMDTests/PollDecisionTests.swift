import XCTest
@testable import DossierMD

/// Background exports and break-glass settled polls.
/// Android twin: the `SettledPoll` screens.
///
/// What these pin: a poll is armed only after its read SETTLES and never cancels that read; a
/// failed read keeps the rows it had, SAYS it failed, and does not switch the poll off; only a
/// successful empty read hides a section; and a Decline that did not land is reported, never
/// swallowed.
///
/// Runs under Xcode as a whole.
/// Everything above the "Darwin-only" mark also runs under a Linux SwiftPM harness against the real
/// helper source.
final class PollDecisionTests: XCTestCase {
    private func job(_ status: String) -> ExportJobOut {
        ExportJobOut(id: "job-\(status)", kind: "archive", status: status, created_at: "2026-09-24T08:00:00Z")
    }

    private func breakGlassRequest(_ status: String) -> BreakGlassRequestOut {
        BreakGlassRequestOut(
            id: "request-\(status)", grant_id: "grant-1", member_id: "member-1", status: status,
            veto_deadline: "2026-09-25T08:00:00Z", created_at: "2026-09-24T08:00:00Z"
        )
    }

    // MARK: - The poll latch

    /// The rows last LOADED still say work is in flight and the read after them failed: the poll
    /// must keep going. Each of these was keyed on a list rebuilt from `value ?? []`, so one failed
    /// read emptied it and the poll stopped for good.
    func testAFailedPollDoesNotLatchThePollOff() {
        let exports = PolledRead(value: [job("running")], failure: "The request timed out.", loading: false)
        XCTAssertEqual(POLL_FAILURE_BACKOFF, exportPollNext(exports))

        let pendingRequest = PolledRead(value: [breakGlassRequest("pending")], failure: "offline", loading: false)
        XCTAssertEqual(BREAK_GLASS_POLL_INTERVAL, breakGlassOutgoingPollNext(pendingRequest))

        // The owner's veto card keeps checking even when it never loaded anything: a request may be
        // open, and doing nothing releases it.
        let neverLoaded = PolledRead<[BreakGlassRequestOut]>(value: nil, failure: "offline", loading: false)
        XCTAssertEqual(BREAK_GLASS_POLL_INTERVAL, incomingBreakGlassPollNext(neverLoaded))
    }

    func testASuccessfulPollWaitsItsIntervalAndStopsWhenNothingIsInFlight() {
        XCTAssertEqual(
            EXPORTS_POLL_INTERVAL,
            exportPollNext(PolledRead(value: [job("pending"), job("ready")], failure: nil, loading: false))
        )
        XCTAssertNil(exportPollNext(PolledRead(value: [job("ready"), job("failed")], failure: nil, loading: false)))

        XCTAssertNil(breakGlassOutgoingPollNext(PolledRead(value: [breakGlassRequest("released")], failure: nil, loading: false)))
        // A request can ARRIVE while the owner is on the screen: the card always re-checks.
        XCTAssertEqual(
            BREAK_GLASS_POLL_INTERVAL,
            incomingBreakGlassPollNext(PolledRead(value: [], failure: nil, loading: false))
        )
    }

    /// A network that just failed is not asked again every 2 s; a first read that failed with
    /// nothing known in flight is not polled at all — its Retry is the way back.
    func testAFailedPollBacksOffAndAnUnknownListIsNotPolled() {
        XCTAssertGreaterThan(POLL_FAILURE_BACKOFF, EXPORTS_POLL_INTERVAL)
        XCTAssertNil(exportPollNext(PolledRead<[ExportJobOut]>(value: nil, failure: "offline", loading: false)))
    }

    // MARK: - A failed read is not "none"

    func testAFailedReadIsNotRenderedAsNoJobs() {
        let failedFirstRead = PolledRead<[ExportJobOut]>(
            value: nil, failure: "The Internet connection appears to be offline.", loading: false
        )
        XCTAssertEqual(
            "Couldn't check your background exports. Anything already being prepared carries on — " +
                "check again before starting another.",
            exportsReadError(failedFirstRead)
        )
        // Nothing invites a second Prepare over a list nobody could read: the server does not dedupe
        // a pending export.
        XCTAssertFalse(canPrepareExport(failedFirstRead, preparing: false))

        // A failed POLL keeps its rows and still says that it failed.
        let failedPoll = PolledRead(value: [job("running")], failure: "The request timed out.", loading: false)
        XCTAssertNotNil(exportsReadError(failedPoll))
        XCTAssertFalse(canPrepareExport(failedPoll, preparing: false))

        // Only a read that SUCCEEDED — even an empty one — is "no jobs".
        XCTAssertNil(exportsReadError(PolledRead(value: [], failure: nil, loading: false)))
    }

    func testPrepareIsOfferedOnlyOverAListThatIsKnown() {
        XCTAssertFalse(canPrepareExport(PolledRead<[ExportJobOut]>(), preparing: false), "first read in flight")
        XCTAssertFalse(canPrepareExport(PolledRead(value: [job("ready")], failure: nil, loading: true), preparing: false))
        XCTAssertFalse(canPrepareExport(PolledRead(value: [job("ready")], failure: nil, loading: false), preparing: true))
        XCTAssertTrue(canPrepareExport(PolledRead(value: [job("ready")], failure: nil, loading: false), preparing: false))
    }

    // MARK: - Break-glass sections

    func testAFailedPollKeepsTheVetoCardAndShowsAnError() {
        // Rows kept from the last read, with their Decline, under the error.
        XCTAssertEqual(BreakGlassSection.rows(readError: true), breakGlassSection(hasRows: true, failed: true))
        // Nothing kept: the error IS the card — it used to be EmptyView.
        XCTAssertEqual(BreakGlassSection.readError, breakGlassSection(hasRows: false, failed: true))
    }

    func testOnlyASuccessfulEmptyReadHidesTheSection() {
        XCTAssertEqual(BreakGlassSection.hidden, breakGlassSection(hasRows: false, failed: false))
        XCTAssertNotEqual(BreakGlassSection.hidden, breakGlassSection(hasRows: false, failed: true))
        XCTAssertNotEqual(BreakGlassSection.hidden, breakGlassSection(hasRows: true, failed: true))
        XCTAssertEqual(BreakGlassSection.rows(readError: false), breakGlassSection(hasRows: true, failed: false))
    }

    // MARK: - Decline

    /// The veto that did not land is said on the row. It used to be `try?`: nothing showed, the
    /// next poll repainted the row as before, and the report released at the deadline.
    ///
    /// A veto that DID get through is not proof of a decline either: the server answers 200 with the
    /// status it stored, and on a request the grantee already retrieved that status is `released`.
    func testADeclineIsReportedUnlessTheServerConfirmedIt() async {
        let lost = await declineBreakGlass { throw URLError(.networkConnectionLost) }
        XCTAssertEqual("Couldn't decline — the request is still pending.", lost)
        XCTAssertEqual(DECLINE_FAILED_MESSAGE, lost)

        let vetoed = await declineBreakGlass { "vetoed" }
        XCTAssertNil(vetoed)
        // Its grant was withdrawn first: nothing will be released either way.
        let cancelled = await declineBreakGlass { "cancelled" }
        XCTAssertNil(cancelled)

        let tooLate = await declineBreakGlass { "released" }
        XCTAssertEqual("This request was already released — it could not be declined.", tooLate)
        XCTAssertEqual(DECLINE_TOO_LATE_MESSAGE, tooLate)

        // An answer that does not say the request stopped is not a decline.
        let stillPending = await declineBreakGlass { "pending" }
        XCTAssertEqual(DECLINE_FAILED_MESSAGE, stillPending)
    }

    /// The card lists pending requests only, so a request that released under a Decline would
    /// simply vanish on the next read — exactly as a Decline that worked. It stays, and says so.
    func testADeclineThatCameTooLateKeepsItsRow() {
        func request(_ id: String, _ status: String) -> BreakGlassRequestOut {
            BreakGlassRequestOut(
                id: id, grant_id: "grant-1", member_id: "member-1", status: status,
                veto_deadline: "2026-09-25T08:00:00Z", created_at: "2026-09-24T08:00:00Z"
            )
        }
        let requests = [
            request("open", "pending"),
            request("declined-too-late", "released"),
            request("released-untouched", "released"),
            request("declined-by-someone-else", "vetoed"),
        ]
        let errors = [
            "declined-too-late": DECLINE_FAILED_MESSAGE,
            "declined-by-someone-else": DECLINE_FAILED_MESSAGE,
        ]
        XCTAssertEqual(
            ["open", "declined-too-late"],
            incomingBreakGlassRows(requests, declineErrors: errors).map(\.id)
        )
        XCTAssertEqual(["open"], incomingBreakGlassRows(requests, declineErrors: [:]).map(\.id))
    }

    // MARK: - Bounded writes

    /// URLSession's timeout is per-read inactivity (the resource timeout is 7 days), so a link that
    /// trickles bytes held "Requesting…" and a disabled Prepare for as long as it stayed up. A write
    /// that does not answer in time fails, and the list is re-read.
    func testAWriteThatNeverAnswersFailsAtItsDeadline() async {
        let started = Date()
        do {
            try await boundedFormWrite(deadline: 0.1) {
                try await Task.sleep(nanoseconds: 30_000_000_000)
            }
            XCTFail("a write that never answered was reported as done")
        } catch {
            XCTAssertEqual(URLError.Code.timedOut, (error as? URLError)?.code)
        }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)

        let answered = try? await boundedFormWrite(deadline: 1) { "vetoed" }
        XCTAssertEqual("vetoed", answered)
    }

    /// A Prepare that got no answer may still have started the job, and the server does not dedupe
    /// a pending export: it must not read as "it failed, press it again".
    func testAPrepareThatWasNotAnsweredDoesNotInviteASecondOne() {
        let unanswered = prepareExportFailure("archive", URLError(.timedOut))
        XCTAssertFalse(unanswered.hasPrefix("Couldn't start"), unanswered)
        XCTAssertTrue(unanswered.contains("can't tell whether the archive started"), unanswered)
        XCTAssertEqual(prepareExportFailure("archive", URLError(.networkConnectionLost)), unanswered,
                       "a connection dropped after the request was sent may have started it too")

        // A URLError, not an NSError in NSURLErrorDomain: Darwin bridges that NSError to URLError
        // (so it reads as offline) but swift-corelibs-foundation does not, and the Linux harness and
        // the Mac would disagree.
        XCTAssertEqual(
            "Couldn't start the backup. " + OFFLINE_EXPORT_MESSAGE,
            prepareExportFailure("backup", URLError(.notConnectedToInternet))
        )
        XCTAssertEqual("Could not download. " + OFFLINE_EXPORT_MESSAGE, exportDownloadFailure(URLError(.notConnectedToInternet)))
        XCTAssertFalse(OFFLINE_EXPORT_MESSAGE.contains("Your details are still here"), "an export has no draft")
    }

    // MARK: - Owner grants

    /// A Grant that got no answer may have landed — `create_grant` is an upsert — so it must not
    /// read as "that failed, press it again". A refusal still says why.
    func testAGrantThatGotNoAnswerDoesNotSayItFailed() {
        let unconfirmed = "We couldn't confirm whether access was granted. Close this and check the list " +
            "before granting again."
        XCTAssertEqual(unconfirmed, grantFailureMessage(URLError(.timedOut)))
        XCTAssertEqual(unconfirmed, grantFailureMessage(URLError(.notConnectedToInternet)))
        XCTAssertEqual(
            unconfirmed,
            grantFailureMessage(ApiError.http(status: 503, body: "<html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil))
        )
        XCTAssertEqual(
            "x",
            grantFailureMessage(ApiError.http(status: 422, body: #"{"detail":"x"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        )
    }

    /// The owner's grants list is a plain view read, so it is pinned at its source: a failed read
    /// used to render through `grantsState.value ?? []` as "nothing granted" under a live Grant
    /// button. The pure `breakGlassSection` is already pinned above; this pins that OwnerGrants
    /// uses it, says the read failed, and that GrantDialog does the same for its member list.
    func testTheOwnerGrantsCardDoesNotReadAFailureAsNoGrants() throws {
        let source = try breakGlassPanelSource()
        let owner = try section(of: source, from: "private struct OwnerGrants", to: "private struct GrantDialog")
        XCTAssertFalse(owner.contains("(grantsState.value ?? [])"), "a failed grants read renders as no grants")
        XCTAssertTrue(owner.contains("breakGlassSection("))
        XCTAssertTrue(owner.contains(
            "Couldn't check the emergency access you've granted. Anything already granted still stands — " +
                "try again to see it."
        ))
        // A Grant that got no answer may have landed: every dismissal (a swipe-down included)
        // re-reads the list.
        XCTAssertTrue(owner.contains(".sheet(isPresented: $showGrant, onDismiss: { refresh += 1 })"))

        let dialog = try section(of: source, from: "private struct GrantDialog", to: "private struct SectionChips")
        XCTAssertFalse(dialog.contains("membersState.value ?? []"), "a failed members read renders as an empty picker")
        XCTAssertTrue(dialog.contains("Couldn't load who you can grant access to."))
        XCTAssertTrue(dialog.contains("grantFailureMessage(error)"))
    }

    /// Remove was `try?`: offline, the delete failed, the re-read failed, and the card said nothing
    /// — the owner believed emergency access was revoked while it still stood.
    func testARemoveThatFailedSaysTheGrantStands() throws {
        let source = try breakGlassPanelSource()
        XCTAssertFalse(source.contains("try? await repo.api.deleteBreakGlassGrant"), "a failed Remove is swallowed")
        XCTAssertTrue(source.contains("Couldn't remove this grant — it still stands."))
    }

    private func breakGlassPanelSource() throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/BreakGlassPanel.swift")
        return try String(contentsOf: file, encoding: .utf8)
    }

    private func section(of source: String, from start: String, to end: String) throws -> String {
        let lower = try XCTUnwrap(source.range(of: start), "\(start) not found")
        let upper = try XCTUnwrap(source.range(of: end, range: lower.upperBound..<source.endIndex), "\(end) not found")
        return String(source[lower.lowerBound..<upper.lowerBound])
    }

    @MainActor
    func testDeniedPollStaysPurgedThroughFailedRetryAndFallbackUntilLiveSuccess() async {
        var state = PolledRead<[Int]>(value: [136], failure: nil, loading: false)
        await runSettledPoll(get: { state }, set: { state = $0 }, next: { _ in nil }, read: {
            throw ApiError.http(status: 403, body: #"{"detail":"PRIVATE NOTE"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        })
        XCTAssertNil(state.value)
        XCTAssertEqual(state.readFailure?.kind, .denied)
        XCTAssertNotNil(state.retained.current.error)
        await runSettledPoll(get: { state }, set: { state = $0 }, next: { _ in nil }, read: {
            throw ApiError.http(status: 500, body: #"{"detail":"PRIVATE NOTE"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        })
        XCTAssertNil(state.value)
        XCTAssertNil(state.retained.succeededAt)
        let stamp: Int64 = 1_792_152_000_000
        await runSettledPoll(get: { state }, set: { state = $0 }, next: { _ in nil }, read: {
            ReadObservation.current?.record(failure: ReadFailure(kind: .server,
                requestId: "c2959ed8-d071-45dd-970b-ad3570aeeae6"), syncedAt: stamp)
            return [136]
        })
        XCTAssertNil(state.value)
        XCTAssertNil(state.retained.succeededAt)
        XCTAssertEqual(state.readFailure?.kind, .server)
        XCTAssertNotNil(state.retained.current.error)
        XCTAssertFalse(state.failure?.contains("PRIVATE NOTE") == true)
        await runSettledPoll(get: { state }, set: { state = $0 }, next: { _ in nil }, read: { [140] })
        XCTAssertEqual(state.value, [140])
        XCTAssertEqual(state.retained.current.value, [140])
        XCTAssertNil(state.failure)
        XCTAssertNotNil(state.retained.succeededAt)
    }

    @MainActor
    func testFallbackWithoutRevocationKeepsSavedStampWithoutWriteAuthority() async {
        var state = PolledRead<[Int]>()
        let stamp: Int64 = 1_792_152_000_000
        await runSettledPoll(get: { state }, set: { state = $0 }, next: { _ in nil }, read: {
            ReadObservation.current?.record(failure: ReadFailure(kind: .server,
                requestId: "c2959ed8-d071-45dd-970b-ad3570aeeae6"), syncedAt: stamp)
            return [136]
        })
        XCTAssertEqual(state.value, [136])
        XCTAssertEqual(state.retained.succeededAt, stamp)
        XCTAssertEqual(state.readFailure?.requestId, "c2959ed8-d071-45dd-970b-ad3570aeeae6")
        XCTAssertNotNil(state.retained.current.error)
    }

    // MARK: - The settled-poll loop

    /// Every read here takes longer than the poll interval. The next read starts only after the
    /// last one answered, so none is abandoned and none overlaps.
    @MainActor
    func testASlowPollDoesNotCancelItsOwnRead() async {
        let probe = ReadProbe(delay: 0.05)
        var state = PolledRead<Int>()
        await runSettledPoll(
            get: { state },
            set: { state = $0 },
            next: { settled in (settled.value ?? 0) < 4 ? 0.001 : nil },
            read: { try await probe.read() }
        )
        let counts = await probe.counts()
        XCTAssertEqual(4, counts.started)
        XCTAssertEqual(4, counts.finished, "a read was abandoned before it answered")
        XCTAssertFalse(counts.overlapped, "a poll started while the last read was still in flight")
        XCTAssertEqual(4, state.value)
        XCTAssertNil(state.failure)
        XCTAssertFalse(state.loading)
    }

    /// Read 2 fails: the rows from read 1 stay, the failure is said, and polling carries on to read
    /// 3, which clears it.
    @MainActor
    func testAFailedReadKeepsTheRowsItHadAndSaysSo() async {
        let probe = ReadProbe(delay: 0, failing: [2])
        var state = PolledRead<Int>()
        var settled: [PolledRead<Int>] = []
        await runSettledPoll(
            get: { state },
            set: { state = $0; if !$0.loading { settled.append($0) } },
            next: { _ in settled.count < 3 ? 0.001 : nil },
            read: { try await probe.read() }
        )
        XCTAssertEqual([1, 1, 3], settled.map { $0.value })
        XCTAssertEqual([false, true, false], settled.map { $0.failure != nil })
    }

    /// A read on a link that never answers still settles — as a failure, keeping its rows — so the
    /// poll and the Retry are never stuck behind a "loading" that cannot end.
    @MainActor
    func testAReadThatNeverAnswersSettlesAtItsDeadline() async {
        var state = PolledRead<Int>(value: 7, failure: nil, loading: false)
        let started = Date()
        await runSettledPoll(
            get: { state },
            set: { state = $0 },
            deadline: 0.1,
            next: { _ in nil },
            read: {
                try await Task.sleep(nanoseconds: 30_000_000_000)
                return 1
            }
        )
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
        XCTAssertEqual(7, state.value, "the rows it had are kept")
        XCTAssertNotNil(state.failure)
        XCTAssertFalse(state.loading)
    }

    /// A read replaced by a newer one (a Retry, a new identity) or abandoned by the view is not a
    /// failure: it writes nothing, and the read that replaced it owns the state.
    @MainActor
    func testACancelledReadWritesNothing() async {
        let box = PollStateBox(PolledRead(value: 1, failure: nil, loading: false))
        let poll = Task { @MainActor in
            await runSettledPoll(
                get: { box.state },
                set: { box.state = $0 },
                next: { _ in 0.001 },
                read: {
                    try await Task.sleep(nanoseconds: 30_000_000_000)
                    return 2
                }
            )
        }
        try? await Task.sleep(nanoseconds: 50_000_000)
        poll.cancel()
        await poll.value
        XCTAssertEqual(1, box.state.value)
        XCTAssertNil(box.state.failure, "a cancelled read is not a failed one")
    }
}

/// Counts reads, and whether two were ever in flight at once. Read `n` throws when `n` is in
/// `failing`.
private actor ReadProbe {
    private let delay: TimeInterval
    private let failing: Set<Int>
    private var started = 0
    private var finished = 0
    private var inFlight = 0
    private var overlapped = false

    init(delay: TimeInterval, failing: Set<Int> = []) {
        self.delay = delay
        self.failing = failing
    }

    func read() async throws -> Int {
        started += 1
        let n = started
        inFlight += 1
        if inFlight > 1 { overlapped = true }
        defer { inFlight -= 1 }
        try await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
        finished += 1
        if failing.contains(n) { throw URLError(.notConnectedToInternet) }
        return n
    }

    func counts() -> (started: Int, finished: Int, overlapped: Bool) {
        (started, finished, overlapped)
    }
}

@MainActor
private final class PollStateBox {
    var state: PolledRead<Int>
    init(_ state: PolledRead<Int>) { self.state = state }
}

// MARK: - Darwin-only: the real ApiService over a stubbed URLSession

/// Decline through the real client. The stub states its Content-Type on every reply (the
/// `RecoveryURLProtocol` trap): an API error is JSON.
final class BreakGlassDeclineTests: XCTestCase {
    private var api: ApiService!

    override func setUp() {
        DeclineStubURLProtocol.reset()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeclineStubURLProtocol.self]
        api = ApiService(tokens: TokenStore(), session: URLSession(configuration: config))
    }

    override func tearDown() {
        DeclineStubURLProtocol.reset()
    }

    func testAFailedDeclineIsReported() async {
        let api = self.api!

        // The server (or the proxy in front of it) failed the veto.
        DeclineStubURLProtocol.reply = .init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#)
        let refused = await declineBreakGlass { try await api.vetoBreakGlassRequest("family-1", "request-1").status }
        XCTAssertEqual(DECLINE_FAILED_MESSAGE, refused)

        // No answer at all.
        DeclineStubURLProtocol.reply = nil
        let unreachable = await declineBreakGlass { try await api.vetoBreakGlassRequest("family-1", "request-1").status }
        XCTAssertEqual(DECLINE_FAILED_MESSAGE, unreachable)

        // A 200 is not a decline: the veto is a no-op on a request the grantee already retrieved,
        // and the server answers with the status it stored.
        DeclineStubURLProtocol.reply = .init(status: 200, contentType: "application/json", body: vetoReply("released"))
        let tooLate = await declineBreakGlass { try await api.vetoBreakGlassRequest("family-1", "request-1").status }
        XCTAssertEqual(DECLINE_TOO_LATE_MESSAGE, tooLate)

        // Confirmed: nothing to say, the re-read removes the row.
        DeclineStubURLProtocol.reply = .init(status: 200, contentType: "application/json", body: vetoReply("vetoed"))
        let declined = await declineBreakGlass { try await api.vetoBreakGlassRequest("family-1", "request-1").status }
        XCTAssertNil(declined)

        XCTAssertEqual(4, DeclineStubURLProtocol.requests.count)
        XCTAssertTrue(DeclineStubURLProtocol.requests.allSatisfy {
            $0.httpMethod == "POST" &&
                $0.url?.path.hasSuffix("/families/family-1/break-glass-requests/request-1/veto") == true
        })
    }

    /// The server's `BreakGlassRequestOut` for request-1, carrying the status it stored.
    private func vetoReply(_ status: String) -> String {
        #"{"id":"request-1","grant_id":"grant-1","member_id":"member-1","status":""# + status
            + #"","veto_deadline":"2026-09-25T08:00:00Z","created_at":"2026-09-24T08:00:00Z"}"#
    }
}

/// URLSession stand-in with one scripted reply; `nil` fails the request as if there were no network.
private final class DeclineStubURLProtocol: URLProtocol {
    struct Reply {
        let status: Int
        let contentType: String?
        let body: String
    }

    private static let lock = NSLock()
    private static var scripted: Reply?
    private static var seen: [URLRequest] = []

    static var reply: Reply? {
        get { lock.lock(); defer { lock.unlock() }; return scripted }
        set { lock.lock(); defer { lock.unlock() }; scripted = newValue }
    }

    static var requests: [URLRequest] {
        lock.lock(); defer { lock.unlock() }
        return seen
    }

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        scripted = nil
        seen = []
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        let reply = Self.scripted
        Self.lock.unlock()
        guard let reply else {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        var headers: [String: String] = [:]
        if let contentType = reply.contentType { headers["Content-Type"] = contentType }
        let response = HTTPURLResponse(
            url: request.url!, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
