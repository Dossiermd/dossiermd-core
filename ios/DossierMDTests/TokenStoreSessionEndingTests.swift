import XCTest
@testable import DossierMD

// TWIN: Android data/TokenStoreSessionEndingTest.kt; requires Xcode to execute.
final class TokenStoreSessionEndingTests: XCTestCase {
    private let tokens = TokenStore()
    @MainActor private var calls = 0
    @MainActor private var reservedEnding = false

    override func setUp() async throws {
        await MainActor.run {
            tokens.clear()
            try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
            tokens.onSessionEnding = { [weak self] in
                guard let self else { return }
                if self.reservedEnding {
                    XCTAssertNil(self.tokens.accessToken())
                    XCTAssertNil(self.tokens.refreshToken())
                    let bytes = try! XCTUnwrap(KeychainStore.data("native_credentials_v1"))
                    let stored = try! StoredCredentials.decode(String(decoding: bytes, as: UTF8.self))
                    let record = try! CredentialRecord.decode(stored.payload, apiBase: Network.baseURL.absoluteString)
                    XCTAssertEqual(record.access_token, "access")
                    XCTAssertEqual(record.refresh_token, "refresh")
                } else {
                    XCTAssertEqual(self.tokens.accessToken(), "access")
                    XCTAssertEqual(self.tokens.refreshToken(), "refresh")
                }
                self.calls += 1
            }
        }
    }

    override func tearDown() async throws {
        await MainActor.run { tokens.onSessionEnding = nil; tokens.clear() }
    }

    @MainActor func testPolicyConflictAndValidationRefusalsKeepCredentialsAndVault() async throws {
        let fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        for status in [404, 409, 422] {
            RecoveryURLProtocol.route("/feature-flags", .init(status: status, body: #"{"detail":"feature not available"}"#))
            do { _ = try await fixture.repository.rawApi.featureFlags("B"); XCTFail("expected refusal") }
            catch { XCTAssertFalse(OfflinePolicy.isApiRejection(error)) }
            XCTAssertEqual(fixture.tokens.accessToken(), "access")
            XCTAssertEqual(fixture.tokens.refreshToken(), "refresh")
            XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        }
    }

    @MainActor func testLogoutClearFiresBeforeTokenMutation() {
        tokens.clear()
        XCTAssertEqual(calls, 1)
        XCTAssertNil(tokens.accessToken())
        XCTAssertNil(tokens.refreshToken())
    }

    @MainActor func testExplicitRepositoryTeardownHookDoesNotClearTokens() {
        tokens.notifySessionEnding()
        XCTAssertEqual(calls, 1)
        XCTAssertEqual(tokens.accessToken(), "access")
        XCTAssertEqual(tokens.refreshToken(), "refresh")
    }

    @MainActor func testDuressFiresTheHookButAnOrdinaryLockDoesNot() {
        tokens.setMemoryTokens("access", "refresh")
        try! tokens.enablePinLock("sealed", "duress")
        tokens.clearMemory()
        XCTAssertEqual(calls, 0)
        tokens.setMemoryTokens("access", "refresh")
        tokens.clearMemory(sessionEnding: true)
        XCTAssertEqual(calls, 1)
        XCTAssertNil(tokens.accessToken())
        XCTAssertEqual(tokens.pinSealedRefresh(), "sealed")
    }

    @MainActor func testStaleRefusalCannotFireTheHookForANewerSession() throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        try! tokens.save(TokenPair(access_token: "new-access", refresh_token: "new-refresh"))
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        XCTAssertEqual(calls, 0)
        XCTAssertEqual(tokens.accessToken(), "new-access")
    }

    @MainActor func testARotatedPairMakesTheOldRefusalStaleWithoutFiringTheHook() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let publication1 = try await tokens.saveRefreshed(owner, TokenPair(access_token: "new-access", refresh_token: "new-refresh"))

        XCTAssertTrue(publication1)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        XCTAssertEqual(calls, 0)
        XCTAssertEqual(tokens.accessToken(), "new-access")
    }

    @MainActor func testADeferredCredentialChangeRefusalFiresOnlyWhenApplied() throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        XCTAssertEqual(calls, 0)
        XCTAssertEqual(tokens.accessToken(), "access")
        reservedEnding = true
        tokens.endCredentialChange(owner, published: false)
        XCTAssertEqual(calls, 1)
        XCTAssertNil(tokens.accessToken())
    }

    @MainActor func testAPublishedCredentialChangeDiscardsTheDeferredHook() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        let publication2 = try await tokens.publishCredentialPair(before: owner, pair: TokenPair(access_token: "new-access", refresh_token: "new-refresh"))

        XCTAssertTrue(publication2)
        tokens.endCredentialChange(owner, published: true)
        XCTAssertEqual(calls, 0)
        XCTAssertEqual(tokens.accessToken(), "new-access")
    }

    @MainActor func testCurrentRejectionRetiresLateAddsAfterSynchronousOldTokenHook() async throws {
        let f = ReminderPollFixture(stage: .add)
        addTeardownBlock { await f.close() }
        var endings = 0
        f.tokens.onSessionEnding = {
            // The reserved ending already withholds the tokens; the stored record is not removed yet.
            XCTAssertNil(f.tokens.accessToken())
            XCTAssertNil(f.tokens.refreshToken())
            XCTAssertNotNil(KeychainStore.data("native_credentials_v1"))
            endings += 1
        }
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let owner = try XCTUnwrap(f.tokens.refreshOwner())
        XCTAssertTrue(f.tokens.rejectRefresh(owner, .revoked))
        XCTAssertEqual(endings, 1)
        let retirement = try XCTUnwrap(f.publication.currentRetirement)
        XCTAssertFalse(retirement.isFinished)
        XCTAssertNil(f.publication.capture())
        f.release()
        await retirement.finish()
        await work.value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }
}
