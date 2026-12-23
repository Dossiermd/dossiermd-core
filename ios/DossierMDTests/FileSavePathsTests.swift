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

    @MainActor func testADownloadThatFinishesWhileTheAppIsInactiveWaitsForIt() async throws {
        let share = try InactiveShare()
        defer { share.close() }
        let download = share.start()
        try await share.finishFetching()
        XCTAssertFalse(share.presented)
        XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path), "nothing readable is left while waiting")
        share.front = true
        try await download.value
        XCTAssertTrue(share.presented)
        XCTAssertEqual(try Data(contentsOf: share.target), share.bytes)
    }

    @MainActor func testAShareSheetThatNeverOpensLeavesNoFile() async throws {
        // The probe never opens the sheet, as when UIKit refuses it: once it is released, once still held.
        for held in [false, true] {
            let share = try InactiveShare()
            defer { share.close() }
            share.front = true
            try await share.start().value
            XCTAssertTrue(FileManager.default.fileExists(atPath: share.target.path))
            if held { try await Task.sleep(nanoseconds: 5_000_000_000) } else { share.sheet = nil }
            try await wait { !FileManager.default.fileExists(atPath: share.target.path) }
            XCTAssertNil(FileShareSheet.opening, "the next export can open")
        }
    }

    @MainActor func testAWaitingDownloadIsDroppedWhenItsOwnerEnds() async throws {
        let share = try InactiveShare()
        defer { share.close() }
        let download = share.start()
        try await share.finishFetching()
        share.owned = false
        do { try await download.value; XCTFail("the owner ended") } catch is RecentAuthCancelled {}
        XCTAssertFalse(share.presented)
        XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path))
    }

    @MainActor func testAWaitingDownloadNeverOpensAfterAnAppLock() async throws {
        let share = try InactiveShare()
        defer { share.close() }
        let download = share.start()
        try await share.finishFetching()
        share.tokens.clearMemory() // what the app lock does
        share.front = true
        do { try await download.value; XCTFail("the app locked") } catch is CancellationError {}
        XCTAssertFalse(share.presented)
        XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path))
    }

    @MainActor func testAnOpenShareSheetClosesWhenTheAppLocks() async throws {
        // Once with the sheet fully open, once while it is still opening.
        for opened in [true, false] {
            let share = try InactiveShare()
            defer { share.close() }
            let root = UIViewController()
            share.window.rootViewController = root
            share.front = true
            try await share.start().value
            XCTAssertNil(sharePresenter(over: share.scene), "one sheet at a time")
            if opened {
                try await wait { root.presentedViewController is FileShareSheet && FileShareSheet.opening == nil }
                XCTAssertNil(sharePresenter(over: share.scene), "one sheet at a time")
            }
            share.tokens.clearMemory() // what the app lock does
            try await wait { sharePresenter(over: share.scene) === root }
            XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path))
        }
    }

    @MainActor func testALockAlsoClosesWhatTheShareSheetIsJustOpening() async throws {
        let share = try InactiveShare()
        defer { share.close() }
        let root = UIViewController()
        share.window.rootViewController = root
        share.front = true
        try await share.start().value
        try await wait { root.presentedViewController is FileShareSheet && FileShareSheet.opening == nil }
        root.presentedViewController?.present(UIViewController(), animated: true)
        share.tokens.clearMemory() // what the app lock does
        try await wait { sharePresenter(over: share.scene) === root }
        XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path))
    }

    @MainActor private func wait(line: UInt = #line, until done: () -> Bool) async throws {
        for _ in 0..<200 where !done() { try await Task.sleep(nanoseconds: 50_000_000) }
        XCTAssertTrue(done(), line: line)
    }

    @MainActor func testAFinishedDownloadWaitsForAnOpenPrompt() async throws {
        let share = try InactiveShare()
        defer { share.close() }
        let root = UIViewController()
        share.window.rootViewController = root
        root.present(UIViewController(), animated: false)
        XCTAssertNotNil(root.presentedViewController)
        share.front = true
        let download = share.start()
        try await share.finishFetching()
        XCTAssertFalse(root.presentedViewController is FileShareSheet)
        XCTAssertFalse(FileManager.default.fileExists(atPath: share.target.path))
        root.dismiss(animated: false)
        try await download.value
        try await wait { root.presentedViewController is FileShareSheet }
        share.tokens.clearMemory()
        try await wait { sharePresenter(over: share.scene) === root }
    }

    @MainActor func testNoSceneIsSharedOverBeforeTheLockIsDecided() {
        let decided = AppFront.lockDecided
        defer { AppFront.lockDecided = decided }
        AppFront.lockDecided = false
        XCTAssertNil(activeScene())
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

@MainActor final class FileShareProbeController: UIViewController {
    var onPresent: ((UIViewController) -> Void)?
    override func present(_ viewControllerToPresent: UIViewController, animated flag: Bool, completion: (() -> Void)? = nil) {
        onPresent?(viewControllerToPresent)
        completion?()
    }
}

/// One download into a scene that counts as inactive until [front] is set.
@MainActor private final class InactiveShare {
    let tokens = TokenStore()
    let bytes = Data("Synthetic producer bytes".utf8)
    let target = LocalPHI.exports.appendingPathComponent("00000000-0000-0000-0000-000000000036.zip")
    var front = false
    var owned = true
    var sheet: UIViewController?
    var presented: Bool { sheet is FileShareSheet }
    private var fetched = false
    let scene: UIWindowScene
    let window: UIWindow
    private let previous: UIViewController?

    init() throws {
        scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        window = try XCTUnwrap(scene.keyWindow)
        previous = window.rootViewController
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let probe = FileShareProbeController()
        probe.onPresent = { [weak self] in self?.sheet = $0 }
        window.rootViewController = probe
    }

    func start() -> Task<Void, Error> {
        Task {
            try await downloadZip(fileId: "00000000-0000-0000-0000-000000000036", format: .zip, tokens: tokens,
                                  ownerValid: { self.owned }, scene: { self.front ? self.scene : nil }) {
                self.fetched = true
                return self.bytes
            }
        }
    }

    /// Returns once the bytes are in and the download has had time to open a sheet it shouldn't.
    func finishFetching() async throws {
        for _ in 0..<500 where !fetched { try await Task.sleep(nanoseconds: 10_000_000) }
        XCTAssertTrue(fetched)
        try await Task.sleep(nanoseconds: 250_000_000)
    }

    func close() {
        window.rootViewController = previous
        tokens.clear()
        try? FileManager.default.removeItem(at: target)
    }
}
