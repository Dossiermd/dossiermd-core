import XCTest
@testable import DossierMD

// TWIN: Android AssistantFailureCopyTest / AssistantHistoryReadStateTest and web AssistantPage.test.tsx.
final class AssistantAuthorityTests: XCTestCase {
    func testJsonConversationRefusalsKeepSessionClassifiersAndDeadlines() {
        for status in [404, 409] {
            let error = ApiError.http(status: status, body: #"{"detail":"conversation not found"}"#,
                                      contentType: "application/json")
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        }
        for status in [401, 403] {
            let error = ApiError.http(status: status, body: #"{"detail":"denied"}"#, contentType: "application/json")
            XCTAssertTrue(OfflinePolicy.isSessionRejected(error))
            XCTAssertTrue(OfflinePolicy.isApiRejection(error))
        }
        XCTAssertEqual(OfflinePolicy.sessionDeadline, 4)
        XCTAssertEqual(OfflinePolicy.readDeadline, 20)
    }

    func testOnlyTypedStreamUnavailabilityClearsHistory() throws {
        let message = "This conversation is no longer available. Start a new conversation."
        for code in ["conversation_unavailable", nil] as [String?] {
            var frame: [String: String] = ["type": "error", "message": message]
            frame["code"] = code
            let event = try JSONDecoder().decode(AssistantStreamEvent.self, from: JSONSerialization.data(withJSONObject: frame))
            let error = AssistantStreamError(message: event.message ?? "stream error", code: event.code)
            XCTAssertEqual(assistantConversationUnavailable(error), code != nil)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        }
        XCTAssertFalse(assistantConversationUnavailable(URLError(.timedOut)))
        XCTAssertFalse(assistantConversationUnavailable(ApiError.http(status: 429, body: "")))
    }

    func testHistoryRefusalRetainsHttpMetadataAndRetryWrapper() {
        let http = ApiError.http(status: 409,
            body: #"{"detail":{"code":"conversation_history_unavailable"}}"#,
            contentType: "application/json", requestId: "assistant-request", retryAfterSeconds: 5)
        let retry = AuthRetry(retryAfterSeconds: 5, deadlineEpochSeconds: 100, afterDate: false)
        for error in [http, http.retainingAuthRetry(retry)] {
            XCTAssertTrue(assistantConversationUnavailable(error))
            XCTAssertEqual(error.requestId, "assistant-request")
            XCTAssertEqual(error.retryAfterSeconds, 5)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
        XCTAssertFalse(assistantConversationUnavailable(ApiError.http(status: 409,
            body: #"{"detail":{"code":"resource_busy"}}"#, contentType: "application/json")))
    }

    func testLateResultsNeedMatchingOwnerGenerationAndSelectedThread() {
        XCTAssertTrue(assistantRequestIsCurrent("u1:f1", "u1:f1", 1, 1, "t1", "t1"))
        XCTAssertFalse(assistantRequestIsCurrent("u1:f1", "u2:f1", 1, 1, "t1", "t1"))
        XCTAssertFalse(assistantRequestIsCurrent("u1:f1", "u1:f2", 1, 1, "t1", "t1"))
        XCTAssertFalse(assistantRequestIsCurrent("u1:f1", "u1:f1", 1, 2, "t1", "t1"))
        XCTAssertFalse(assistantRequestIsCurrent("u1:f1", "u1:f1", 1, 1, "t1", nil))
        // A pre-done list captured nil; the post-done refresh captures the persisted thread.
        // TWIN: web AssistantPage / Android AssistantHistoryReadStateTest held-list regression.
        XCTAssertFalse(assistantRequestIsCurrent("u1:f1", "u1:f1", 1, 1, nil, "t-new"))
        XCTAssertTrue(assistantRequestIsCurrent("u1:f1", "u1:f1", 1, 1, "t-new", "t-new"))
    }

    @MainActor func testRealHttpHandlersPreserveTokensVaultAndQueueForLocalRefusals() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        let fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        var endings = 0
        fixture.tokens.onSessionEnding = { endings += 1 }
        defer {
            fixture.tokens.onSessionEnding = nil
            fixture.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "assistant-pending", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        let body = AssistantChatRequest(question: "q", history: [], thread_id: "t1", member_id: nil)
        let api = fixture.repository.api
        let operations: [(String, () async throws -> Void)] = [
            ("/assistant/threads", { _ = try await api.assistantThreads("family-1") }),
            ("/assistant/threads", { _ = try await api.createAssistantThread("family-1", AssistantThreadCreate()) }),
            ("/assistant/threads/t1", { _ = try await api.renameAssistantThread("family-1", "t1", AssistantThreadRename(title: "Title")) }),
            ("/assistant/threads/t1", { try await api.deleteAssistantThread("family-1", "t1") }),
            ("/assistant/threads/t1", { _ = try await api.assistantThread("family-1", "t1") }),
            ("/assistant/chat", { _ = try await api.assistantChat("family-1", body) }),
            ("/assistant/chat/stream", { for try await _ in fixture.repository.assistantStream("family-1", body) {} }),
        ]
        let saved = fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.0
        XCTAssertNotNil(saved)
        for status in [404, 409] {
            for (path, operation) in operations {
                RecoveryURLProtocol.route(path, .init(status: status, body: #"{"detail":{"code":"conversation_history_unavailable"}}"#))
                do { try await operation(); XCTFail("Expected HTTP refusal") } catch {
                    XCTAssertEqual((error as? ApiError)?.status, status)
                    XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
                    XCTAssertFalse(OfflinePolicy.isApiRejection(error))
                }
                XCTAssertEqual(fixture.tokens.accessToken(), "access")
                XCTAssertEqual(fixture.tokens.refreshToken(), "refresh")
                XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.0, saved)
                let pending = await queue.snapshot()
                XCTAssertEqual(pending.map(\.idempotencyKey), ["assistant-pending"])
                XCTAssertEqual(endings, 0)
            }
        }
        RecoveryURLProtocol.route("/assistant/chat/stream", .init(status: 200, contentType: "text/event-stream",
            body: "data: {\"type\":\"error\",\"code\":\"conversation_unavailable\"}\n\n"))
        var frames = 0
        for try await event in fixture.repository.assistantStream("family-1", body) {
            frames += 1
            let error = AssistantStreamError(message: event.message ?? "stream error", code: event.code)
            XCTAssertTrue(assistantConversationUnavailable(error))
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        }
        XCTAssertEqual(frames, 1)
        XCTAssertEqual(fixture.tokens.accessToken(), "access")
        XCTAssertEqual(fixture.tokens.refreshToken(), "refresh")
        XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.0, saved)
        let pending = await queue.snapshot()
        XCTAssertEqual(pending.map(\.idempotencyKey), ["assistant-pending"])
        XCTAssertEqual(endings, 0)
    }
}
