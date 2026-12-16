import XCTest
@testable import DossierMD

/// Twins: Android ui/TargetPolicyExecutionTest and web photo/integration/import regression suites.
@MainActor
final class TargetPolicyExecutionTests: XCTestCase {
    func testPhotoNeedsBothFamilyPolicyAndProvider() throws {
        let provider = try JSONDecoder().decode(FoodEstimateStatusOut.self, from: Data(#"{"photo":true}"#.utf8))
        XCTAssertFalse(photoEstimateAvailable(false, provider))
        XCTAssertFalse(photoEstimateAvailable(true, nil))
        XCTAssertTrue(photoEstimateAvailable(true, provider))
    }

    func testPolicyRefusalRetainsSessionAndVaultWithoutReplay() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        fixture.vault.setActiveScope("user-1", "family-1")
        fixture.vault.write("user-1", "family-1", VaultDatasets.SLEEP_ENTRIES, "saved-history")
        RecoveryURLProtocol.route("/food-estimate", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        let generation = fixture.repository.tokens.displayGeneration()
        do {
            _ = try await fixture.repository.rawApi.estimateFood("family-1", FoodEstimateRequest(
                member_id: "member", description: nil, meal_photo_id: "plate-B"))
            XCTFail("Expected a policy refusal")
        } catch {
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            XCTAssertEqual(friendlyWriteError(error, "failed"), POLICY_DENIED_MESSAGE)
            XCTAssertEqual(estimateErrorMessage(error), POLICY_DENIED_MESSAGE)
        }
        XCTAssertEqual(fixture.repository.tokens.displayGeneration(), generation)
        XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.SLEEP_ENTRIES)?.json, "saved-history")
        XCTAssertEqual(RecoveryURLProtocol.count("/food-estimate"), 1)
        RecoveryURLProtocol.route("/food-estimate", .init(body: #"{"items":[],"ai_disclosure":""}"#))
        let retry = try await fixture.repository.rawApi.estimateFood("family-1", FoodEstimateRequest(
            member_id: "member", description: "eggs", meal_photo_id: nil))
        XCTAssertTrue(retry.items.isEmpty)
        XCTAssertEqual(RecoveryURLProtocol.count("/food-estimate"), 2)
    }

    func testPausedConnectionHasExplicitRetryAndFixedCopy() throws {
        let row = try JSONDecoder().decode(IntegrationOut.self, from: Data(#"{"id":"i","provider":"polar","member_id":"m","status":"disabled","last_error":"policy_denied","reading_count":0}"#.utf8))
        XCTAssertEqual(integrationStatus(row).label, "Paused")
        XCTAssertTrue(integrationStatus(row).canSync)
        XCTAssertEqual(integrationSyncMessage(row), POLICY_DENIED_MESSAGE)
        XCTAssertEqual(policyDeniedMessage("policy_denied"), POLICY_DENIED_MESSAGE)
        XCTAssertNil(policyDeniedMessage("unrelated failure"))
        let refusal = ApiError.http(status: 404, body: #"{"detail":"feature not available"}"#,
                                    contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(passwordWriteFailure(refusal, SCHEDULE_CREATE_FAILED), POLICY_DENIED_MESSAGE)
    }

    func testVoiceTextCarriesFamilyAndPolicy404KeepsSession() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/voice-intent", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        let generation = fixture.repository.tokens.displayGeneration()
        do {
            _ = try await fixture.repository.rawApi.voiceIntent("B", VoiceIntentRequest(text: "water", member_id: nil, tz: nil))
            XCTFail("Expected a policy refusal")
        } catch {
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            XCTAssertEqual(friendlyWriteError(error, "failed"), POLICY_DENIED_MESSAGE)
        }
        XCTAssertEqual(fixture.repository.tokens.displayGeneration(), generation)
        XCTAssertEqual(RecoveryURLProtocol.count("/voice-intent"), 1)
        XCTAssertTrue(try XCTUnwrap(RecoveryURLProtocol.requests().first?.url).path.hasSuffix("/families/B/voice-intent"))
    }

    func testUsageFollowsSelectedFamily() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        let me = RecoveryURLProtocol.me("Policy account").replacingOccurrences(of: #""role":"owner"}]"#,
            with: #""role":"owner"},{"id":"B","name":"B","is_personal":false,"role":"member"}]"#)
        RecoveryURLProtocol.route("/me", .init(body: me))
        RecoveryURLProtocol.route("/members", .init(body: "[]"))
        RecoveryURLProtocol.route("/feature-flags", .init(body: "{}"))
        RecoveryURLProtocol.route("/usage", .init(body: #"{"archive_import_enabled":true}"#),
                                  .init(body: #"{"archive_import_enabled":false}"#))
        let a = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "family-1")
        let b = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
        XCTAssertTrue(a.usage?.archive_import_enabled == true)
        XCTAssertFalse(b.usage?.archive_import_enabled == true)
        XCTAssertEqual(b.activeFamilyId, "B")
        let requests = RecoveryURLProtocol.requests().filter { $0.url?.path.hasSuffix("/usage") == true }
        XCTAssertEqual(requests.count, 2)
        XCTAssertTrue(requests[0].url!.path.hasSuffix("/families/family-1/usage"))
        XCTAssertTrue(requests[1].url!.path.hasSuffix("/families/B/usage"))
    }
}
