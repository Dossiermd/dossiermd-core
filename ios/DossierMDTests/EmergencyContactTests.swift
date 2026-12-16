import XCTest
@testable import DossierMD

/// Twin: Android EmergencyContactTest.kt. Missing roles must not erase explicit empty roles.
final class EmergencyContactTests: XCTestCase {
    private func decode(_ extra: String = "") throws -> CareProviderOut {
        let json = """
        {"id":"contact","member_id":"person","name":"Alex"\(extra)}
        """
        return try JSONDecoder().decode(CareProviderOut.self, from: Data(json.utf8))
    }

    func testOldAndNullRolesDefaultButEmptyStaysEmpty() throws {
        XCTAssertEqual(try decode().providerRoles, ["care_provider"])
        XCTAssertEqual(try decode(",\"roles\":null").providerRoles, ["care_provider"])
        XCTAssertEqual(try decode(",\"roles\":[]").providerRoles, [])
    }

    func testRolesAndRelationshipSurviveDecodeAndPatchEncoding() throws {
        let contact = try decode(",\"roles\":[\"care_provider\",\"emergency_contact\"],\"contact_relationship\":\"Sibling\"")
        XCTAssertEqual(contact.providerRoles, ["care_provider", "emergency_contact"])
        XCTAssertEqual(contact.contact_relationship, "Sibling")
        let edit = CareProviderCreate(name: contact.name, roles: contact.providerRoles,
                                      contact_relationship: contact.contact_relationship)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(edit)) as? [String: Any])
        XCTAssertEqual(body["roles"] as? [String], ["care_provider", "emergency_contact"])
        XCTAssertEqual(body["contact_relationship"] as? String, "Sibling")
    }

    func testOmittedPatchPreservesAndExplicitEmptyClears() throws {
        let omitted = try XCTUnwrap(JSONSerialization.jsonObject(
            with: JSONEncoder().encode(CareProviderCreate(name: "Alex"))) as? [String: Any])
        XCTAssertNil(omitted["roles"])
        XCTAssertNil(omitted["contact_relationship"])
        let cleared = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(
            CareProviderCreate(name: "Alex", roles: [], contact_relationship: ""))) as? [String: Any])
        XCTAssertEqual(cleared["roles"] as? [String], [])
        XCTAssertEqual(cleared["contact_relationship"] as? String, "")
    }
}
