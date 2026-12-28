import SwiftUI
import Vision
import XCTest
@testable import DossierMD

/// Apple SYSTEM ImageRenderer + Vision read the pixels of the actual production rows —
/// report, person risk and both family-history adapters. A missing or clipped label fails; an OCR
/// failure is a test failure needing Mac investigation, never a skip. Twin: Android
/// `HereditaryOnsetRenderingTest.kt`.
@MainActor
final class FamilyHistoryOnsetRenderingTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ value: [String: Any]) throws -> T {
        try JSONDecoder().decode(type, from: JSONSerialization.data(withJSONObject: value))
    }

    private func visibleText<V: View>(_ view: V) throws -> String {
        let renderer = ImageRenderer(content: view
            .environment(\.locale, Locale(identifier: "en_GB"))
            .environment(\.colorScheme, .light)
            .frame(width: 700).padding().background(Color.white))
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.recognitionLanguages = ["en-GB"]
        request.usesLanguageCorrection = false
        // Drawn into memory, not through `renderer.cgImage`: Vision waits for that one's GPU picture,
        // which a stalled simulator has kept it waiting for over 3 minutes.
        var image: CGImage?
        renderer.render(rasterizationScale: 2) { size, draw in
            guard let context = CGContext(
                data: nil, width: Int((size.width * 2).rounded(.up)), height: Int((size.height * 2).rounded(.up)),
                bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            ) else { return }
            context.scaleBy(x: 2, y: 2)
            draw(context)
            image = context.makeImage()
        }
        try VNImageRequestHandler(cgImage: XCTUnwrap(image)).perform([request])
        return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: " ")
    }

    private func assertAllRowsRender(_ wire: [String: Any], _ expected: String) throws {
        let report = try decode(HereditaryRiskItem.self, wire)
        let person = try decode(HereditaryRiskOut.self, wire)
        var sharedWire = wire
        sharedWire["shared_id"] = "share-onset"
        sharedWire["record_type"] = "condition"
        let shared = try decode(FamilyHistoryEntry.self, sharedWire)
        var recordWire = wire
        recordWire["id"] = "record-onset"
        recordWire["member_id"] = "relative-onset"
        recordWire["record_type"] = "condition"
        recordWire["is_hereditary"] = true
        let record = try decode(RecordOut.self, recordWire)
        XCTAssertTrue(try visibleText(ReportHereditaryRow(item: report)).contains(expected))
        XCTAssertTrue(try visibleText(HereditaryRiskRow(risk: person)).contains(expected))
        XCTAssertTrue(try visibleText(FamilyHistoryConditionRow(row: shared.toHereditaryRow(), onClick: {})).contains(expected))
        XCTAssertTrue(try visibleText(FamilyHistoryConditionRow(
            row: recordHereditaryRow(record, who: "Tom", degree: 1), onClick: {}
        )).contains(expected))
    }

    func testReportPersonAndBothHistoryAdaptersRenderOnset() throws {
        let vectors: [(Int?, String, String)] = [
            (42, "years", "Onset at age 42"),
            (42, "approximate", "Onset around age 42"),
            (nil, "unknown", "Onset age unknown"),
        ]
        for (age, precision, expected) in vectors {
            let wire: [String: Any] = [
                "title": "Synthetic condition", "relative_id": "relative-onset",
                "onset_age_years": age.map { $0 as Any } ?? NSNull(),
                "onset_age_precision": precision,
            ]
            try assertAllRowsRender(wire, expected)
        }
    }

    func testOmittedOnsetFieldsReadUnknownThroughAllFourViews() throws {
        var wire: [String: Any] = [
            "title": "Synthetic condition", "relative_id": "relative-onset",
            "onset_age_years": 42, "onset_age_precision": "years",
        ]
        wire.removeValue(forKey: "onset_age_years")
        wire.removeValue(forKey: "onset_age_precision")
        try assertAllRowsRender(wire, "Onset age unknown")
    }
}
