import XCTest
@testable import DossierMD

final class FileSafetyTests: XCTestCase {
    func testGoldenPolicyAndSafeNamesMatchAllClients() throws {
        let fixtureNow = "2026-10-16T12:00:00Z"
        XCTAssertEqual(fixtureNow, "2026-10-16T12:00:00Z")
        let expected: [String: [String]] = [
            "FS01_png": ["image/png", "png", "image", "00000000-0000-0000-0000-000000000024.png"],
            "FS02_jpeg": ["image/jpeg", "jpg", "image", "00000000-0000-0000-0000-000000000024.jpg"],
            "FS03_webp": ["image/webp", "webp", "image", "00000000-0000-0000-0000-000000000024.webp"],
            "FS04_gif": ["image/gif", "gif", "image", "00000000-0000-0000-0000-000000000024.gif"],
            "FS05_bmp": ["image/bmp", "bmp", "image", "00000000-0000-0000-0000-000000000024.bmp"],
            "FS06_pdf": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS07_text": ["text/plain", "txt", "text", "00000000-0000-0000-0000-000000000024.txt"],
            "FS08_docx": ["application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "docx", "00000000-0000-0000-0000-000000000024.docx"],
            "FS09_rtf": ["application/rtf", "rtf", "rtf", "00000000-0000-0000-0000-000000000024.rtf"],
            "FS10_eml": ["message/rfc822", "eml", "email", "00000000-0000-0000-0000-000000000024.eml"],
            "FS11_cda": ["application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"],
            "FS12_dicom": ["application/dicom", "dcm", "dicom", "00000000-0000-0000-0000-000000000024.dcm"],
            "FS13_html_as_pdf": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS14_pdf_named_html": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS15_svg_named_png": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS16_vendor_plus_xml": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS17_js_named_txt": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS18_missing_type_pdf": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS19_octet_pdf": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS20_utf8_name": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS21_pdf_openaction_js": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS22_active_trailing_dot": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS23_legacy_conflict": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS24_empty_signature": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS25_mime_parameters": ["application/pdf", "pdf", "pdf", "00000000-0000-0000-0000-000000000024.pdf"],
            "FS26_dicom_no_preamble": ["application/dicom", "dcm", "dicom", "00000000-0000-0000-0000-000000000024.dcm"],
            "FS27_literal_html_text": ["text/plain", "txt", "text", "00000000-0000-0000-0000-000000000024.txt"],
            "FS28_cda_lf": ["application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"],
            "FS29_cda_crlf": ["application/x-cdax", "cdax", "cda", "00000000-0000-0000-0000-000000000024.cdax"],
            "FS30_heic": ["image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"],
            "FS31_heic_no_type": ["image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"],
            "FS32_heif_compatible_brand": ["image/heic", "heic", "unsupported", "00000000-0000-0000-0000-000000000024.heic"],
            "FS33_avif_named_heic": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS34_heic_brand_outside_box": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS35_heic_minor_version": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
            "FS36_heic_named_jpg": ["application/octet-stream", "bin", "unsupported", "00000000-0000-0000-0000-000000000024.bin"],
        ]
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "goldens", withExtension: "json"))
        let cases = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [[String: Any]])
        XCTAssertEqual(Set(expected.keys), Set(cases.compactMap { $0["id"] as? String }))
        for c in cases {
            let id = try XCTUnwrap(c["id"] as? String)
            let hex = Array(try XCTUnwrap(c["head_hex"] as? String))
            let bytes = Data(stride(from: 0, to: hex.count, by: 2).map { UInt8(String(hex[$0...$0+1]), radix: 16)! })
            let decision = classifyFile(filename: try XCTUnwrap(c["filename"] as? String), declaredType: c["declared_type"] as? String, head: bytes)
            let name = try safeFileName(fileId: "00000000-0000-0000-0000-000000000024", safety: decision)
            XCTAssertEqual(expected[id], [decision.contentType, decision.suffix, decision.previewKind, name], id)
        }
    }
    // Same vectors as web fileSafety.test.ts and Android FileSafetyTest.kt.
    func testSafeFileNameRefusesAnythingButAUuid() throws {
        XCTAssertEqual(try safeFileName(fileId: "00000000-0000-0000-0000-00000000002A", safety: BINARY_SAFETY),
                       "00000000-0000-0000-0000-00000000002a.bin")
        for id in ["../../escape", "doc-1", "", "00000000-0000-0000-0000-000000000024/../x",
                   "00000000000000000000000000000024", "{00000000-0000-0000-0000-000000000024}"] {
            XCTAssertThrowsError(try safeFileName(fileId: id, safety: BINARY_SAFETY), id)
        }
    }
    func testMissingApprovalNeverOpensAFile() {
        XCTAssertFalse(isFileServable(nil))
        XCTAssertFalse(isFileServable("unknown"))
        XCTAssertEqual(scanGate(nil, true), .REMOVED)
    }
    func testPartialUtf8() {
        var bytes = Data(repeating: 65, count: FILE_SIGNATURE_BYTES); bytes[bytes.count - 1] = 0xe2
        XCTAssertEqual(classifyFile(filename: "x.txt", declaredType: nil, head: bytes).previewKind, "text")
        XCTAssertEqual(classifyFile(filename: "x.txt", declaredType: nil, head: Data(bytes.suffix(2))).previewKind, "unsupported")
    }
}
