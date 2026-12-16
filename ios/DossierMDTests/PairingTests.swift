import XCTest
@testable import DossierMD

// Twins: web/src/lib/pairing.test.ts ↔ Android ui/PairingTest.kt.
final class PairingTests: XCTestCase {
    func testSharedConformance() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "connection_codes_v1", withExtension: "json"))
        let fixture = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
        for v in fixture["vectors"] as! [[String: Any]] {
            XCTAssertEqual(parsePairingCode(v["input"] as! String), v["expected"] as? String, v["name"] as! String)
        }
        XCTAssertEqual(pairingQrValue(fixture["canonical"] as! String), fixture["qr"] as? String)
        XCTAssertEqual(CONNECTION_COPY, fixture["copy"] as! [String: String])
    }
}
