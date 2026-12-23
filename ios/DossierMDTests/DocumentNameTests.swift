import XCTest
@testable import DossierMD

/// Twin: Android DocumentNameTest.kt. Keep the file identifier independent of its label.
final class DocumentNameTests: XCTestCase {
    private let original = "987hsdf98.pdf"

    private func decode(_ name: String = "") throws -> DocumentOut {
        let json = """
        {"id":"doc","member_id":"person","filename":"\(original)","content_type":"application/pdf","document_type":"sleep_study"\(name)}
        """
        return try JSONDecoder().decode(DocumentOut.self, from: Data(json.utf8))
    }

    func testOldAndUnnamedDocumentsKeepTheirOriginalLabel() throws {
        XCTAssertEqual(try decode().displayName, original)
        XCTAssertEqual(try decode(", \"display_name\": null").displayName, original)
    }

    func testCustomNamesAreShownVerbatimWithoutChangingTheOriginalFilename() throws {
        let doc = try decode(", \"display_name\": \"sleep test results\"")
        XCTAssertEqual(doc.displayName, "sleep test results")
        XCTAssertEqual(doc.filename, original)
    }

    // Twin of Android legacyAndCurrentAvailabilityDecodeWithoutConstructorDefaults.
    func testLegacyAndCurrentAvailabilityDecode() throws {
        XCTAssertTrue(try decode().file_available)
        XCTAssertTrue(try decode(", \"file_available\": true").file_available)
        let missing = try decode(", \"file_available\": false")
        XCTAssertFalse(missing.file_available)
        let again = try JSONDecoder().decode(DocumentOut.self, from: JSONEncoder().encode(missing))
        XCTAssertFalse(again.file_available)
    }

    func testCollectionLinksAndCombinedListsDefaultEmpty() throws {
        let base = #"{"id":"c","member_id":"m","name":"Study","document_type":"imaging","documents":[]"#
        let old = try JSONDecoder().decode(CollectionDetailOut.self, from: Data((base + "}").utf8))
        XCTAssertEqual(old.linked_record_ids, [])
        let linked = try JSONDecoder().decode(
            CollectionDetailOut.self, from: Data((base + #","linked_record_ids":["record-a"]}"#).utf8)
        )
        XCTAssertEqual(linked.linked_record_ids, ["record-a"])
        let combined = try JSONDecoder().decode(RecordDocumentsOut.self, from: Data("{}".utf8))
        XCTAssertTrue(combined.documents.isEmpty)
        XCTAssertTrue(combined.collections.isEmpty)
    }

    func testRenameSendsOnlyTheCustomName() throws {
        let body = try JSONEncoder().encode(DocumentUpdate(display_name: "sleep test results"))
        let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: String])
        XCTAssertEqual(fields, ["display_name": "sleep test results"])
    }

    // Source tripwires, like DocumentSurfacesTests; rendering still requires a Mac/device.
    func testDocumentLabelsUseTheCanonicalNameAndFileOperationsKeepTheOriginal() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD")
        let labels: [(String, [String])] = [
            ("Screens/DicomViewer.swift", ["ViewerScaffold(title: doc.displayName", "description: doc.displayName", "description: current.displayName", "Text(current.displayName)"]),
            ("Screens/EmailViewer.swift", [".navigationTitle(doc.displayName)"]),
            ("Screens/CdaViewer.swift", [".navigationTitle(doc.displayName)"]),
            ("Screens/RecordExplanation.swift", ["title:doc.displayName"]),
            ("Screens/DocumentsScreen.swift", [".accessibilityLabel(doc.displayName)", "DocumentPagesPreview(name: doc.displayName", "DocumentFullScreen(title: doc.displayName", #"Downloaded \(d.displayName)"#]),
            // The saved file takes the file-safety name (safeFileName), never the uploaded one.
            ("UI/DocumentDownload.swift", [#"Downloaded \(doc.displayName)"#, "defaultFilename: pending?.filename"]),
        ]
        for (path, required) in labels {
            let source = try String(contentsOf: root.appendingPathComponent(path), encoding: .utf8)
            for label in required { XCTAssertTrue(source.contains(label), "\(path) lost \(label)") }
        }
        let scans = try String(contentsOf: root.appendingPathComponent("Screens/DicomViewer.swift"), encoding: .utf8)
        XCTAssertTrue(scans.contains("DicomDecoder.isViewableSlice($0.filename)"))
    }
}
