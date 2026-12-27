import XCTest
@testable import DossierMD

/// The live-update stream must heal itself.
/// Twin of Android `RealtimeRecoveryTest.kt`.
///
/// Before the fix the stream socket had a day-long timeout (a half-open connection was never
/// noticed), a ticket mint that failed for ANY reason was retried every 5 s for ever (a refusal
/// included), and every drop re-dialled after a fixed 3 s however often the server hung up.
///
/// Nothing here touches the network or waits in real time: the ticket mint is a stubbed
/// ApiService, GET /events is answered by `StreamStubURLProtocol`, and the reconnect wait is an
/// injected sleep that records each delay and, past a limit, cancels the client's loop — so a
/// test can await it.
final class RealtimeClientTests: XCTestCase {
    func testEveryResyncResourceUsesTheProductionMappingWithoutRefreshingPeople() {
        let expected: [String: Set<RealtimeEffect>] = [
            "notifications": [.notifications], "supplements": [.supplements, .recordExplanations, .hubsData],
            "support": [.support], "exports": [.exports], "import-runs": [.imports],
            "profile": [.session], "measurements": [.measurements, .hubsData], "inbox": [.inbox],
            "memberships": [.memberships], "shares": [.sharing]
        ]
        XCTAssertEqual(Set(expected.keys), Set(RealtimeClient.RESYNC_RESOURCES))
        for resource in RealtimeClient.RESYNC_RESOURCES { XCTAssertEqual(realtimeEffects(resource), expected[resource], resource) }
        XCTAssertEqual(realtimeEffects("devices"), [.session])
        XCTAssertEqual(realtimeEffects("documents"), [.documents, .recordExplanations, .sharing])
        XCTAssertEqual(realtimeEffects("records"), [.recordExplanations, .hubsLayout, .sharing])
        XCTAssertEqual(realtimeEffects("lab-panels"), [.recordExplanations, .hubsData])
        XCTAssertEqual(realtimeEffects("record-explanations"), [.recordExplanations])
        XCTAssertEqual(realtimeEffects("hubs"), [.hubsLayout])
        XCTAssertTrue(realtimeEffects("members").isEmpty)
        XCTAssertTrue(realtimeEffects("unknown").isEmpty)
    }

    @MainActor func testPrivacyEventsRefreshActiveLinksAndIncomingHistory() {
        for resource in ["records", "documents", "shares"] {
            let before = SharingRefresh.shared.version
            applyMainShellRealtimeResource(resource, notifications: {}, reloadSession: {}, measurements: {})
            XCTAssertEqual(SharingRefresh.shared.version, before + 1, resource)
        }
    }

    func testMembershipAndProfileApplicationUseOnlyTheirOwnSignals() {
        var calls: [RealtimeEffect] = []
        func apply(_ effect: RealtimeEffect) {
            applyRealtimeEffect(
                effect,
                notifications: { calls.append(.notifications) },
                supplements: { calls.append(.supplements) },
                memberships: { calls.append(.memberships) },
                reloadSession: { calls.append(.session) },
                support: { calls.append(.support) },
                documents: { calls.append(.documents) },
                inbox: { calls.append(.inbox) },
                exports: { calls.append(.exports) },
                imports: { calls.append(.imports) },
                measurements: { calls.append(.measurements) },
                recordExplanations: { calls.append(.recordExplanations) },
                sharing: { calls.append(.sharing) },
                hubs: { calls.append($0 == .LAYOUT ? .hubsLayout : .hubsData) }
            )
        }
        for effect in realtimeEffects("memberships") { apply(effect) }
        XCTAssertEqual(calls, [.memberships])
        for effect in realtimeEffects("profile") { apply(effect) }
        XCTAssertEqual(calls, [.memberships, .session])
    }

    @MainActor func testMembershipEventsAndResyncLeavePersonRostersAlone() {
        let members = MembersRefresh.shared.version
        let memberships = MembershipsRefresh.shared.version
        var sessionReads = 0
        applyMainShellRealtimeResource("memberships", notifications: {}, reloadSession: { sessionReads += 1 }, measurements: {})
        XCTAssertEqual(MembershipsRefresh.shared.version, memberships + 1)
        XCTAssertEqual(MembersRefresh.shared.version, members)
        XCTAssertEqual(sessionReads, 0)
        for resource in RealtimeClient.RESYNC_RESOURCES {
            applyMainShellRealtimeResource(resource, notifications: {}, reloadSession: { sessionReads += 1 }, measurements: {})
            XCTAssertEqual(MembersRefresh.shared.version, members, resource)
        }
        XCTAssertEqual(MembershipsRefresh.shared.version, memberships + 2)
        XCTAssertEqual(sessionReads, 1, "profile resync reloads the signed-in role")
    }

    @MainActor func testHubResourcesUseTheProductionSignalsAndKeepTheirOwnEffects() async throws {
        let layout = HubsRefresh.shared.layout
        let data = HubsRefresh.shared.data
        let explanations = RecordExplanationsRefresh.shared.version
        applyMainShellRealtimeResource("records", notifications: {}, reloadSession: {}, measurements: {})
        XCTAssertEqual(HubsRefresh.shared.layout, layout + 1)
        XCTAssertEqual(HubsRefresh.shared.data, data + 1)
        XCTAssertEqual(RecordExplanationsRefresh.shared.version, explanations + 1)
        var measurementRefreshes = 0
        let supplements = SupplementsRefresh.shared.version
        for resource in ["measurements", "supplements"] {
            applyMainShellRealtimeResource(resource, notifications: {}, reloadSession: {}, measurements: { measurementRefreshes += 1 })
        }
        XCTAssertEqual(measurementRefreshes, 1)
        XCTAssertEqual(SupplementsRefresh.shared.version, supplements + 1)
        XCTAssertEqual(HubsRefresh.shared.data, data + 1)
        for _ in 0..<50 {
            if HubsRefresh.shared.data == data + 2 { break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        XCTAssertEqual(HubsRefresh.shared.data, data + 2)
        XCTAssertEqual(HubsRefresh.shared.layout, layout + 1)
    }

    override func setUp() {
        StreamStubURLProtocol.reset()
    }

    override func tearDown() {
        StreamStubURLProtocol.reset()
    }

    private func stubbedStreams() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StreamStubURLProtocol.self]
        return URLSession(configuration: config)
    }

    /// Awaits the client's loop — bounded, so a regression that loops fails the test instead of
    /// hanging it.
    private func settle(_ client: RealtimeClient, within seconds: TimeInterval = 30) async throws {
        guard let running = client.task else { return }
        let ended: Void? = try await OfflinePolicy.withDeadline(seconds) { await running.value }
        XCTAssertNotNil(ended, "the client's loop must end")
    }

    private func jsonError(_ status: Int, _ detail: String) -> ApiError {
        .http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    private func htmlError(_ status: Int, _ title: String) -> ApiError {
        .http(status: status, body: "<html>\(title)</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
    }

    func testADeadStreamIsDetectedByTheServerHeartbeat() async throws {
        // app/api/events.py sends a `ping` event every _HEARTBEAT_SECONDS = 20. A timeout of a day
        // waits for ever on a half-open socket, so the stream dies silently and never reconnects.
        let heartbeat: TimeInterval = 20
        XCTAssertEqual(60, RealtimeClient.streamReadTimeout)
        let config = RealtimeClient(api: TicketStub { _ in "t" }).client.configuration
        XCTAssertEqual(RealtimeClient.streamReadTimeout, config.timeoutIntervalForRequest)
        XCTAssertGreaterThanOrEqual(
            config.timeoutIntervalForRequest, 2 * heartbeat,
            "the read timeout must outlive two heartbeats, so one late ping is not a drop"
        )
        XCTAssertLessThanOrEqual(
            config.timeoutIntervalForRequest, 4 * heartbeat,
            "…and still be a detector: a half-open stream must fail within a few heartbeats"
        )

        // The stream request set its own day-long timeout as well; it must carry the same bound.
        let waits = Waits()
        let client = RealtimeClient(api: TicketStub { _ in "t" }, session: stubbedStreams(), sleep: waits.endAfter(1))
        client.connect { _ in }
        try await settle(client)
        let stream = try XCTUnwrap(StreamStubURLProtocol.streams.first)
        XCTAssertEqual(RealtimeClient.streamReadTimeout, stream.timeoutInterval)
    }

    func testADroppedStreamReconnectsWithBackoff() async throws {
        // Default stub: GET /events opens and ends at once — the server restarting under it.
        let tickets = TicketStub { "t\($0)" }
        let waits = Waits()
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

        client.connect { _ in }
        try await settle(client)

        XCTAssertEqual(2, tickets.calls, "a stream the server closed must reconnect on its own")
        XCTAssertEqual(["t1", "t2"], StreamStubURLProtocol.tickets, "each reconnect opens the stream with a fresh ticket")
        let first = try XCTUnwrap(waits.delays.first)
        XCTAssertTrue(
            (1 ... 2).contains(first),
            "the reconnect must wait out the first backoff step, not spin against a server that just hung up (waited \(first) s)"
        )
    }

    // The server mints 43 canonical base64url characters (`-`, `_`, no dots), sent as
    // the only query item `ticket`. The client never decodes it, carries its exact bytes, mints
    // one per connection and stores none. Twins: Android RealtimeRecoveryTest.reconnectUsesFreshOpaqueTickets, web
    // RealtimeBridge.test.tsx / offline.test.ts.
    private static let opaqueFirst = "Ab-_" + String(repeating: "A", count: 38) + "w"
    private static let opaqueSecond = String(repeating: "_", count: 42) + "8"

    func testReconnectUsesFreshOpaqueTickets() async throws {
        let first = Self.opaqueFirst
        let second = Self.opaqueSecond
        let tickets = TicketStub { $0 == 1 ? first : second }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(2))
        client.connect { _ in }
        try await settle(client)
        XCTAssertEqual(2, tickets.calls)
        let seen = StreamStubURLProtocol.tickets
        XCTAssertTrue(seen == [first, second], "fresh opaque tickets, byte for byte")
        for request in StreamStubURLProtocol.streams {
            let items = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)!.queryItems!
            XCTAssertEqual(["ticket"], items.map(\.name))
            XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
            // The existing install header still rides the stream (the server matches it).
            XCTAssertEqual(DeviceIdentity.deviceId, request.value(forHTTPHeaderField: "X-Device-Id"))
        }
        let stored = UserDefaults.standard.dictionaryRepresentation().values.map { "\($0)" }.joined()
        XCTAssertFalse(stored.contains(first) || stored.contains(second), "no ticket is persisted")
    }

    func testARedirectedAdmissionIsNotFollowedAndMintsAgain() async throws {
        let elsewhere = URL(string: "https://elsewhere.example/events")!
        StreamStubURLProtocol.respond { request in
            request.url?.host == "elsewhere.example"
                ? .init(status: 200, contentType: "text/event-stream", body: "")
                : .init(status: 302, contentType: nil, body: "", redirect: elsewhere)
        }
        let first = Self.opaqueFirst
        let second = Self.opaqueSecond
        let tickets = TicketStub { $0 == 1 ? first : second }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(2))
        client.connect { _ in }
        try await settle(client)
        XCTAssertEqual(2, tickets.calls, "a refused redirect is a failed attempt: mint again")
        XCTAssertFalse(
            StreamStubURLProtocol.all.contains { $0.url?.host == "elsewhere.example" },
            "the redirect target must never receive the ticket"
        )
    }

    func testAnOpaqueTicketThatLandsAfterCloseOpensNothing() async throws {
        let started = expectation(description: "the mint is in flight")
        let gate = Gate()
        let late = Self.opaqueFirst
        let tickets = TicketStub { _ in
            started.fulfill()
            await gate.wait()
            return late
        }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(1))
        client.connect { _ in }
        await fulfillment(of: [started], timeout: 30)
        let running = try XCTUnwrap(client.task)
        client.close() // sign-out or identity change while the mint is in flight
        gate.open()
        let ended: Void? = try await OfflinePolicy.withDeadline(30) { await running.value }
        XCTAssertNotNil(ended)
        XCTAssertEqual(0, StreamStubURLProtocol.streams.count)
    }

    func testAStreamThatFailsReconnects() async throws {
        // The ticket minted, then the proxy answered GET /events with its HTML 502 while the
        // server behind it restarted.
        StreamStubURLProtocol.respond { _ in .init(status: 502, contentType: "text/html", body: "<html>Bad Gateway</html>") }
        let tickets = TicketStub { "t\($0)" }
        let waits = Waits()
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

        client.connect { _ in }
        try await settle(client)

        XCTAssertEqual(2, StreamStubURLProtocol.streams.count, "a stream that FAILED (not merely ended) must reconnect")
        XCTAssertEqual(2, tickets.calls)
    }

    func testAServerThatKeepsHangingUpIsBackedOffFurtherEachTime() async throws {
        // GET /events answers and hangs up at once, again and again — or keeps returning 503
        // "realtime unavailable" from a server that booted without Redis. The wait must grow per
        // drop, and a stream that lived for under a liveness window must not reset it — or every
        // open app re-dials every 1–2 s for ever.
        let tickets = TicketStub { "t\($0)" }
        let waits = Waits()
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(4))

        client.connect { _ in }
        try await settle(client)

        let delays = waits.delays
        XCTAssertEqual(4, delays.count)
        for (i, range) in [1.0 ... 2.0, 2.0 ... 4.0, 4.0 ... 8.0, 8.0 ... 16.0].enumerated() where i < delays.count {
            XCTAssertTrue(
                range.contains(delays[i]),
                "drop \(i + 1) must wait out backoff step \(i) (\(range)), waited \(delays[i]) s — a stream that hung up at once must not reset the backoff"
            )
        }
    }

    func testAFailedTicketMintRetries() async throws {
        // The server is restarting behind its proxy (HTML 502), a hotel Wi-Fi's sign-in page
        // answered instead of DossierMD (HTML 403), the app knows it is offline (ApiService's
        // short-circuit), or the mint's socket timed out: none of these is DossierMD refusing the
        // stream, and giving up left the session with no live updates.
        let failures: [Error] = [
            htmlError(502, "Bad Gateway"),
            htmlError(403, "Sign in to the Wi-Fi"),
            URLError(.notConnectedToInternet),
            URLError(.timedOut),
        ]
        for failure in failures {
            StreamStubURLProtocol.reset()
            let tickets = TicketStub { call in
                if call == 1 { throw failure }
                return "t\(call)"
            }
            let waits = Waits()
            let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

            client.connect { _ in }
            try await settle(client)

            XCTAssertEqual(2, tickets.calls, "a mint that failed with \(failure) must be retried")
            XCTAssertEqual(["t2"], StreamStubURLProtocol.tickets, "the retried ticket must open the stream (\(failure))")
            let first = try XCTUnwrap(waits.delays.first)
            XCTAssertTrue((1 ... 2).contains(first), "the retry must back off (\(failure)), waited \(first) s")
        }
    }

    func testATicketMintThatDrewA401Retries() async throws {
        // A refresh that could not reach DossierMD now surfaces as URLError(.notConnectedToInternet),
        // but a bare 401 still surfaces when the session was replaced meanwhile, and an
        // offline unlock mints before it has an access token. Neither is DossierMD refusing the
        // stream: the next attempt succeeds.
        let unauthorized = jsonError(401, "invalid token")
        let tickets = TicketStub { call in
            if call == 1 { throw unauthorized }
            return "t\(call)"
        }
        let waits = Waits()
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

        client.connect { _ in }
        try await settle(client)

        XCTAssertEqual(2, tickets.calls, "a 401 on the ticket mint must be retried")
        XCTAssertEqual(["t2"], StreamStubURLProtocol.tickets)
    }

    func testATicketMintAskedToComeBackLaterRetries() async throws {
        // 408 and 429 mean "ask again later" by definition, whoever sends them — and a
        // rate-limiting CDN in front of the API answers a whole fleet reconnecting after a
        // restart with exactly that, in HTML.
        let answers: [ApiError] = [
            htmlError(429, "Too Many Requests"),
            jsonError(429, "Too many requests"),
            htmlError(408, "Request Timeout"),
        ]
        for answer in answers {
            StreamStubURLProtocol.reset()
            let tickets = TicketStub { call in
                if call == 1 { throw answer }
                return "t\(call)"
            }
            let waits = Waits()
            let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

            client.connect { _ in }
            try await settle(client)

            XCTAssertEqual(2, tickets.calls, "a \(answer.status) (\(answer.contentType ?? "no type")) on the mint must be retried")
        }
    }

    func testATicketDossierMDRefusedIsNotRetried() async throws {
        // DossierMD itself answered no — the shared demo account is read-only and its POST
        // /events/ticket is a JSON 403; a server without the endpoint answers a JSON 404. Asking
        // again cannot change either answer.
        let refusals = [jsonError(403, "the demo account is read-only"), jsonError(404, "Not Found")]
        for refusal in refusals {
            StreamStubURLProtocol.reset()
            let tickets = TicketStub { _ in throw refusal }
            let waits = Waits()
            let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(1))

            client.connect { _ in }
            try await settle(client)

            XCTAssertEqual(1, tickets.calls, "a \(refusal.status) from DossierMD must not be retried")
            XCTAssertEqual([], waits.delays, "a refusal must not even schedule a retry (\(refusal.status))")
            XCTAssertEqual(0, StreamStubURLProtocol.streams.count)
        }
    }

    func testReconnectDelaysBackOffWithJitterAndACap() {
        // Equal jitter over the recovery ladder (2 s → 30 s): each step waits between half and all
        // of its step, the step doubles per consecutive failure, and it never exceeds the cap.
        let ladder: [(failures: Int, low: TimeInterval, high: TimeInterval)] = [
            (0, 1, 2), (1, 2, 4), (2, 4, 8), (3, 8, 16), (4, 15, 30), (10, 15, 30), (Int.max, 15, 30),
        ]
        for step in ladder {
            XCTAssertEqual(step.low, RealtimeClient.reconnectDelay(failures: step.failures, random: { 0 }), "failures \(step.failures)")
            XCTAssertEqual(step.high, RealtimeClient.reconnectDelay(failures: step.failures, random: { 1 }), "failures \(step.failures)")
            let outside = (0 ..< 50).map { _ in RealtimeClient.reconnectDelay(failures: step.failures) }
                .filter { !(step.low ... step.high).contains($0) }
            XCTAssertEqual([], outside, "failures \(step.failures): drawn outside \(step.low)...\(step.high)")
        }
        // Jittered: many clients dropped by one server restart must not all come back at once.
        let spread = Set((0 ..< 50).map { _ in RealtimeClient.reconnectDelay(failures: 0) })
        XCTAssertGreaterThan(spread.count, 10, "reconnect delays must be jittered, got \(spread)")
    }

    func testAClosedClientNeverReconnects() async throws {
        // The stream drops, a reconnect is waiting, and then the app is backgrounded (close()).
        // The cancelled loop must never mint another ticket or reopen the stream.
        let tickets = TicketStub { "t\($0)" }
        let parked = expectation(description: "the drop is waiting to reconnect")
        parked.assertForOverFulfill = false
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: { _ in
            parked.fulfill()
            try await Task.sleep(nanoseconds: 60 * 1_000_000_000)
        })

        client.connect { _ in }
        await fulfillment(of: [parked], timeout: 30)
        let running = try XCTUnwrap(client.task)
        client.close()

        let ended: Void? = try await OfflinePolicy.withDeadline(30) { await running.value }
        XCTAssertNotNil(ended, "close() must cancel the pending reconnect, not let it run out")
        XCTAssertNil(client.task)
        XCTAssertEqual(1, tickets.calls, "a closed client must not mint another ticket")
        XCTAssertEqual(1, StreamStubURLProtocol.streams.count, "a closed client must not reopen the stream")
    }

    func testALateTicketCannotReopenAClosedStream() async throws {
        // The app is backgrounded while the ticket mint is still in flight, and the ticket arrives
        // afterwards. It must not open a stream for a client that has been closed or replaced.
        let started = expectation(description: "the mint is in flight")
        let gate = Gate()
        let tickets = TicketStub { _ in
            started.fulfill()
            await gate.wait()
            return "late-ticket"
        }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(1))

        client.connect { _ in }
        await fulfillment(of: [started], timeout: 30)
        let running = try XCTUnwrap(client.task)
        client.close()
        gate.open()

        let ended: Void? = try await OfflinePolicy.withDeadline(30) { await running.value }
        XCTAssertNotNil(ended, "a closed client must not wait for its abandoned mint")
        XCTAssertEqual(0, StreamStubURLProtocol.streams.count, "a late ticket must not reopen a backgrounded stream")
    }

    func testAShellThatReappearsReopensItsStreamAndResyncs() async throws {
        // A full-screen cover (the workout editor) makes the shell disappear, which closes the
        // stream, and reappear with no scene-phase change, which used to leave it closed.
        let received = Received()
        let tickets = TicketStub { "t\($0)" }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(1))
        client.pause()

        client.resume(active: false) { received.append($0) }
        XCTAssertNil(client.task, "a backgrounded app keeps its stream closed")

        client.resume(active: true) { received.append($0) }
        let running = try XCTUnwrap(client.task)
        client.resume(active: true) { _ in XCTFail("a running stream must not be replaced") }
        XCTAssertEqual(client.task, running)
        try await settle(client)

        XCTAssertEqual(1, tickets.calls)
        XCTAssertEqual(RealtimeClient.RESYNC_RESOURCES, received.values, "what was published while it was closed is gone")
    }

    func testAConnectUnderTheCoverStillResyncs() async throws {
        // Backgrounded and reopened under the cover, the stream is opened by the scene phase.
        let received = Received()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: Waits().endAfter(1))
        client.pause()
        client.close()

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(RealtimeClient.RESYNC_RESOURCES, received.values)
    }

    func testAnAttemptReplacedBeforeItOpenedStillResyncs() async throws {
        let received = Received()
        let tickets = TicketStub { call in
            if call == 1 { try await Task.sleep(nanoseconds: 5_000_000_000) }
            return "t\(call)"
        }
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: Waits().endAfter(1))
        client.pause()
        client.resume(active: true) { received.append($0) }
        while tickets.calls == 0 { try await Task.sleep(nanoseconds: 10_000_000) }

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(RealtimeClient.RESYNC_RESOURCES, received.values)
    }

    func testAnEventReachesTheCallback() async throws {
        // The reconnect loop must not have lost the stream's one job: a `data:` frame's resource
        // reaches the shell; comments and the server's `ping` event do not, and the frame after a
        // ping still does.
        StreamStubURLProtocol.respond { _ in
            .init(
                status: 200, contentType: "text/event-stream",
                body: ": connected\n\ndata: {\"resource\":\"notifications\",\"family_id\":\"f-1\"}\n\nevent: ping\ndata: {}\n\ndata: {\"resource\":\"profile\"}\n\n"
            )
        }
        let received = Received()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: Waits().endAfter(1))

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(["notifications", "profile"], received.values)
    }

    func testAStreamReopenedAfterADropResyncsEveryResource() async throws {
        // The server keeps no event ids and honours no Last-Event-ID (app/realtime.py), so
        // whatever it published between a drop and the jittered reconnect (up to 30 s) is gone.
        // The reopened stream must re-announce every resource the shell reacts to — with no
        // server event — the way web invalidates every query on reopen.
        let received = Received()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: Waits().endAfter(2))

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(2, StreamStubURLProtocol.streams.count, "the stream must have dropped and reopened once")
        XCTAssertEqual(RealtimeClient.RESYNC_RESOURCES, received.values, "the reopen must resync every resource")
        XCTAssertTrue(received.values.contains("notifications"))
        XCTAssertTrue(received.values.contains("profile"))
        XCTAssertTrue(received.values.contains("memberships"))
        XCTAssertTrue(received.values.contains("shares"))
    }

    func testTheFirstOpenDoesNotResync() async throws {
        // Nothing was missed before the first open: a fresh connect has just loaded everything.
        let received = Received()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: Waits().endAfter(1))

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(1, StreamStubURLProtocol.streams.count)
        XCTAssertEqual([], received.values, "the first open must not resync")
    }

    func testAMissedInboxTransitionRefreshesOnReconnectWithoutAServerEvent() async throws {
        let received = Received()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: Waits().endAfter(2))
        // Empty stream bodies carry no events; recovery alone must refresh the stale Inbox.
        client.connect { received.append($0) }
        try await settle(client)
        XCTAssertEqual(2, StreamStubURLProtocol.streams.count)
        XCTAssertEqual(1, received.values.filter { $0 == "inbox" }.count)
    }

    // MARK: Restore/replay recovery. Twins: web RealtimeBridge.test.tsx
    // "recoveryStreamClosesAndReconnectsAfterRetryFloor" ↔ Android RealtimeClientRecoveryTest.kt.

    func testRecoveryStreamClosesAndReconnectsAfterRetryFloor() async throws {
        let cases: [(code: String, delay: String, floor: TimeInterval)] = [
            ("restore_replay_pending", #","retry_after_seconds":7"#, 7),
            ("restore_gate_busy", #","retry_after_seconds":7"#, 7),
            ("restore_replay_pending", "", 5),
        ]
        for item in cases {
            StreamStubURLProtocol.reset()
            StreamStubURLProtocol.respond { _ in
                .init(
                    status: 200, contentType: "text/event-stream",
                    body: ": connected\n\nevent: recovery\ndata: {\"code\":\"\(item.code)\"\(item.delay)}\n\n"
                        + "data: {\"resource\":\"records\",\"family_id\":\"f-1\"}\n\n"
                )
            }
            let received = Received()
            let waits = Waits()
            let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: waits.endAfter(2))

            client.connect { received.append($0) }
            try await settle(client)

            let first = try XCTUnwrap(waits.delays.first)
            XCTAssertEqual(item.floor, first, "\(item.code) must wait out the server's floor")
            XCTAssertFalse(received.values.contains("records"), "nothing after the recovery frame is forwarded")
            XCTAssertEqual(2, StreamStubURLProtocol.streams.count, "exactly one reconnect per floor")
        }
    }

    func testAnUnknownRecoveryCodeIsIgnored() async throws {
        StreamStubURLProtocol.respond { _ in
            .init(
                status: 200, contentType: "text/event-stream",
                body: "event: recovery\ndata: {\"code\":\"private_source\",\"retry_after_seconds\":9}\n\n"
                    + "data: {\"resource\":\"notifications\"}\n\n"
            )
        }
        let received = Received()
        let waits = Waits()
        let client = RealtimeClient(api: TicketStub { "t\($0)" }, session: stubbedStreams(), sleep: waits.endAfter(1))

        client.connect { received.append($0) }
        try await settle(client)

        XCTAssertEqual(["notifications"], received.values)
        let first = try XCTUnwrap(waits.delays.first)
        XCTAssertTrue((1 ... 2).contains(first), "no floor from an unknown code")
    }

    func testBusy503AndReplay409TicketRefusalsWaitForTheFloorAndKeepTheSession() async throws {
        let refusals: [(Int, String)] = [(503, "restore_gate_busy"), (503, "restore_replay_pending")]
        for (status, code) in refusals {
            StreamStubURLProtocol.reset()
            let refusal = ApiError.http(
                status: status, body: #"{"detail":{"code":"\#(code)","message":"fixed"}}"#,
                contentType: "application/json", requestId: nil, retryAfterSeconds: 7
            )
            let tickets = TicketStub { call in
                if call == 1 { throw refusal }
                return "t\(call)"
            }
            let waits = Waits()
            let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(2))

            client.connect { _ in }
            try await settle(client)

            XCTAssertEqual(2, tickets.calls, "a \(status) \(code) is temporary, not a terminal refusal")
            let first = try XCTUnwrap(waits.delays.first)
            XCTAssertEqual(7, first, "the reconnect waits for Retry-After")
        }
    }

    func testAnotherConflictStillStopsTheStream() async throws {
        let refusal = jsonError(409, "private_source")
        let tickets = TicketStub { _ in throw refusal }
        let waits = Waits()
        let client = RealtimeClient(api: tickets, session: stubbedStreams(), sleep: waits.endAfter(1))

        client.connect { _ in }
        try await settle(client)

        XCTAssertEqual(1, tickets.calls)
        XCTAssertEqual([], waits.delays)
    }
}

// MARK: - Test doubles

/// Stands in for POST /events/ticket (Android's `Proxy` over ApiService): call N is answered by
/// `answer(N)` — a ticket, or an error to throw.
private final class TicketStub: ApiService, @unchecked Sendable {
    private let lock = NSLock()
    private let answer: @Sendable (Int) async throws -> String
    private var count = 0

    init(_ answer: @escaping @Sendable (Int) async throws -> String) {
        self.answer = answer
        super.init(tokens: TokenStore())
    }

    var calls: Int {
        lock.lock(); defer { lock.unlock() }
        return count
    }

    private func nextCall() -> Int {
        lock.lock(); defer { lock.unlock() }
        count += 1
        return count
    }

    override func eventTicket() async throws -> SseTicket {
        SseTicket(ticket: try await answer(nextCall()))
    }
}

/// The reconnect wait: records each delay and returns at once, until the `limit`-th wait, which
/// ends the client's loop the way `close()` would — it cancels the loop's task and throws.
private final class Waits: @unchecked Sendable {
    private let lock = NSLock()
    private var recorded: [TimeInterval] = []

    var delays: [TimeInterval] {
        lock.lock(); defer { lock.unlock() }
        return recorded
    }

    private func record(_ seconds: TimeInterval) -> Int {
        lock.lock(); defer { lock.unlock() }
        recorded.append(seconds)
        return recorded.count
    }

    func endAfter(_ limit: Int) -> @Sendable (TimeInterval) async throws -> Void {
        { seconds in
            guard self.record(seconds) >= limit else { return }
            withUnsafeCurrentTask { $0?.cancel() }
            throw CancellationError()
        }
    }
}

/// Holds a mint until the test lets it answer.
private final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var isOpen = false
    private var waiter: CheckedContinuation<Void, Never>?

    func wait() async {
        await withCheckedContinuation { continuation in
            lock.lock()
            if isOpen {
                lock.unlock()
                continuation.resume()
            } else {
                waiter = continuation
                lock.unlock()
            }
        }
    }

    func open() {
        lock.lock()
        isOpen = true
        let waiter = self.waiter
        self.waiter = nil
        lock.unlock()
        waiter?.resume()
    }
}

/// Resources the client delivered, in order.
private final class Received: @unchecked Sendable {
    private let lock = NSLock()
    private var seen: [String] = []

    var values: [String] {
        lock.lock(); defer { lock.unlock() }
        return seen
    }

    func append(_ resource: String) {
        lock.lock(); defer { lock.unlock() }
        seen.append(resource)
    }
}

/// Answers GET /events per request. The default is a stream that opens and ends at once. The
/// Content-Type is part of every reply (the RecoveryURLProtocol trap):
/// a stub that hard-codes one cannot tell a proxy's HTML answer from the API's.
private final class StreamStubURLProtocol: URLProtocol {
    struct Reply {
        let status: Int
        let contentType: String?
        let body: String
        /// A 3xx's Location: the stub asks the loading system to redirect there.
        var redirect: URL? = nil
    }

    private static let lock = NSLock()
    private static var responder: (URLRequest) -> Reply = defaultResponder
    private static var seen: [URLRequest] = []
    private static let defaultResponder: (URLRequest) -> Reply = { _ in
        Reply(status: 200, contentType: "text/event-stream", body: "")
    }

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        responder = defaultResponder
        seen = []
    }

    static func respond(_ responder: @escaping (URLRequest) -> Reply) {
        lock.lock(); defer { lock.unlock() }
        self.responder = responder
    }

    /// Every GET /events the client opened, in order.
    static var streams: [URLRequest] {
        lock.lock(); defer { lock.unlock() }
        return seen.filter { $0.url?.path.hasSuffix("/events") == true }
    }

    /// The `?ticket=` each stream was opened with.
    static var tickets: [String] {
        streams.map { request in
            URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "ticket" }?.value ?? ""
        }
    }

    /// Every request the stub saw, any path (a followed redirect would show up here).
    static var all: [URLRequest] {
        lock.lock(); defer { lock.unlock() }
        return seen
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        let reply = Self.responder(request)
        Self.lock.unlock()
        var headers: [String: String] = [:]
        if let contentType = reply.contentType { headers["Content-Type"] = contentType }
        if let target = reply.redirect { headers["Location"] = target.absoluteString }
        let response = HTTPURLResponse(
            url: request.url!, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers
        )!
        if let target = reply.redirect {
            // The task delegate decides; a refused redirect ends this attempt with the 3xx.
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: target), redirectResponse: response)
            client?.urlProtocolDidFinishLoading(self)
            return
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
