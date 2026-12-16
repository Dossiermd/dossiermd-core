import XCTest
@testable import DossierMD

// TWIN: web/src/lib/quotaMessages.test.ts ↔ Android ui/QuotaMessagesTest.kt +
// data/QuotaRefusalSessionTest.kt; literals are tests/fixtures/quota_messages_v1.json.
final class QuotaMessagesTests: XCTestCase {
    @MainActor private var endings = 0

    private func coded(_ status: Int, _ code: String, contentType: String = "application/json",
                       retryAfter: Double? = nil) -> ApiError {
        .http(status: status, body: #"{"detail":{"code":"\#(code)","message":"server copy"}}"#,
              contentType: contentType, requestId: nil, retryAfterSeconds: retryAfter)
    }

    func testEveryExactMessageIsPinnedVerbatim() {
        let refusals: [(Int, String, String)] = [
            (409, "member_limit_reached", "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."),
            (409, "user_limit_reached", "This family has reached its login limit. Ask your operator to raise the limit."),
            (413, "storage_limit_reached", "This family has reached its storage limit. Free up space or ask your operator to raise the limit."),
            (409, "family_already_exists", "This account already belongs to a family. To join or manage a different household, use a separate login."),
            (429, "person_creation_limit", "You have reached today's limit of 20 new people."),
        ]
        XCTAssertEqual(refusals.map { $0.2 }, [MEMBER_LIMIT_MESSAGE, USER_LIMIT_MESSAGE, STORAGE_LIMIT_MESSAGE,
                                              FAMILY_ALREADY_EXISTS_MESSAGE, PERSON_CREATION_LIMIT_MESSAGE])
        for (status, code, message) in refusals { XCTAssertEqual(quotaMessage(status, code), message) }
    }

    func testAWrongStatusAnUnknownCodeOrNoCodeIsNotAQuotaRefusal() {
        let negatives: [(Int, String?)] = [
            (403, "member_limit_reached"), (413, "member_limit_reached"), (409, "storage_limit_reached"),
            (403, "user_limit_reached"), (400, "family_already_exists"), (409, "person_creation_limit"),
            (503, "storage_verification_pending"), (409, "private_source"), (403, "read_only"), (403, nil),
            (409, nil), (429, nil), (429, "rate_limited"), (409, "MEMBER_LIMIT_REACHED"), (409, " member_limit_reached"),
        ]
        for (status, code) in negatives { XCTAssertNil(quotaMessage(status, code), "\(status) \(code ?? "nil")") }
    }

    func testTheDailyPersonLimitCarriesTheServersOwnWait() {
        let now = 1_767_225_600.0
        let waits: [(String, String)] = [
            ("45", "You have reached today's limit of 20 new people. Try again in 45 seconds."),
            ("3600", "You have reached today's limit of 20 new people. Try again in 60 minutes."),
            ("86400", "You have reached today's limit of 20 new people. Try again in 1440 minutes."),
        ]
        for (header, text) in waits {
            XCTAssertEqual(quotaRefusalText(429, "person_creation_limit", parseAuthRetry(header, nil, now), "unused"), text)
        }
        XCTAssertEqual(quotaRefusalText(409, "member_limit_reached", parseAuthRetry("3600", nil, now), "x"), MEMBER_LIMIT_MESSAGE)
        XCTAssertEqual(quotaRefusalText(429, "person_creation_limit", nil, "x"), PERSON_CREATION_LIMIT_MESSAGE)
    }

    func testOnlyDossierMDsOwnJsonAnswerIsAQuotaRefusal() {
        XCTAssertEqual(quotaRefusalOf(coded(409, "member_limit_reached")), MEMBER_LIMIT_MESSAGE)
        XCTAssertNil(quotaRefusalOf(coded(409, "member_limit_reached", contentType: "text/html")))
        XCTAssertNil(quotaRefusalOf(coded(403, "member_limit_reached")))
        XCTAssertNil(quotaRefusalOf(URLError(.timedOut)))
    }

    func testTheCanonicalWriteErrorShowsTheFixedCopy() {
        XCTAssertEqual(friendlyWriteError(coded(409, "member_limit_reached"), "fallback"), MEMBER_LIMIT_MESSAGE)
        XCTAssertEqual(friendlyWriteError(coded(413, "storage_limit_reached"), "fallback"), STORAGE_LIMIT_MESSAGE)
        XCTAssertEqual(friendlyWriteError(coded(409, "family_already_exists"), "fallback"), FAMILY_ALREADY_EXISTS_MESSAGE)
        XCTAssertEqual(friendlyWriteError(coded(429, "person_creation_limit", retryAfter: 3600), "fallback"),
                       "\(PERSON_CREATION_LIMIT_MESSAGE) Try again in 60 minutes.")
        XCTAssertEqual(friendlyWriteError(coded(409, "storage_limit_reached"), "fallback"), "server copy")
        XCTAssertEqual(claimPermissionError(coded(409, "user_limit_reached")), USER_LIMIT_MESSAGE)
        XCTAssertEqual(peopleLimitRefusal(coded(409, "member_limit_reached"), billing: true)?.message, PEOPLE_LIMIT_COPY)
        XCTAssertNil(peopleLimitRefusal(coded(403, "member_limit_reached"), billing: true))
    }

    func testAQuotaConflictIsNotASpentKey() {
        var submit = CreateSubmit()
        let snapshot = WriteSnapshot(owner: .init(epoch: nil, userId: "u", familyId: "f", subjectId: "", endpoint: "members"),
                                     bodyJson: "{}", key: submit.key, capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000))
        XCTAssertNotNil(submit.begin(snapshot: snapshot))
        submit.end(outcome: nil, error: coded(409, "member_limit_reached"))
        XCTAssertEqual(submit.phase, .FAILED)
        XCTAssertEqual(submit.error, MEMBER_LIMIT_MESSAGE)
        XCTAssertFalse(submit.editsLocked, "nothing was stored: the typed values stay editable")
        XCTAssertEqual(submit.key, snapshot.key)
    }

    @MainActor func testARecordedDailyLimitKeepsItsSentenceBeforeTheWait() {
        let state = AuthRetryState()
        let now = 1_767_225_600.0
        state.record("save", coded(429, "person_creation_limit", retryAfter: 120), now: now)
        XCTAssertEqual(state.message("save", now: now), "\(PERSON_CREATION_LIMIT_MESSAGE) Try again in 2 minutes.")
    }

    // Session safety: capacity refusals leave tokens, the vault scope, a stored dataset and an
    // unrelated queued write untouched, through the real repository transport.
    @MainActor func testQuotaRefusalsKeepTheSessionVaultAndQueue() async throws {
        let fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        try fixture.vault.queue("user-1").enqueueNow(.init(idempotencyKey: "quota-unrelated", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        defer { fixture.tokens.onSessionEnding = nil; fixture.tearDown(); RecoveryURLProtocol.reset() }
        endings = 0
        fixture.tokens.onSessionEnding = { [weak self] in self?.endings += 1 }
        let queued = await fixture.vault.queue("user-1").snapshot()
        for (status, code) in [(409, "member_limit_reached"), (409, "user_limit_reached"), (409, "family_already_exists"),
                               (413, "storage_limit_reached"), (429, "person_creation_limit")] {
            RecoveryURLProtocol.route("/families/family-1/members", .init(
                status: status, body: #"{"detail":{"code":"\#(code)","message":"server copy"}}"#,
                headers: status == 429 ? ["Retry-After": "3600"] : [:]))
            do {
                _ = try await fixture.repository.rawApi.createMember("family-1", idempotencyKey: "quota-key-0001",
                                                                     bodyJson: #"{"display_name":"Rose"}"#)
                XCTFail("expected a refusal")
            } catch {
                XCTAssertFalse(OfflinePolicy.isApiRejection(error))
                XCTAssertFalse(OfflinePolicy.isUnreachable(error))
                XCTAssertEqual(quotaRefusalOf(error), quotaMessage(status, code))
            }
            XCTAssertEqual(fixture.tokens.accessToken(), "access")
            XCTAssertEqual(fixture.tokens.refreshToken(), "refresh")
            XCTAssertEqual(endings, 0)
            XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
            XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
            XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
            let after = await fixture.vault.queue("user-1").snapshot()
            XCTAssertEqual(after.map(\.idempotencyKey), queued.map(\.idempotencyKey))
        }
    }
}
