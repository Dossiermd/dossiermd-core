import XCTest
@testable import DossierMD

// Same four server states as web DataExportPage.test.tsx ↔ Android DataExportCopyTest.
// DataExportPlanControlsTests passes each fixture into the actual SwiftUI screen/session.
func portabilityUsageStates() throws -> [UsageOut] {
    let base = try JSONDecoder().decode(UsageOut.self, from: Data(#"{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":1000000,"preferred_taxonomy":"icd10","billing_enabled":false,"archive_import_enabled":false,"plan":"free","plan_status":"none","plan_summary":{"mode":"early_access","display_name":"Free during early access","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":false}}"#.utf8))
    var free = base; free.billing_enabled = true; free.plan_summary?.mode = "billing"; free.plan_summary?.display_name = "Free plan"
    var family = free; family.plan = "family"; family.plan_status = "active"; family.plan_summary?.display_name = "Family plan"; family.plan_summary?.manage_available = true
    var downgraded = free; downgraded.plan_status = "canceled"; downgraded.member_seats = 0; downgraded.user_seats = 0; downgraded.storage_quota_bytes = 0; downgraded.plan_summary?.upgrade_available = true
    return [base, free, family, downgraded]
}

@MainActor final class DataExportCopyTests: XCTestCase {
    func testActionAndRecoveryCopyMatchesTheOtherClients() {
        XCTAssertEqual(DataPortabilityCopy.archiveAction, "Download my archive")
        XCTAssertEqual(DataPortabilityCopy.backupAction, "Download encrypted backup")
        XCTAssertEqual(DataPortabilityCopy.recovery, "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.")
        XCTAssertTrue(DataPortabilityCopy.restoreRecovery.contains("You cannot upload a backup to restore it yourself."))
        XCTAssertEqual(DataPortabilityCopy.json, "JSON includes people, relationships, medical records and document metadata, without original file bytes.")
        XCTAssertEqual(DataPortabilityCopy.fhir, "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.")
    }
    /// Same words as web DataExportPage.test.tsx ↔ Android FileSavePathsTest.
    func testTheUnlockPageShipsInTheApp() throws {
        XCTAssertEqual(DataPortabilityCopy.unlockAction, "Save the unlock page")
        XCTAssertEqual(DataPortabilityCopy.archiveReady(isProtected: true), "Archive ready — choose where to save or share it. It needs the unlock page to open, so save that page too.")
        XCTAssertEqual(DataPortabilityCopy.archiveReady(isProtected: false), "Archive ready — choose where to save or share it.")
        let page = try XCTUnwrap(Bundle.main.url(forResource: "dossiermd-unlock", withExtension: "html"))
        XCTAssertTrue(try String(contentsOf: page, encoding: .utf8).contains("<title>Unlock a DossierMD archive</title>"))
    }
    func testAllPlanStatesKeepTheSameCapturedActionsAndCancellation() async throws {
        for usage in try portabilityUsageStates() {
            XCTAssertFalse(usage.archive_import_enabled)
            let owner = RecentAuthOwner(user_id: "u", family_id: "f", server_origin: "s", session_generation: 1)
            let actions: [RecentAuthAction] = [.archive("f", "captured-passphrase", []), .backup("f"), .prepare("f", "archive"), .prepare("f", "backup"), .job("f", "ready-archive"), .job("f", "ready-backup")]
            for action in actions {
                let cancelled = RecentAuthController(getOwner: { owner }, now: { 0 }, requestProof: { _ in nil })
                do { try await cancelled.run(action) { _, _, _ in XCTFail("Cancelled action released data") }; XCTFail() } catch is RecentAuthCancelled {}
                var calls = 0
                let confirmed = RecentAuthController(getOwner: { owner }, now: { 0 }, requestProof: { _ in RecentAuthReceipt(token: "receipt", expires_at: 300, owner: owner) })
                try await confirmed.run(action) { token, captured, valid in
                    XCTAssertEqual(token, "receipt"); XCTAssertEqual(captured.familyId, "f");
                    switch (action, captured) {
                    case let (.archive(_, pass, members), .archive(_, gotPass, gotMembers)): XCTAssertEqual(pass, gotPass); XCTAssertEqual(members, gotMembers)
                    case (.backup(_), .backup(_)): break
                    case let (.prepare(_, kind), .prepare(_, gotKind)): XCTAssertEqual(kind, gotKind)
                    case let (.job(_, id), .job(_, gotId)): XCTAssertEqual(id, gotId)
                    default: XCTFail("Action changed")
                    }
                    XCTAssertTrue(valid()); calls += 1
                }
                XCTAssertEqual(calls, 1)
            }
        }
    }
}
