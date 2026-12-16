import XCTest
@testable import DossierMD

/// Uses the actual request DTO: Never is explicit null; finite choices keep the API's strings.
final class ApiTokenCreateWireTests: XCTestCase {
    private func wire(_ expiry: String?) throws -> [String: Any] {
        let request = ApiTokenCreate(name: "Dashboard", current_password: " password ", family_id: "family",
                                     expires_in: expiry)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
    }

    func testNeverIsExplicitNullWithoutChangingOtherOptionalFields() throws {
        let body = try wire(nil)
        XCTAssertTrue(body.keys.contains("expires_in"))
        XCTAssertTrue(body["expires_in"] is NSNull)
        XCTAssertNil(body["totp_code"])
        XCTAssertEqual(" password ", body["current_password"] as? String)
        XCTAssertEqual("family", body["family_id"] as? String)
    }

    func testFiniteExpiryChoicesAndDefaultMatchTheContract() throws {
        for choice in ["30d", "90d", "365d"] {
            XCTAssertEqual(choice, try wire(choice)["expires_in"] as? String)
        }
        let request = ApiTokenCreate(name: "Dashboard", current_password: "password")
        XCTAssertEqual("90d", request.expires_in)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertEqual("90d", body["expires_in"] as? String)
        XCTAssertNil(body["family_id"])
        XCTAssertNil(body["totp_code"])
    }
}
