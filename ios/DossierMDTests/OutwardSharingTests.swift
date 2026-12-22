import XCTest
@testable import DossierMD

// TWIN: Android `ui/OutwardSharingTest.kt` ↔ web `web/src/lib/outwardSharing.test.ts`. Reads the
// `copy` block of `tests/fixtures/outward_sharing_v1.json` byte for byte.
final class OutwardSharingTests: XCTestCase {
    private func copyBlock() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: OutwardSharingTests.self).url(forResource: "outward_sharing_v1", withExtension: "json"))
        let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return try XCTUnwrap(raw["copy"] as? [String: Any])
    }

    func testEveryCopyStringMatchesTheFixture() throws {
        let copy = try copyBlock()
        XCTAssertEqual(Set(OutwardSharingCopy.ALL.map(\.0)), Set(copy.keys).subtracting(["server_key_prompt"]))
        for (key, value) in OutwardSharingCopy.ALL {
            XCTAssertEqual(copy[key] as? String, value, key)
        }
    }

    /// The safety-code and review copy, byte for byte, with their placeholders filled.
    func testTheSafetyCodeAndReviewCopy() throws {
        let copy = try copyBlock()
        for key in ["SAFETY_CODE_LABEL", "SAFETY_CODE_OWN_HINT", "SAFETY_CODE_CONTACT_HINT", "EMERGENCY_REVIEW_REQUIRED",
                    "EMERGENCY_REVIEW_ACTION", "EMERGENCY_SETTINGS_MISMATCH"] {
            XCTAssertEqual(OutwardSharingCopy.ALL.first { $0.0 == key }?.1, copy[key] as? String, key)
        }
        XCTAssertEqual(OutwardSharingCopy.safetyCodeContactHint("The Lees"),
                       "The Lees's safety code. Ask them to read you theirs. If it doesn't match, don't save.")
        XCTAssertEqual(OutwardSharingCopy.emergencyReviewRequired("Alex"),
                       "Emergency access for Alex needs your review before a copy can be prepared.")
        XCTAssertEqual(OutwardSharingCopy.EMERGENCY_REVIEW_ACTION, "Review")
    }

    @MainActor func testTheServerKeyPromptMatchesTheFixture() throws {
        let prompt = try XCTUnwrap(try copyBlock()["server_key_prompt"] as? [String: String])
        XCTAssertEqual(ServerKeyPromptCopy.TITLE, prompt["title"])
        XCTAssertEqual(ServerKeyPromptCopy.FIRST_USE, prompt["first_use"])
        XCTAssertEqual(ServerKeyPromptCopy.RECOVERY_KEY_ADDED, prompt["recovery_key_added"])
        XCTAssertEqual(
            ServerKeyPromptCopy.body(.recoveryKeyAdded, origin: "https://h.example"),
            prompt["recovery_key_added"]?.replacingOccurrences(of: "{origin}", with: "https://h.example")
        )
        XCTAssertTrue(MainViewModel.serverKeyPromptMessage(origin: "https://h.example", fingerprint: "AB", reason: .recoveryKeyAdded)
            .hasPrefix("https://h.example has added a recovery key since you last confirmed"))
    }

    func testTheOwnerEmergencyLineIsNoneStaleOrAsOf() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let date: (Date) -> String = { _ in "D" }, dateTime: (Date) -> String = { _ in "DT" }
        XCTAssertEqual(OutwardSharingCopy.ownerEmergencyLine(asOf: nil, now: now, formatDate: date, formatDateTime: dateTime),
                       OutwardSharingCopy.EMERGENCY_NONE_OWNER)
        XCTAssertEqual(OutwardSharingCopy.ownerEmergencyLine(asOf: now.addingTimeInterval(-3600), now: now,
                                                             formatDate: date, formatDateTime: dateTime), "As of DT")
        XCTAssertEqual(OutwardSharingCopy.ownerEmergencyLine(asOf: now.addingTimeInterval(-8 * 86400), now: now,
                                                             formatDate: date, formatDateTime: dateTime),
                       "Your emergency copy was last updated D.")
    }

    func testScheduleStatusLines() {
        XCTAssertEqual(OutwardSharingCopy.scheduleStatusLine(lastStatus: "not_prepared", recipient: "a@b.test"),
                       "Your scheduled report to a@b.test wasn't sent. Open DossierMD on a signed-in device to prepare it.")
        XCTAssertEqual(OutwardSharingCopy.scheduleStatusLine(lastStatus: "skipped_not_prepared", recipient: "a@b.test"),
                       "Your scheduled report to a@b.test was skipped because no device prepared it in time.")
        XCTAssertEqual(OutwardSharingCopy.scheduleStatusLine(lastStatus: "reseal_required", recipient: "a@b.test"),
                       OutwardSharingCopy.RESEAL_REQUIRED)
        XCTAssertNil(OutwardSharingCopy.scheduleStatusLine(lastStatus: "sent", recipient: "a@b.test"))
    }

    /// Decision D: a first-use pin confirmed before the server offered a recovery key is
    /// re-prompted with the `recovery_key_added` reason, never trusted silently.
    func testAPinWithoutARecoveryKeyIsReconfirmedWhenOneAppears() throws {
        defer { VaultCustody.clearAll(); VaultCustody.resetPinsForTest() }
        VaultCustody.clearAll(); VaultCustody.resetPinsForTest()
        let url = URL(string: "https://selfhosted-outward.example.test/")!
        let issuer = try TnoCrypto.ed25519PublicKeyFromSeed(Data((0..<32).map { UInt8($0 + 15) }))
        let recovery = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 21) })).publicKey
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(url), issuerPublicKey: issuer, pubRecovery: nil)
        guard case .verified = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuer, pubRecovery: nil, baseURL: url) else {
            return XCTFail("no recovery key offered: the pin verifies")
        }
        let status = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuer, pubRecovery: recovery, baseURL: url)
        guard case .needsConfirmation(_, let fingerprint, _, let recHex, let reason) = status else {
            return XCTFail("expected a re-prompt, got \(status)")
        }
        XCTAssertEqual(reason, .recoveryKeyAdded)
        XCTAssertEqual(fingerprint, try TnoCrypto.serverKeyFingerprint(issuerPk: issuer, pubRecovery: recovery))
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(url), issuerPublicKey: issuer, recoverySha256Hex: recHex)
        guard case .verified = try VaultCustody.evaluateServerKeys(issuerPublicKey: issuer, pubRecovery: recovery, baseURL: url) else {
            return XCTFail("confirmed: the pin verifies")
        }
    }
}
