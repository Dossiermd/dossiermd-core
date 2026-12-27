import XCTest
@testable import DossierMD

// TWIN: web DeveloperPage.test.tsx ↔ Android ApiKeysUsageRefreshTest, including deferred
// expansion/mutation reads.
@MainActor
final class ApiKeysUsageRefreshTests: XCTestCase {
    private func token(_ id: String = "key-1") throws -> ApiTokenOut {
        var token = try JSONDecoder().decode(ApiTokenOut.self, from: Data(#"{"id":"key-1","name":"Usage fixture","family_id":"family-1","last_four":"1234","created_at":"2026-10-24T12:00:00Z"}"#.utf8))
        token.id = id
        return token
    }
    private func usage(_ id: String) -> ApiUsageOut {
        ApiUsageOut(key_id: id, points: [ApiUsagePoint(day: "2026-10-25", requests: 1, errors: 0)])
    }
    func testSummaryLiterals() {
        XCTAssertEqual(apiUsageSummary(0, 0), "No requests yet")
        XCTAssertEqual(apiUsageSummary(1, 0), "1 request in the last 30 days")
        XCTAssertEqual(apiUsageSummary(42, 2), "42 requests in the last 30 days · 2 errors")
        XCTAssertEqual(apiUsageSummary(2, 1), "2 requests in the last 30 days · 1 error")
        XCTAssertEqual(apiUsageRefreshNanoseconds, 30_000_000_000)
        XCTAssertEqual(apiUsageNote, "Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute.")
    }
    func testManualRefreshReplacesFirstUseAndStopsWhenInactive() async throws {
        var token = try token()
        var listCalls = 0, usageCalls = 0
        let reads = ApiKeysUsageReads(identity: "login-1|family-1|owner",
            loadTokens: { listCalls += 1; return [token] },
            loadUsage: { id in usageCalls += 1; return self.usage(id) })
        reads.setVisible(true)
        reads.setExpanded("key-1", open: true)
        await reads.refresh()
        XCTAssertNil(reads.tokens.result.value?.first?.last_used_at)
        token.last_used_at = "2026-10-25T12:00:00Z"
        await reads.refresh()
        XCTAssertEqual(reads.tokens.result.value?.first?.last_used_at, token.last_used_at)
        XCTAssertEqual(listCalls, 2)
        XCTAssertEqual(usageCalls, 2)
        reads.setVisible(false)
        await reads.poll(sleep: { _ in XCTFail("Inactive screen must not poll"); throw CancellationError() })
        XCTAssertEqual(listCalls, 2)
    }
    func testPollWaitsExactlyThirtySecondsAndStopsOnCollapse() async throws {
        let token = try token()
        var calls = 0, sleeps = 0
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: { calls += 1; return [token] }, loadUsage: usage)
        reads.setVisible(true)
        reads.setExpanded("key-1", open: true)
        await reads.poll { nanos in
            XCTAssertEqual(nanos, 30_000_000_000)
            sleeps += 1
            if sleeps == 2 { throw CancellationError() }
        }
        XCTAssertEqual(calls, 1)
        XCTAssertEqual(sleeps, 2)
        reads.setExpanded("key-1", open: false)
        await reads.poll { _ in XCTFail("Collapsed screen must not sleep"); throw CancellationError() }
        XCTAssertEqual(calls, 1)
    }
    func testOldPollCannotReadAfterHideResumeOrCollapseReopen() async throws {
        for transition in ["hide", "collapse", "retire"] {
            let token = try token()
            var listCalls = 0, usageCalls = 0, sleeps = 0
            let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
                listCalls += 1
                return [token]
            }, loadUsage: { id in
                usageCalls += 1
                return self.usage(id)
            })
            reads.setVisible(true)
            reads.setExpanded("key-1", open: true)
            await reads.refresh()
            await reads.poll { nanos in
                XCTAssertEqual(nanos, 30_000_000_000)
                sleeps += 1
                if sleeps > 1 { throw CancellationError() }
                // The old sleep can finish after the screen has already become active again.
                if transition == "hide" {
                    reads.setVisible(false)
                    reads.setVisible(true)
                } else if transition == "collapse" {
                    reads.setExpanded("key-1", open: false)
                    reads.setExpanded("key-1", open: true)
                } else { reads.retire() }
            }
            XCTAssertEqual(sleeps, 1, transition)
            XCTAssertEqual(listCalls, 1, transition)
            XCTAssertEqual(usageCalls, 1, transition)
            if transition != "retire" {
                await reads.refresh()
                XCTAssertEqual(listCalls, 2, transition)
                XCTAssertEqual(usageCalls, 2, transition)
                var restartedSleeps = 0
                await reads.poll { nanos in
                    XCTAssertEqual(nanos, 30_000_000_000)
                    restartedSleeps += 1
                    if restartedSleeps == 2 { throw CancellationError() }
                }
                XCTAssertEqual(restartedSleeps, 2, transition)
                XCTAssertEqual(listCalls, 3, transition)
                XCTAssertEqual(usageCalls, 3, transition)
            }
        }
    }

    func testQueuedPollEpochCannotStartReadsAfterCollapseOrHide() async throws {
        for transition in ["collapse", "hide", "collapse-reopen", "hide-resume"] {
            let token = try token()
            var listCalls = 0, usageCalls = 0
            let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
                listCalls += 1
                return [token]
            }, loadUsage: { id in
                usageCalls += 1
                return self.usage(id)
            })
            reads.setVisible(true)
            reads.setExpanded("key-1", open: true)
            // A wake-up has captured this epoch, but its read has not started yet.
            let epoch = reads.pollGeneration
            if transition.hasPrefix("collapse") {
                reads.setExpanded("key-1", open: false)
                if transition == "collapse-reopen" { reads.setExpanded("key-1", open: true) }
            } else {
                reads.setVisible(false)
                if transition == "hide-resume" { reads.setVisible(true) }
            }
            await reads.refresh(pollEpoch: epoch)
            XCTAssertEqual(listCalls, 0, transition)
            XCTAssertEqual(usageCalls, 0, transition)
        }
    }

    func testManualRefreshJoiningPollStillReadsTheListAfterCollapse() async throws {
        let token = try token()
        let entered = expectation(description: "polled list started")
        let joined = expectation(description: "manual refresh joined")
        var release: CheckedContinuation<[ApiTokenOut], Error>?
        var listCalls = 0, usageCalls = 0
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            listCalls += 1
            return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
        }, loadUsage: { id in usageCalls += 1; return self.usage(id) })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        let epoch = reads.pollGeneration
        let poll = Task { await reads.refresh(pollEpoch: epoch) }
        await fulfillment(of: [entered], timeout: 30)
        reads.setExpanded("key-1", open: false)
        let manual = Task { joined.fulfill(); await reads.refresh() }
        await fulfillment(of: [joined], timeout: 30)
        release?.resume(returning: [token])
        await poll.value; await manual.value
        XCTAssertEqual(listCalls, 1)
        XCTAssertEqual(usageCalls, 0)
        XCTAssertEqual(reads.tokens.result.value?.first?.id, token.id)
    }

    func testRefreshCoalescesAndRetireRejectsLatePublication() async throws {
        let token = try token()
        var release: CheckedContinuation<[ApiTokenOut], Error>?
        let entered = expectation(description: "read started")
        var calls = 0
        let reads = ApiKeysUsageReads(identity: "old-owner", loadTokens: {
            calls += 1
            return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
        }, loadUsage: usage)
        reads.setVisible(true)
        reads.setExpanded("key-1", open: true)
        let first = Task { await reads.refresh() }
        await fulfillment(of: [entered], timeout: 30)
        let second = Task { await reads.refresh() }
        await Task.yield()
        XCTAssertEqual(calls, 1)
        reads.retire()
        release?.resume(returning: [token])
        await first.value; await second.value
        XCTAssertNil(reads.tokens.result.value)
        XCTAssertTrue(reads.usage.isEmpty)
    }
    func testOpeningAnotherKeyDuringUsageReadQueuesImmediateFollowUp() async throws {
        let firstToken = try token(), secondToken = try token("key-2")
        let entered = expectation(description: "first key usage started")
        let joined = expectation(description: "second key refresh joined")
        var release: CheckedContinuation<ApiUsageOut, Error>?
        var listCalls = 0, usageIds: [String] = []
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            listCalls += 1
            return [firstToken, secondToken]
        }, loadUsage: { id in
            usageIds.append(id)
            if usageIds.count == 1 {
                return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
            }
            return self.usage(id)
        })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        let first = Task { await reads.refresh() }
        await fulfillment(of: [entered], timeout: 30)
        reads.setExpanded("key-2", open: true)
        let second = Task { joined.fulfill(); await reads.refresh() }
        await fulfillment(of: [joined], timeout: 30)
        XCTAssertEqual(listCalls, 1)
        XCTAssertEqual(usageIds, ["key-1"])
        release?.resume(returning: usage("key-1"))
        await first.value; await second.value
        XCTAssertEqual(listCalls, 2)
        XCTAssertEqual(usageIds, ["key-1", "key-1", "key-2"])
        XCTAssertEqual(reads.usage["key-2"]?.result.value?.points.first?.requests, 1)
        XCTAssertEqual(reads.expanded, Set(["key-1", "key-2"]))
    }
    func testPostCreateRefreshQueuesAfterStaleListAndCoalescesMutationBurst() async throws {
        let oldToken = try token(), newToken = try token("key-2")
        let entered = expectation(description: "pre-create list started")
        let joined = expectation(description: "post-create refresh joined")
        joined.expectedFulfillmentCount = 2
        var release: CheckedContinuation<[ApiTokenOut], Error>?
        var calls = 0
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            calls += 1
            if calls == 1 {
                return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
            }
            return [oldToken, newToken]
        }, loadUsage: usage)
        reads.setVisible(true)
        let first = Task { await reads.refresh() }
        await fulfillment(of: [entered], timeout: 30)
        let second = Task { joined.fulfill(); await reads.refresh(afterMutation: true) }
        let third = Task { joined.fulfill(); await reads.refresh(afterMutation: true) }
        await fulfillment(of: [joined], timeout: 30)
        XCTAssertEqual(calls, 1)
        release?.resume(returning: [oldToken])
        await first.value; await second.value; await third.value
        XCTAssertEqual(calls, 2)
        XCTAssertEqual(reads.tokens.result.value?.map(\.id), ["key-1", "key-2"])
    }
    func testUnchangedRefreshTriggersCoalesceWithoutAnotherRead() async throws {
        let token = try token()
        let entered = expectation(description: "list started")
        let joined = expectation(description: "unchanged refresh joined")
        var release: CheckedContinuation<[ApiTokenOut], Error>?
        var calls = 0
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            calls += 1
            return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
        }, loadUsage: usage)
        reads.setVisible(true)
        let first = Task { await reads.refresh() }
        await fulfillment(of: [entered], timeout: 30)
        let second = Task { joined.fulfill(); await reads.refresh() }
        await fulfillment(of: [joined], timeout: 30)
        release?.resume(returning: [token])
        await first.value; await second.value
        XCTAssertEqual(calls, 1)
    }
    func testHidingDropsQueuedExpansionAndMutationWork() async throws {
        let firstToken = try token(), secondToken = try token("key-2")
        let entered = expectation(description: "usage started")
        let joined = expectation(description: "mutation refresh joined")
        var release: CheckedContinuation<ApiUsageOut, Error>?
        var listCalls = 0, usageCalls = 0
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            listCalls += 1
            return [firstToken, secondToken]
        }, loadUsage: { _ in
            usageCalls += 1
            return try await withCheckedThrowingContinuation { release = $0; entered.fulfill() }
        })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        let first = Task { await reads.refresh() }
        await fulfillment(of: [entered], timeout: 30)
        reads.setExpanded("key-2", open: true)
        let second = Task { joined.fulfill(); await reads.refresh(afterMutation: true) }
        await fulfillment(of: [joined], timeout: 30)
        reads.setVisible(false)
        release?.resume(returning: usage("key-1"))
        await first.value; await second.value
        XCTAssertEqual(listCalls, 1)
        XCTAssertEqual(usageCalls, 1)
        XCTAssertTrue(reads.usage.isEmpty)
    }
    func testRetainsTransientFailureButAuthorizationClearsAllProtectedReads() async throws {
        let token = try token()
        var failure: Error?
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: {
            if let failure { throw failure }; return [token]
        }, loadUsage: { id in
            if let failure { throw failure }; return self.usage(id)
        })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        await reads.refresh()
        failure = URLError(.notConnectedToInternet)
        await reads.refresh()
        XCTAssertNotNil(reads.tokens.result.value)
        XCTAssertNotNil(reads.tokens.refreshError)
        XCTAssertNotNil(reads.usage["key-1"]?.result.value)
        failure = ApiError.http(status: 403, body: #"{"detail":"revoked"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        await reads.refresh()
        XCTAssertNil(reads.tokens.result.value)
        XCTAssertTrue(reads.usage.isEmpty)
    }
    func testUsageTransportReadsOnlyAndDecodesFirstUse() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        AuthStubURLProtocol.respond { request in
            let body = request.url!.path.hasSuffix("/usage")
                ? #"{"key_id":"key-1","points":[{"day":"2026-10-25","requests":1,"errors":0}]}"#
                : #"[{"id":"key-1","name":"Usage fixture","family_id":"family-1","last_four":"1234","created_at":"2026-10-24T12:00:00Z","last_used_at":"2026-10-25T12:00:00Z"}]"#
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: { try await api.apiTokens() },
            loadUsage: { try await api.apiTokenUsage($0, days: 30) })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        await reads.refresh()
        XCTAssertEqual(reads.tokens.result.value?.first?.last_used_at, "2026-10-25T12:00:00Z")
        XCTAssertEqual(reads.usage["key-1"]?.result.value?.points.first?.requests, 1)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 2)
        XCTAssertTrue(AuthStubURLProtocol.requests.allSatisfy { $0.httpMethod == "GET" })
    }

    func testInitialUsageFailureCanRetryAndRevokeReceiptOutranksStaleList() async throws {
        let token = try token()
        var failed = true
        let reads = ApiKeysUsageReads(identity: "owner", loadTokens: { [token] }, loadUsage: { id in
            if failed { throw URLError(.notConnectedToInternet) }
            return self.usage(id)
        })
        reads.setVisible(true); reads.setExpanded("key-1", open: true)
        await reads.refresh()
        XCTAssertNil(reads.usage["key-1"]?.result.value)
        XCTAssertNotNil(reads.usage["key-1"]?.result.error)
        failed = false
        await reads.refresh()
        XCTAssertEqual(reads.usage["key-1"]?.result.value?.points.first?.requests, 1)
        reads.acknowledgeRevoke("key-1")
        await reads.refresh()
        XCTAssertTrue(reads.acknowledgedRevokes.contains("key-1"))
        XCTAssertTrue(reads.expanded.isEmpty)
        XCTAssertTrue(reads.usage.isEmpty)
    }
}
