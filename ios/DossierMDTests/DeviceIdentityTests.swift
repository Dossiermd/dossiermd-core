import XCTest
@testable import DossierMD

// Twins: web/src/lib/deviceIdentity.test.ts ↔ Android ui/DeviceIdentityTest.kt.
final class DeviceIdentityTests: XCTestCase {
    func testDeviceProvenanceCopy() {
        let vectors: [(String?, String?, String)] = [
            ("203.0.113.7", "direct", "IP 203.0.113.7"),
            ("2001:db8:1:2::7", "caddy", "IP 2001:db8:1:2::7"),
            ("203.0.113.8", "app_platform", "IP 203.0.113.8"),
            ("100.101.102.103", "tailnet", "Tailnet IP 100.101.102.103"),
            (nil, "unavailable", "IP unavailable"),
            ("172.18.0.9", nil, "IP unavailable"),
            ("172.18.0.9", "future-source", "IP unavailable"),
            ("", "direct", "IP unavailable"),
        ]
        for (ip, source, line) in vectors {
            XCTAssertEqual(deviceIpLine(ip, source), line)
        }
    }

    func testDeviceHistoryCopyAndDuplicateReferences() {
        XCTAssertEqual(deviceReference("00000000-0000-4000-8000-1234ABCDEF01"), "abcdef01")
        XCTAssertEqual(deviceSoftwareLine("Linux", "Firefox"), "Firefox on Linux")
        XCTAssertEqual(deviceSoftwareLine(nil, "Safari"), "Safari")
        XCTAssertEqual(deviceSoftwareLine("Android", nil), "Android")
        XCTAssertEqual(deviceSoftwareLine(nil, nil), "OS/browser unavailable")
        let rows = [
            DeviceOut(id: "00000000-0000-4000-8000-1234ABCDEF01", label: "Laptop", created_at: "", last_seen_at: ""),
            DeviceOut(id: "00000000-0000-4000-8000-1234ABCDEF02", label: "Laptop", created_at: "", last_seen_at: ""),
            DeviceOut(id: "00000000-0000-4000-8000-1234ABCDEF03", label: "laptop", created_at: "", last_seen_at: ""),
        ]
        XCTAssertEqual(rows.map { deviceRowReference($0, rows) }, ["abcdef01", "abcdef02", nil])
        XCTAssertEqual(rows.map { deviceRowReference($0, Array(rows.reversed())) }, ["abcdef01", "abcdef02", nil])
        var collision = rows[0]
        collision.id = "11111111-0000-4000-8000-1234ABCDEF01"
        let colliding = rows + [collision]
        XCTAssertEqual(deviceRowReference(rows[0], colliding), rows[0].id.lowercased())
        XCTAssertEqual(deviceRowReference(collision, colliding), collision.id.lowercased())
        XCTAssertEqual(deviceRowReference(rows[1], colliding), "abcdef02")
    }

    func testOldAndNewDeviceResponsesDecode() throws {
        let old = #"{"id":"d1","label":"Laptop","created_at":"2026-10-01T10:00:00Z","last_seen_at":"2026-10-17T10:00:00Z","last_ip":"172.18.0.9","current":true}"#
        let legacy = try JSONDecoder().decode(DeviceOut.self, from: Data(old.utf8))
        XCTAssertNil(legacy.ip_source)
        XCTAssertEqual(deviceIpLine(legacy.last_ip, legacy.ip_source), "IP unavailable")
        let json = String(old.dropLast()) + #", "ip_source":"direct"}"#
        let current = try JSONDecoder().decode(DeviceOut.self, from: Data(json.utf8))
        XCTAssertEqual(current.ip_source, "direct")
        XCTAssertEqual(deviceIpLine(current.last_ip, current.ip_source), "IP 172.18.0.9")
    }
}
