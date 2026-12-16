import XCTest
import UniformTypeIdentifiers
@testable import DossierMD

final class DocumentDownloadTests: XCTestCase {
    func testANonUuidIdNeverNamesTheExportedFile() {
        let doc = DocumentOut(id: "../../escape", member_id: "", filename: "result.pdf",
                              content_type: "application/pdf", document_type: "other")
        XCTAssertThrowsError(try prepareDocumentDownload(doc: doc, bytes: Data("%PDF-1.7\n".utf8)))
    }

    func testHostileOriginalExportsAsOpaqueBin() throws {
        let id = "00000000-0000-0000-0000-000000000024"
        let bytes = Data("<svg onload=\"alert('FS_EXEC')\"></svg>".utf8)
        for filename in ["result.svg", "result.html"] {
            let doc = DocumentOut(id: id, member_id: "", filename: filename,
                                  content_type: "image/png", document_type: "other")
            let prepared = try prepareDocumentDownload(doc: doc, bytes: bytes)
            XCTAssertEqual(prepared.filename, "\(id).bin")
            XCTAssertEqual(prepared.safety.contentType, "application/octet-stream")
            XCTAssertEqual(UTType(mimeType: prepared.safety.contentType) ?? .data, .data)
            XCTAssertEqual(prepared.bytes, bytes)
        }
    }
}
