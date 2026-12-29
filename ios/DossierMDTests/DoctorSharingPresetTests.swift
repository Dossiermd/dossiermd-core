import XCTest
@testable import DossierMD

/// The doctor-sharing presets and copy. TWIN: Android ui/DoctorSharingPresetTest.kt (same
/// vectors) ↔ web lib/doctorSharing.ts; copy pinned by tests/fixtures/doctor_sharing_v1.json.
final class DoctorSharingPresetTests: XCTestCase {
    func testDocumentPresetPreservesItsExactScope() {
        let documents = documentDoctorSharingPreset(memberId: "mem-1", conditionIds: ["condition-b", "condition-a"])
        XCTAssertEqual(DoctorSharingPreset(memberId: "mem-1", sections: ["documents"],
            conditionIds: ["condition-a", "condition-b"], windowDays: nil), documents)
    }

    func testAnUnfilteredDocumentShareIsStillDocumentsOnly() {
        XCTAssertEqual(DoctorSharingPreset(memberId: "mem-1", sections: ["documents"], conditionIds: [], windowDays: nil),
            documentDoctorSharingPreset(memberId: "mem-1", conditionIds: []))
    }

    func testCopyAndAccessKindsMatchTheFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "doctor_sharing_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let copy = try XCTUnwrap(fixture["copy"] as? [String: String])
        let declared: [String: String] = [
            "ENTRY": DoctorSharingCopy.ENTRY, "STEP_PERSON": DoctorSharingCopy.STEP_PERSON,
            "STEP_SECTIONS": DoctorSharingCopy.STEP_SECTIONS, "STEP_REVIEW": DoctorSharingCopy.STEP_REVIEW,
            "STEP_SHARE": DoctorSharingCopy.STEP_SHARE, "PERSON_LABEL": DoctorSharingCopy.PERSON_LABEL,
            "PERSON_PLACEHOLDER": DoctorSharingCopy.PERSON_PLACEHOLDER, "PERSON_REQUIRED": DoctorSharingCopy.PERSON_REQUIRED,
            "NO_PERSON": DoctorSharingCopy.NO_PERSON, "CONTINUE": DoctorSharingCopy.CONTINUE, "BACK": DoctorSharingCopy.BACK,
            "CONTINUE_TO_DELIVERY": DoctorSharingCopy.CONTINUE_TO_DELIVERY, "DELIVERY_HEADING": DoctorSharingCopy.DELIVERY_HEADING,
            "DELIVERY_LINK": DoctorSharingCopy.DELIVERY_LINK, "DELIVERY_PRINT": DoctorSharingCopy.DELIVERY_PRINT,
            "CREATE_LINK": DoctorSharingCopy.CREATE_LINK,
            "PRINT_ACTION": DoctorSharingCopy.PRINT_ACTION,
            "SUMMARY_HEADING": DoctorSharingCopy.SUMMARY_HEADING,
            "SUMMARY_PERSON": DoctorSharingCopy.SUMMARY_PERSON, "SUMMARY_EXPIRES": DoctorSharingCopy.SUMMARY_EXPIRES,
            "SUMMARY_PROTECTION": DoctorSharingCopy.SUMMARY_PROTECTION, "PROTECTION_PASSWORD": DoctorSharingCopy.PROTECTION_PASSWORD,
            "PROTECTION_NONE": DoctorSharingCopy.PROTECTION_NONE, "PRINT_SCOPE_UNSUPPORTED": DoctorSharingCopy.PRINT_SCOPE_UNSUPPORTED,
            "INVENTORY_HEADING": DoctorSharingCopy.INVENTORY_HEADING,
            "MISSING_PICK": DoctorSharingCopy.MISSING_PICK, "CLEAR_MISSING_PICK": DoctorSharingCopy.CLEAR_MISSING_PICK,
            "MINT_UNCONFIRMED": DoctorSharingCopy.MINT_UNCONFIRMED, "REFRESH_LINKS": DoctorSharingCopy.REFRESH_LINKS,
        ]
        XCTAssertEqual(copy, declared)
        let kinds = try XCTUnwrap(fixture["access_kinds"] as? [[String: String]])
        XCTAssertEqual(kinds.map { AccessKind(key: $0["key"]!, label: $0["label"]!, copy: $0["copy"]!) }, ACCESS_KINDS)
    }

    func testTheFlowOwnerChangesWithFamilyRoleSessionAndPreset() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(
            #"{"id":"user-1","email":"a@example.test","display_name":"A","units":[]}"#.utf8))
        let base = Session(me: me, activeFamilyId: "family-1", selfMemberId: "mem-1", role: "owner", flagResolution: .resolved)
        let preset = documentDoctorSharingPreset(memberId: "mem-1", conditionIds: ["c"])
        let owner = doctorFlowOwner(base, preset)
        XCTAssertNotEqual(owner, doctorFlowOwner(Session(me: me, activeFamilyId: "family-2", selfMemberId: "mem-1", role: "owner", flagResolution: .resolved), preset))
        XCTAssertNotEqual(owner, doctorFlowOwner(Session(me: me, activeFamilyId: "family-1", selfMemberId: "mem-1", role: "viewer", flagResolution: .resolved), preset))
        var nextEpoch = base
        nextEpoch.sessionEpoch += 1
        XCTAssertNotEqual(owner, doctorFlowOwner(nextEpoch, preset))
        XCTAssertNotEqual(owner, doctorFlowOwner(base, nil))
        XCTAssertNotEqual(doctorFlowOwner(base, DoctorSharingPreset(memberId: "mem-1", sections: nil, windowDays: nil)),
                          doctorFlowOwner(base, DoctorSharingPreset(memberId: "mem-1", sections: [], windowDays: nil)))
    }

    /// Review: the mint has no Idempotency-Key replay, so an answer that may have minted
    /// latches the final action off. TWIN: Android DoctorSharingPresetTest.anUnconfirmedMintLatchesTheFinalAction.
    func testUnconfirmedMintLatchesTheFinalAction() {
        let json = "application/json"
        XCTAssertTrue(mintOutcomeUnconfirmed(URLError(.notConnectedToInternet)))
        XCTAssertTrue(mintOutcomeUnconfirmed(URLError(.timedOut)))
        XCTAssertTrue(mintOutcomeUnconfirmed(CancellationError()))
        XCTAssertTrue(mintOutcomeUnconfirmed(ApiError.http(status: 502, body: #"{"detail":"x"}"#, contentType: json)))
        XCTAssertTrue(mintOutcomeUnconfirmed(ApiError.http(status: 500, body: #"{"detail":"x"}"#, contentType: json)))
        XCTAssertTrue(mintOutcomeUnconfirmed(ApiError.http(status: 403, body: "<html>gateway</html>", contentType: "text/html")))
        XCTAssertFalse(mintOutcomeUnconfirmed(ApiError.http(status: 422, body: #"{"detail":"x"}"#, contentType: json)))
        XCTAssertFalse(mintOutcomeUnconfirmed(ApiError.http(status: 409, body: #"{"detail":"x"}"#, contentType: json)))
        // A cancelled or failed sharing step-up sent nothing — never latched.
        XCTAssertFalse(mintOutcomeUnconfirmed(LocalWriteRefusal(message: "Sharing cancelled.")))
        func ready(_ unconfirmed: Bool, _ delivery: DoctorDelivery) -> Bool {
            doctorFinalEnabled(finishable: true, delivery: delivery, busy: false, retryReady: true,
                               created: false, canRetry: true, mintUnconfirmed: unconfirmed)
        }
        XCTAssertTrue(ready(false, .link))
        XCTAssertFalse(ready(true, .link))
        XCTAssertFalse(ready(false, .print))
        XCTAssertFalse(doctorFinalEnabled(finishable: NATIVE_RENDERER_COMPLETE, delivery: .link, busy: false,
                                          retryReady: true, created: false, canRetry: true, mintUnconfirmed: false))
    }
}
