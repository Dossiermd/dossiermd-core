import XCTest
@testable import DossierMD

// TWIN: Android ClaimGrantDialogTest. Source only on Linux.
final class ClaimGrantDialogTests: XCTestCase {
    func testGrantBodyAndEligibility() throws {
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(ClaimGrantCreate(claimant_user_id: "other", current_password: "secret", totp_code: "123456"))) as! [String: String]
        XCTAssertEqual(body, ["claimant_user_id": "other", "current_password": "secret", "totp_code": "123456"])
        var candidate = MembershipOut(user_id: "other", email: "a@example.test", display_name: "Alex", role: "member", email_status: "verified", member_id: nil)
        XCTAssertTrue(claimGrantEligible(candidate, issuerId: "issuer", memberId: "target"))
        XCTAssertFalse(claimGrantEligible(candidate, issuerId: "other", memberId: "target"))
        candidate.email_status = "unchecked"
        XCTAssertFalse(claimGrantEligible(candidate, issuerId: "issuer", memberId: "target"))
        candidate.email_status = "verified"; candidate.pending_role = "member"
        XCTAssertFalse(claimGrantEligible(candidate, issuerId: "issuer", memberId: "target"))
    }
    func testAuthorizationReadsTrackPendingActivity() throws {
        let base = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD/Screens")
        let grant = try String(contentsOf: base.appendingPathComponent("ClaimGrantDialog.swift"), encoding: .utf8)
        let close = try String(contentsOf: base.appendingPathComponent("AccountDialogs.swift"), encoding: .utf8)
        XCTAssertTrue(grant.contains("inFlight: $factorInFlight"))
        XCTAssertTrue(grant.contains("inFlight: $rosterInFlight"))
        XCTAssertTrue(grant.contains("!factorInFlight && !rosterInFlight"))
        XCTAssertTrue(close.contains("inFlight: $factorInFlight"))
        XCTAssertTrue(close.contains("!factorInFlight"))
    }

    func testCodedGrantRefusalHasHumanCopy() {
        let error = ApiError.http(status: 409, body: #"{"detail":{"code":"person_has_login","message":"raw"}}"#)
        XCTAssertEqual(claimPermissionError(error, mint: true), "That person is already linked to another login.")
    }
}
