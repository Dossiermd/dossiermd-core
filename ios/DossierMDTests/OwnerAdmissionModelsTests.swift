import XCTest
@testable import DossierMD

// TWIN: Android data/OwnerAdmissionModelsTest.kt; no proof is required by old request shapes.
final class OwnerAdmissionModelsTests: XCTestCase {
    func testOwnerLoginAndResetEvidenceHaveSeparateFields() throws {
        let login = OpaqueLoginStartIn(email: "owner@example.com", ke1: "ke1", preauth_nonce: "nonce", attempt_grant: "grant")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(login)) as? [String: Any])
        XCTAssertEqual(body["preauth_nonce"] as? String, "nonce")
        XCTAssertEqual(body["attempt_grant"] as? String, "grant")
        let reset = RequestResetRequest(email: "owner@example.com", prior_signin_code: "code")
        let evidence = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(reset)) as? [String: Any])
        XCTAssertEqual(evidence["prior_signin_code"] as? String, "code")
        XCTAssertNil(evidence["attempt_grant"])
        XCTAssertNil(evidence["prior_mail_token"])
    }

    /// The password change and the recovery settings run their own exchange: the grant goes with its
    /// start. TWIN: Android MailedCodeFormsTest.kt ↔ web SecurityCards.test.tsx.
    func testTheExchangesThatStartThemselvesCarryTheGrant() throws {
        let proof = SigninAttemptProof(preauth_nonce: "nonce", attempt_grant: "grant")
        func fields<T: Encodable>(_ value: T) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
        }
        let challenge = try fields(proof.applying(to: StrictTnoIn(family_id: "family", rebind_ke1: "ke1")))
        XCTAssertEqual(challenge["preauth_nonce"] as? String, "nonce")
        XCTAssertEqual(challenge["attempt_grant"] as? String, "grant")
        XCTAssertEqual(challenge["rebind_ke1"] as? String, "ke1")
        let change = try fields(StrictTnoIn(family_id: "family", strict_tno: true))
        XCTAssertNil(change["attempt_grant"])
        let start = try fields(OpaqueChangePasswordStartIn(ke1: "ke1", blinded_element: "b"))
        XCTAssertNil(start["attempt_grant"])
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
