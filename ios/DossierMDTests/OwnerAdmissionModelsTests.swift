import XCTest
@testable import DossierMD

// TWIN: Android data/OwnerAdmissionModelsTest.kt; no proof is required by old request shapes.
final class OwnerAdmissionModelsTests: XCTestCase {
    func testLegacyLoginOmitsOwnerProof() throws {
        let old = try JSONDecoder().decode(LoginRequest.self, from: Data(#"{"email":"owner@example.com","password":"password"}"#.utf8))
        XCTAssertNil(old.attempt_grant)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(old)) as? [String: Any])
        XCTAssertNil(body["preauth_nonce"])
        XCTAssertNil(body["attempt_grant"])
    }

    func testOwnerLoginAndResetEvidenceHaveSeparateFields() throws {
        let login = LoginRequest(email: "owner@example.com", password: "password", preauth_nonce: "nonce", attempt_grant: "grant")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(login)) as? [String: Any])
        XCTAssertEqual(body["preauth_nonce"] as? String, "nonce")
        XCTAssertEqual(body["attempt_grant"] as? String, "grant")
        let reset = RequestResetRequest(email: "owner@example.com", prior_signin_code: "code")
        let evidence = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(reset)) as? [String: Any])
        XCTAssertEqual(evidence["prior_signin_code"] as? String, "code")
        XCTAssertNil(evidence["attempt_grant"])
        XCTAssertNil(evidence["prior_mail_token"])
    }

    func testPATCustomEncoderRetainsOwnerProofAndNullExpiry() throws {
        let request = ApiTokenCreate(name: "test", current_password: "password", expires_in: nil, preauth_nonce: "nonce", attempt_grant: "grant")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertTrue(body["expires_in"] is NSNull)
        XCTAssertEqual(body["attempt_grant"] as? String, "grant")
    }

    func testGrantResponseNeverContainsSessionTokens() throws {
        let grant = try JSONDecoder().decode(AttemptGrantOut.self, from: Data(#"{"attempt_grant":"grant","expires_in":300}"#.utf8))
        XCTAssertEqual(grant.expires_in, 300)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(grant)) as? [String: Any])
        XCTAssertEqual(Set(body.keys), Set(["attempt_grant", "expires_in"]))
    }
}
