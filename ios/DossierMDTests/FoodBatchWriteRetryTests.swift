import XCTest
@testable import DossierMD

/// The food-estimate confirmation is ONE keyed batch
/// create (`POST food-entries/batch`), sent exactly as `FoodEstimatePanel.dispatch` sends it —
/// `CreateSubmit` + `runFormWrite` + `api.logFoodBatch(bodyJson:)` over the real ApiService. When
/// the answer is lost after the server committed, the attempt stays unknown with its edits locked;
/// Retry resends the SAME key and bytes (one batch, both rows, the one photo association, the
/// captured Oct 16 breakfast) whatever the live defaults became, and the server's replay marker —
/// never the submitted rows — acknowledges it. A definite refusal stays correctable under the same
/// key. TWIN: Android ui/FoodBatchWriteRetryTest.kt.
@MainActor final class FoodBatchWriteRetryTests: XCTestCase {
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!

    override func setUp() async throws {
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: CreateRetryFixtures.Health())
    }

    override func tearDown() async throws {
        tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline()
    }

    private func proposal(_ submit: CreateSubmit, day: String = "2026-10-16", meal: String = "breakfast") throws -> WriteSnapshot {
        let batch = FoodEntryBatch(member_id: "m", logged_on: day, meal: meal, meal_photo_id: "photo-1", entries: [
            FoodEntryItem(name: "Fixture porridge", nutrients: Nutrients()),
            FoodEntryItem(name: "Fixture berries", nutrients: Nutrients()),
        ])
        return try formWriteSnapshot(batch, owner: formWriteOwner(repo, "family-1", "m", "food-entries/batch", userId: "user-1"), submit: submit)
    }

    /// The panel's own sender, verbatim.
    private func send(_ submit: inout CreateSubmit, _ candidate: WriteSnapshot) async -> FormWriteResult? {
        guard let snapshot = submit.begin(snapshot: candidate) else { return nil }
        let repo = self.repo!
        let result = await runFormWrite(snapshot: snapshot) { frozen in
            _ = try await repo.api.logFoodBatch(frozen.owner.familyId, idempotencyKey: frozen.key, bodyJson: frozen.bodyJson)
            return .SYNCED
        }
        submit.end(outcome: result.outcome, error: result.error)
        return result
    }

    private func batches() -> [(key: String, body: Data)] {
        RepoStubURLProtocol.requests(pathSuffix: "/food-entries/batch", method: "POST").map { seen in
            (seen.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "", seen.body ?? Data())
        }
    }

    func testALostBatchAnswerKeepsTheAttemptAndRetryResendsTheSameBatch() async throws {
        var lose = true
        var committed = Set<String>()
        RepoStubURLProtocol.respond { request in
            guard request.url?.path.hasSuffix("/food-entries/batch") == true else {
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            committed.insert(request.value(forHTTPHeaderField: "Idempotency-Key") ?? "")
            if lose { lose = false; return .init(status: 200, contentType: "application/json", body: "", error: URLError(.networkConnectionLost)) }
            // The server's acknowledgement is a replay marker, never the submitted rows.
            return .init(status: 200, contentType: "application/json", body: #"{"id":"m","idempotent_replay":true}"#)
        }
        var submit = CreateSubmit()
        let first = try proposal(submit)
        let sentFirst = await send(&submit, first)
        let lost = try XCTUnwrap(sentFirst)
        XCTAssertNil(lost.outcome)
        XCTAssertEqual(submit.phase, .UNKNOWN)
        XCTAssertEqual(submit.error, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(submit.editsLocked, "the proposal cannot be edited while its outcome is unknown")
        XCTAssertTrue(submit.canRetry)

        // The live day and meal move on; Retry resends the retained snapshot, never a new proposal.
        let moved = try proposal(submit, day: "2026-10-17", meal: "dinner")
        XCTAssertEqual(moved.key, first.key)
        let retained = try XCTUnwrap(submit.snapshot)
        let sentRetained = await send(&submit, retained)
        let replay = try XCTUnwrap(sentRetained)
        XCTAssertEqual(replay.outcome, .SYNCED)
        XCTAssertNil(submit.snapshot)

        let sent = batches()
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent[0].key, sent[1].key, "Retry is the same key")
        XCTAssertEqual(sent[0].body, sent[1].body, "Retry is the same bytes")
        XCTAssertEqual(committed.count, 1, "one batch on the server")
        let body = try JSONDecoder().decode(FoodEntryBatch.self, from: sent[1].body)
        XCTAssertEqual(body.logged_on, "2026-10-16")
        XCTAssertEqual(body.meal, "breakfast")
        XCTAssertEqual(body.meal_photo_id, "photo-1")
        XCTAssertEqual(body.entries.map(\.name), ["Fixture porridge", "Fixture berries"])
    }

    func testARefusedBatchStaysCorrectableWithTheSameKey() async throws {
        var refuse = true
        RepoStubURLProtocol.respond { request in
            guard request.url?.path.hasSuffix("/food-entries/batch") == true else {
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            if refuse { refuse = false; return .init(status: 422, contentType: "application/json", body: #"{"detail":"Check the fixture rows"}"#) }
            return .init(status: 200, contentType: "application/json", body: #"{"id":"m","idempotent_replay":true}"#)
        }
        var submit = CreateSubmit()
        let original = try proposal(submit)
        let sentOriginal = await send(&submit, original)
        _ = try XCTUnwrap(sentOriginal)
        XCTAssertEqual(submit.phase, .FAILED)
        XCTAssertFalse(submit.editsLocked, "a definite refusal stays correctable")
        let correction = try proposal(submit, meal: "lunch")
        let sentCorrection = await send(&submit, correction)
        let corrected = try XCTUnwrap(sentCorrection)
        XCTAssertEqual(corrected.outcome, .SYNCED)
        let sent = batches()
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent[0].key, sent[1].key, "a correction after a refusal keeps the attempt's key")
        XCTAssertEqual(try JSONDecoder().decode(FoodEntryBatch.self, from: sent[1].body).meal, "lunch")
    }
}
