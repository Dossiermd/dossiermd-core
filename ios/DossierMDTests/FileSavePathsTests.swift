import XCTest
import UIKit
@testable import DossierMD

final class FileSavePathsTests: XCTestCase {
    func testActiveBytesCannotReachPhotoDecoders() {
        XCTAssertFalse(hasRasterSignature(Data("<svg onload='alert(1)'/>".utf8)))
        XCTAssertTrue(hasRasterSignature(Data([0xff, 0xd8, 0xff])))
    }
    func testStoredBinaryAndTypedRefusalsStayDistinct() {
        XCTAssertEqual(classifyStoredFile(filename: "x.pdf", declaredType: "application/octet-stream", head: Data("%PDF-1.7".utf8)).suffix, "bin")
        for (code, message) in [("private_source", "Private files cannot be shared or exported."), ("file_scan_pending", SCAN_PENDING_ERROR), ("file_blocked", SCAN_BLOCKED_ERROR)] {
            let error = ApiError.http(status: code == "file_blocked" ? 410 : 409, body: #"{"detail":{"code":"\#(code)"}}"#)
            XCTAssertEqual(exportDownloadFailure(error), message)
        }
    }
    func testHostileOriginalCacheAndShareURLIsBin() throws {
        let id = "00000000-0000-0000-0000-000000000024"
        let bytes = Data("<svg onload=\"alert('FS_EXEC')\"></svg>".utf8)
        for filename in ["result.svg", "result.html"] {
            let doc = DocumentOut(id: id, member_id: "", filename: filename, content_type: "image/png", document_type: "other")
            let url = try writeDocumentToCache(doc: doc, bytes: bytes)
            defer { try? FileManager.default.removeItem(at: url) }
            XCTAssertEqual(url.lastPathComponent, "\(id).bin")
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }
    func testGeneratedFormatsUseFixedProducerSuffix() throws {
        let id = "00000000-0000-0000-0000-000000000024"
        for format in [GeneratedFileFormat.zip, .enc, .json, .csv, .md, .pdf] {
            XCTAssertEqual(try safeFileName(fileId: id, safety: generatedFileSafety(format)), "\(id).\(format.rawValue)")
        }
    }
    func testANonUuidIdCannotBecomeACachePath() {
        let doc = DocumentOut(id: "../../escape", member_id: "", filename: "result.pdf",
                              content_type: "application/pdf", document_type: "other")
        XCTAssertThrowsError(try writeDocumentToCache(doc: doc, bytes: Data("%PDF-1.7\n".utf8)))
    }
    @MainActor func testGeneratedDownloadWritesOpaqueShareFileAndPreservesBytes() async throws {
        // An earlier test's system prompt can leave the test host's scene inactive, which the app refuses.
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = try XCTUnwrap(scene.keyWindow)
        let previous = window.rootViewController
        let probe = FileShareProbeController()
        window.rootViewController = probe
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { window.rootViewController = previous; tokens.clear() }
        let id = "00000000-0000-0000-0000-000000000024"
        let bytes = Data("Synthetic producer bytes".utf8)
        for format in [GeneratedFileFormat.zip, .enc, .json, .csv, .md, .pdf] {
            let target = LocalPHI.exports.appendingPathComponent("\(id).\(format.rawValue)")
            defer { try? FileManager.default.removeItem(at: target) }
            var presented = false
            probe.onPresent = { controller in
                presented = controller is UIActivityViewController
                XCTAssertEqual(try? Data(contentsOf: target), bytes)
            }
            try await downloadZip(fileId: id, format: format, tokens: tokens, ownerValid: { true }, scene: { scene }) { bytes }
            XCTAssertTrue(presented)
        }
    }

    func testAcceptedInboxFallbackRetainsOpaqueNameAndBytes() throws {
        let bytes = Data("<svg onload=\"alert('FS_EXEC')\"></svg>".utf8)
        for filename in ["result.svg", "result.html"] {
            let part = InboxPartOut(part_id: "1", filename: filename, content_type: "text/html", kind: "attachment")
            let download = ApiService.InboxPartDownload(bytes: bytes, contentType: "application/octet-stream")
            guard case .share(let url) = prepareInboxPartPreview(part, itemId: "fixture", download: download) else {
                return XCTFail("Unsafe originals need an explicit share fallback")
            }
            defer { try? FileManager.default.removeItem(at: url) }
            XCTAssertNotNil(UUID(uuidString: url.deletingPathExtension().lastPathComponent))
            XCTAssertEqual(url.pathExtension, "bin")
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }

}

@MainActor private final class FileShareProbeController: UIViewController {
    var onPresent: ((UIViewController) -> Void)?
    override func present(_ viewControllerToPresent: UIViewController, animated flag: Bool, completion: (() -> Void)? = nil) {
        onPresent?(viewControllerToPresent)
        completion?()
    }
}
