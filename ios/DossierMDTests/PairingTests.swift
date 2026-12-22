import XCTest
@testable import DossierMD

// Twins: web/src/lib/pairing.test.ts ↔ Android ui/PairingTest.kt.
final class PairingTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Vector: Decodable { let name: String; let input: String; let expected: String? }
        let vectors: [Vector]
        let canonical: String
        let qr: String
        let copy: [String: String]
    }

    func testSharedConformance() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "connection_codes_v1", withExtension: "json"))
        // JSONDecoder, not JSONSerialization: the NSString bridge drops a leading U+FEFF, which is
        // exactly what the "bom" vector is about.
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        for v in fixture.vectors {
            XCTAssertEqual(parsePairingCode(v.input), v.expected, v.name)
        }
        XCTAssertEqual(pairingQrValue(fixture.canonical), fixture.qr)
        XCTAssertEqual(CONNECTION_COPY, fixture.copy)
    }
}
