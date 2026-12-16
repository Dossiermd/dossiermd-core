import CryptoKit
import XCTest
@testable import DossierMD

/// Twins: Android ui/PrivateCreationTest and web components/PrivateCreation.test.tsx.
/// Server omission policy: tests/test_intake.py and test_private_creation_pg.py.
@MainActor
final class PrivateCreationTests: XCTestCase {
    func testCreateBodiesOmitUnchosenPrivacy() throws {
        let bodies = [
            AnyEncodableForPrivateCreation(RecordCreate(member_id: "mem-1", record_type: "condition", title: "Synthetic condition")),
            AnyEncodableForPrivateCreation(SupplementCreate(member_id: "mem-1", name: "Synthetic medication")),
            AnyEncodableForPrivateCreation(LabPanelCreate(member_id: "mem-1", panel_type: "custom", panel_name: "Synthetic panel", collected_on: "2026-10-21")),
            AnyEncodableForPrivateCreation(TreatmentCycleCreate(member_id: "mem-1", regimen: "Synthetic treatment", started_on: "2026-10-21", cycle_length_days: 21)),
            AnyEncodableForPrivateCreation(CycleLogCreate(member_id: "mem-1", logged_on: "2026-10-21")),
        ]
        for body in bodies {
            let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
            XCTAssertNil(json["exclude_from_processing"])
        }
    }

    func testCreateBodiesKeepBothDeliberatePrivacyChoices() throws {
        for privacy in [false, true] {
            let bodies = [
                AnyEncodableForPrivateCreation(RecordCreate(member_id: "mem-1", record_type: "condition", title: "Synthetic condition", exclude_from_processing: privacy)),
                AnyEncodableForPrivateCreation(SupplementCreate(member_id: "mem-1", name: "Synthetic medication", exclude_from_processing: privacy)),
                AnyEncodableForPrivateCreation(LabPanelCreate(member_id: "mem-1", panel_type: "custom", panel_name: "Synthetic panel", collected_on: "2026-10-21", exclude_from_processing: privacy)),
                AnyEncodableForPrivateCreation(TreatmentCycleCreate(member_id: "mem-1", regimen: "Synthetic treatment", started_on: "2026-10-21", cycle_length_days: 21, exclude_from_processing: privacy)),
                AnyEncodableForPrivateCreation(CycleLogCreate(member_id: "mem-1", logged_on: "2026-10-21", exclude_from_processing: privacy)),
            ]
            for body in bodies {
                let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
                XCTAssertEqual(json["exclude_from_processing"] as? Bool, privacy)
            }
        }
    }

    func testGeneticCreationRetainsItsStrongerPrivateDefaultAndExplicitOptIn() throws {
        var body = GeneticVariantCreate(member_id: "mem-1", gene: "BRCA1")
        var json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        XCTAssertEqual(json["exclude_from_processing"] as? Bool, true)
        body.exclude_from_processing = false
        json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        XCTAssertEqual(json["exclude_from_processing"] as? Bool, false)
    }

    func testVoiceAndIntakeJSONRefusalsPreserveVaultCredentialsAndQueue() async throws {
        for status in [404, 409, 422] {
            for operation in ["voice", "local", "pending"] {
                RecoveryURLProtocol.reset()
                OfflineState.shared.markOnline()
                let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
                let key = SymmetricKey(size: .bits256)
                let tokens = TokenStore()
                tokens.clear()
                try tokens.save(TokenPair(access_token: "valid-access", refresh_token: "valid-refresh"))
                let vault = OfflineVault(baseDir: directory) { key }
                vault.setActiveScope("user-1", "family-1")
                vault.write("user-1", "family-1", VaultDatasets.SLEEP_ENTRIES, "saved-history")
                let queued = OfflineQueue.PendingWrite(idempotencyKey: "unrelated-key", kind: "measurement", familyId: "family-1", pathSuffix: "measurements", bodyJson: #"{"member_id":"mem-1","metric_type":"weight","value":70}"#, capturedAtEpochMs: 1_792_584_000_000)
                try await vault.queue("user-1").enqueue(queued)
                let beforeQueue = await vault.queue("user-1").snapshot()
                let generation = tokens.displayGeneration()
                let session = RecoveryURLProtocol.session()
                let repo = DossierMDRepository(api: OfflineFallbackApi(tokens: tokens, session: session, vault: vault), rawApi: ApiService(tokens: tokens, session: session), tokens: tokens, vault: vault)
                defer { tokens.clear(); try? FileManager.default.removeItem(at: directory); RecoveryURLProtocol.reset(); OfflineState.shared.markOnline() }
                let suffix = operation == "voice" ? "/voice-intent/apply" : operation == "local" ? "/members/mem-1/intake-submissions" : "/intake-submissions/sub-1/apply"
                RecoveryURLProtocol.route(suffix, .init(status: status, contentType: "application/json", body: #"{"detail":"This submission needs review."}"#))
                let answers = try JSONDecoder().decode(IntakeAnswers.self, from: Data(#"{"conditions":[{"label":"Synthetic capture"}]}"#.utf8))
                let draft = VoiceApplyRequest(kind: "supplement", member_id: "mem-1", supplement_name: "Synthetic capture")
                do {
                    try await boundedFormWrite {
                        if operation == "voice" { _ = try await repo.api.voiceIntentApply("family-1", idempotencyKey: "voice-key", draft) }
                        else if operation == "local" { _ = try await repo.submitIntake("family-1", "mem-1", answers, idempotencyKey: "intake-key") }
                        else { _ = try await repo.applyIntakeSubmission("family-1", "sub-1") }
                    }
                    XCTFail("A refused creation must not be reported as applied")
                } catch {
                    XCTAssertEqual((error as? ApiError)?.status, status)
                    XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
                }
                XCTAssertEqual(draft.supplement_name, "Synthetic capture")
                XCTAssertEqual(draft.member_id, "mem-1")
                let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
                let reopened = OfflineVault(baseDir: directory) { key }
                let afterQueue = await reopened.queue("user-1").snapshot()
                XCTAssertEqual(try encoder.encode(afterQueue), try encoder.encode(beforeQueue))
                XCTAssertEqual(reopened.read("user-1", "family-1", VaultDatasets.SLEEP_ENTRIES)?.json, "saved-history")
                XCTAssertEqual(tokens.accessToken(), "valid-access"); XCTAssertEqual(tokens.refreshToken(), "valid-refresh")
                XCTAssertEqual(tokens.displayGeneration(), generation)
                XCTAssertEqual(reopened.activeScope()?.family, "family-1")
                XCTAssertNil(reopened.heldUser())
                let requests = RecoveryURLProtocol.requests()
                XCTAssertEqual(requests.count, 1)
                XCTAssertFalse(requests.contains { $0.url!.path.contains("auth/refresh") })
                if operation != "pending" {
                    let body = try encoder.encode(operation == "voice" ? AnyEncodableForPrivateCreation(draft) : AnyEncodableForPrivateCreation(IntakeSubmissionCreate(answers: answers)))
                    XCTAssertFalse(String(decoding: body, as: UTF8.self).contains("exclude_from_processing"))
                }
            }
        }
        XCTAssertEqual(VoiceLabels.PRIVATE_CREATION, "New items follow this family's privacy setting.")
    }
}

private struct AnyEncodableForPrivateCreation: Encodable {
    let encodeValue: (Encoder) throws -> Void
    init<T: Encodable>(_ value: T) { encodeValue = value.encode }
    func encode(to encoder: Encoder) throws { try encodeValue(encoder) }
}
