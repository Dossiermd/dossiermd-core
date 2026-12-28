import XCTest
@testable import DossierMD

/// The ONE sharing helper. TWIN: android SharingStepUpTest.kt.
@MainActor
final class SharingStepUpTests: XCTestCase {
    private let owner = RecentAuthOwner(user_id: "user", family_id: "family", server_origin: "https://server", session_generation: 1)
    private func refusal(_ purpose: String = "sharing") -> ApiError {
        ApiError.http(status: 428, body: #"{"detail":{"code":"recent_auth_required","purpose":"\#(purpose)"}}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }
    private func receipt(_ token: String = "receipt", owner: RecentAuthOwner? = nil) -> RecentAuthReceipt {
        RecentAuthReceipt(token: token, expires_at: 400, owner: owner ?? self.owner)
    }
    private func controller(onRequired: @escaping () -> Void = {}, proof: @escaping () -> RecentAuthReceipt?) -> RecentAuthController {
        let owner = owner
        return RecentAuthController(getOwner: { owner }, now: { 100 }, onRequired: onRequired, requestProof: { _ in proof() })
    }
    /// Every send of a run, as the closure saw them. An actor, because the closure is `@Sendable`.
    private actor Sends {
        var tokens: [String?] = []
        func add(_ token: String?) { tokens.append(token) }
    }

    override func setUp() async throws { SharingReceipts.shared.clear() }
    override func tearDown() async throws { SharingReceipts.shared.clear() }

    func testAReceiptRidesAlongAndSeveralSharesPromptOnce() async throws {
        var prompts = 0
        let sends = Sends()
        let denied = refusal()
        let first = controller { prompts += 1; return self.receipt() }
        let answer: String = try await first.runSharing { token in
            await sends.add(token)
            if token == nil { throw denied }
            return "shared"
        }
        XCTAssertEqual(answer, "shared")
        let seen = await sends.tokens
        XCTAssertEqual(seen, [nil, "receipt"])
        XCTAssertEqual(prompts, 1)
        // A second site, a second controller: the receipt outlives the screen that earned it.
        let second = controller { XCTFail("no second prompt"); return nil }
        _ = try await second.runSharing { token in await sends.add(token) }
        let last = await sends.tokens.last
        XCTAssertEqual(last, "receipt")
    }

    func testASecond428DoesNotLoopAndAsksAgainNextTime() async throws {
        var prompts = 0
        let sends = Sends()
        let denied = refusal()
        let auth = controller { prompts += 1; return self.receipt() }
        do {
            let _: Void = try await auth.runSharing { token in await sends.add(token); throw denied }
            XCTFail("a refused receipt must surface")
        } catch let refused as LocalWriteRefusal {
            XCTAssertEqual(refused.message, RECENT_AUTH_SHARING_REQUIRED)
        }
        let count = await sends.tokens.count
        XCTAssertEqual(count, 2)
        XCTAssertEqual(prompts, 1)
        XCTAssertNil(SharingReceipts.shared.live(owner, 100), "a refused receipt is not kept")
    }

    func testAHeldReceiptTheServerRefusesPromptsOnceWithTheRequiredCopy() async throws {
        SharingReceipts.shared.store(receipt("stale"))
        var required = 0
        let sends = Sends()
        let denied = refusal()
        let auth = controller(onRequired: { required += 1 }) { self.receipt("fresh") }
        let _: Void = try await auth.runSharing { token in
            await sends.add(token)
            if token == "stale" { throw denied }
        }
        let seen = await sends.tokens
        XCTAssertEqual(seen, ["stale", "fresh"])
        XCTAssertEqual(required, 1)
    }

    func testABulk428IsNotASharing428AndViceVersa() async throws {
        XCTAssertTrue(sharingAuthRequired(428, "recent_auth_required", "sharing"))
        XCTAssertFalse(sharingAuthRequired(428, "recent_auth_required", "bulk_egress"))
        XCTAssertFalse(recentAuthRequired(428, "recent_auth_required", "sharing"))
        let auth = controller { XCTFail("a bulk 428 never prompts for sharing"); return nil }
        let bulk = refusal("bulk_egress")
        do {
            let _: Void = try await auth.runSharing { _ in throw bulk }
            XCTFail("a bulk 428 passes through")
        } catch let error as ApiError { XCTAssertEqual(error.status, 428) }
        // And the bulk flow neither accepts a sharing 428 nor sees the sharing receipt.
        SharingReceipts.shared.store(receipt("sharing-receipt"))
        var bulkProofs = 0
        var seen: String?
        let owner = owner
        let sharing = refusal()
        let bulkAuth = RecentAuthController(getOwner: { owner }, now: { 100 }, requestProof: { _ in
            bulkProofs += 1
            return RecentAuthReceipt(token: "bulk-receipt", expires_at: 400, owner: owner)
        })
        do {
            let _: Void = try await bulkAuth.run(.backup("family")) { token, _, _ in seen = token; throw sharing }
            XCTFail("a sharing 428 is not a bulk retry")
        } catch let error as ApiError { XCTAssertEqual(error.status, 428) }
        XCTAssertEqual(seen, "bulk-receipt")
        XCTAssertEqual(bulkProofs, 1)
    }

    func testACancelledPromptIsARefusalThatKeepsTheForm() async throws {
        let sends = Sends()
        let denied = refusal()
        let auth = controller { nil }
        do {
            let _: Void = try await auth.runSharing { token in await sends.add(token); throw denied }
            XCTFail("a cancelled prompt must surface")
        } catch let refused as LocalWriteRefusal {
            XCTAssertEqual(refused.message, RECENT_AUTH_SHARING_CANCELLED)
        }
        let count = await sends.tokens.count
        XCTAssertEqual(count, 1, "nothing is sent after a declined proof")
        let refused = LocalWriteRefusal(message: RECENT_AUTH_SHARING_CANCELLED)
        XCTAssertFalse(formWriteOutcomeUnknown(refused))
        XCTAssertEqual(friendlyWriteError(refused, "fallback"), RECENT_AUTH_SHARING_CANCELLED)
        XCTAssertEqual(passwordWriteFailure(refused, "fallback"), RECENT_AUTH_SHARING_CANCELLED)
    }

    func testAProofForAnotherOwnerIsNeverSent() async throws {
        let sends = Sends()
        let denied = refusal()
        let other = RecentAuthOwner(user_id: "other", family_id: "family", server_origin: "https://server", session_generation: 1)
        let auth = controller { self.receipt(owner: other) }
        do {
            let _: Void = try await auth.runSharing { token in await sends.add(token); throw denied }
            XCTFail("another owner's proof must not send")
        } catch let refused as LocalWriteRefusal { XCTAssertEqual(refused.message, RECENT_AUTH_FAILED) }
        let count = await sends.tokens.count
        XCTAssertEqual(count, 1)
    }

    func testAReceiptNeverCrossesFamilyServerOrSession() {
        SharingReceipts.shared.store(receipt())
        XCTAssertNil(SharingReceipts.shared.live(RecentAuthOwner(user_id: "user", family_id: "other", server_origin: "https://server", session_generation: 1), 100))
        XCTAssertNil(SharingReceipts.shared.live(RecentAuthOwner(user_id: "user", family_id: "family", server_origin: "https://other", session_generation: 1), 100))
        XCTAssertNil(SharingReceipts.shared.live(RecentAuthOwner(user_id: "user", family_id: "family", server_origin: "https://server", session_generation: 2), 100))
        XCTAssertNil(SharingReceipts.shared.live(owner, 400))
    }

    func testAnUnansweredSendIsOutcomeUnknownNotAFailure() async throws {
        let owner = owner
        let auth = RecentAuthController(getOwner: { owner }, now: { 100 }, sendDeadline: 0.02, requestProof: { _ in nil })
        do {
            let _: Void = try await auth.runSharing { _ in try await Task.sleep(nanoseconds: 5_000_000_000) }
            XCTFail("an unanswered send must surface")
        } catch {
            XCTAssertEqual((error as? URLError)?.code, .timedOut)
            XCTAssertTrue(formWriteOutcomeUnknown(error))
            XCTAssertEqual(formWriteFailureMessage(error, "fallback"), UNCONFIRMED_WRITE_MESSAGE)
        }
    }

    /// A sealed send (prepare, read every file, Argon2, upload, activate) takes its own longer
    /// deadline; the form deadline would cut it off. TWIN: Android `aSealedSendTakesItsOwnLongerDeadline`.
    func testASealedSendTakesItsOwnLongerDeadline() async throws {
        let owner = owner
        let auth = RecentAuthController(getOwner: { owner }, now: { 100 }, sendDeadline: 0.02, requestProof: { _ in nil })
        let sealed: String = try await auth.runSharing(deadline: 5) { _ in
            try await Task.sleep(nanoseconds: 200_000_000)
            return "sealed"
        }
        XCTAssertEqual(sealed, "sealed")
        let documents = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../DossierMD/Screens/DocumentRows.swift"), encoding: .utf8)
        XCTAssertTrue(documents.contains("sharing.runSharing(repo, deadline: OfflinePolicy.longRequestDeadline)"))
        let doctor = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../DossierMD/UI/DoctorSharingFlow.swift"), encoding: .utf8)
        XCTAssertTrue(doctor.contains("sharing.runSharing(repo, deadline: OfflinePolicy.longRequestDeadline)"))
    }

    func testAKeyedFormStaysCorrectableAfterACancelledPrompt() {
        var submit = CreateSubmit()
        let owner = WriteOwner(epoch: nil, userId: "", familyId: "family", subjectId: "", endpoint: "invitations")
        let snapshot = WriteSnapshot(owner: owner, bodyJson: "{}", key: "key-12345", capturedAtEpochMs: RetryClock.system.wallMs())
        XCTAssertNotNil(submit.begin(snapshot: snapshot))
        submit.end(outcome: nil, error: LocalWriteRefusal(message: RECENT_AUTH_SHARING_CANCELLED))
        XCTAssertEqual(submit.error, RECENT_AUTH_SHARING_CANCELLED)
        XCTAssertEqual(submit.phase, .FAILED)
        XCTAssertFalse(submit.editsLocked, "the fields stay open")
        XCTAssertEqual(submit.snapshot?.key, "key-12345", "the same key goes with the next send")
    }

    func testAGrantEditRetriesWithTheReceiptInItsHeader() async throws {
        // A PATCH that widens a break-glass grant reaches as far as creating one.
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "https://example.test/")! })
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            XCTAssertEqual(request.httpMethod, "PATCH")
            XCTAssertTrue(request.url!.path.hasSuffix("/families/family/break-glass-grants/grant"))
            guard request.value(forHTTPHeaderField: "X-Step-Up-Token") == "receipt" else {
                return .init(status: 428, contentType: "application/json", body: #"{"detail":{"code":"recent_auth_required","purpose":"sharing"}}"#)
            }
            return .init(status: 200, contentType: "application/json", body: #"{"id":"grant","member_id":"m","connection_id":"c","sections":[],"delay_hours":0,"include_private":true,"link_expires_days":7,"active":true}"#)
        }
        let grant = try await controller { self.receipt() }.runSharing { stepUp in
            try await api.updateBreakGlassGrant("family", "grant", BreakGlassGrantUpdate(include_private: true), stepUpToken: stepUp)
        }
        XCTAssertTrue(grant.include_private)
        XCTAssertEqual(AuthStubURLProtocol.requests.map { $0.value(forHTTPHeaderField: "X-Step-Up-Token") }, [nil, "receipt"])
    }

    func testSessionEndForgetsTheReceipt() {
        SharingReceipts.shared.store(receipt())
        LocalPHI.clearAll()
        XCTAssertNil(SharingReceipts.shared.live(owner, 100))
    }
}
