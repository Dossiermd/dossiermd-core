import XCTest
@testable import DossierMD

/// Server strings match web AuditLogList.test.tsx and Android AuditRedesignTest.
final class AuditEntryTests: XCTestCase {
    func testFixedReasonsDecodeWithoutResourceOnOldClientShape() throws {
        for reason in ["Action recorded.", "Legacy audit detail removed.", "2 key unwraps"] {
            for resource in [nil, "30000000-0000-0000-0000-000000000003"] as [String?] {
                let payload: [String: Any] = [
                    "id": "50000000-0000-0000-0000-000000000005",
                    "created_at": "2026-10-18T12:00:00Z",
                    "actor_type": "user", "actor_label": "Alex", "action": "record_update",
                    "resource": resource as Any? ?? NSNull(), "reason": reason,
                ]
                let entry = try JSONDecoder().decode(AuditEntryOut.self, from: JSONSerialization.data(withJSONObject: payload))
                XCTAssertEqual(entry.action, "record_update")
                XCTAssertEqual(entry.actor_label, "Alex")
                XCTAssertEqual(entry.created_at, "2026-10-18T12:00:00Z")
                XCTAssertEqual(entry.reason, reason)
                XCTAssertEqual(entry.resource, resource)
            }
        }
    }

    func testNullableReasonAndResourceRemainCompatible() throws {
        let json = #"{"id":"e1","created_at":"2026-10-18T12:00:00Z","actor_type":"user","actor_label":"Alex","action":"record_update","reason":null,"resource":null}"#
        let entry = try JSONDecoder().decode(AuditEntryOut.self, from: Data(json.utf8))
        XCTAssertNil(entry.resource)
        XCTAssertNil(entry.reason)
    }
}
