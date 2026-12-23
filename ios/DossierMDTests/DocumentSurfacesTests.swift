import XCTest

/// The document screens' wiring (no view can be driven here, so
/// these are source tripwires; the decisions they call are pinned by `UploadClaimTests`,
/// `CreateIdempotencyTests` and `ReadOutcomeTests`).
///
/// - Closing an upload sheet (Close, or a swipe down) cancels its upload, so the one upload claim
///   is freed at once instead of held for the 5-minute upload budget. Twin: Android
///   `UploadSheetExit` (ui/UploadDialog.kt).
/// - A document upload carries one Idempotency-Key per picked file, so a retry after a lost answer
///   replays the stored document instead of storing it twice. Twin: Android Documents.kt
///   `uploadKeys`.
/// - The document preview is bounded and offers "Retry preview"; a failed series download says so.
///   Twin: Android DocumentPreview `boundedDocumentRead` + "Try now".
final class DocumentSurfacesTests: XCTestCase {

    private func screen(_ name: String) throws -> String {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
            .appendingPathComponent(name)
        return try String(contentsOf: url, encoding: .utf8)
    }

    private func occurrences(of needle: String, in source: Substring) -> Int {
        source.components(separatedBy: needle).count - 1
    }

    func testClosingEitherUploadSheetCancelsItsUpload() throws {
        let source = try screen("UploadDialog.swift")
        guard
            let document = source.range(of: "struct UploadDocumentDialog"),
            let collection = source.range(of: "struct UploadCollectionDialog")
        else { return XCTFail("UploadDialog.swift no longer declares both sheets") }
        let sheets: [(String, Substring)] = [
            ("UploadDocumentDialog", source[document.lowerBound ..< collection.lowerBound]),
            ("UploadCollectionDialog", source[collection.lowerBound...]),
        ]
        for (name, body) in sheets {
            XCTAssertTrue(body.contains("uploadTask = Task {"), "\(name) no longer holds its upload task")
            // Close's action and `.onDisappear` (a swipe down) both cancel.
            XCTAssertGreaterThanOrEqual(
                occurrences(of: "uploadTask?.cancel()", in: body), 2,
                "\(name) must cancel its upload on Close and on disappear"
            )
            XCTAssertTrue(body.contains(".onDisappear"), "\(name) no longer cancels on a swipe down")
        }
    }

    /// Each sheet is ONE canonical keyed attempt. The picked bytes and fields freeze
    /// into a snapshot under the submit's key; the host sends that snapshot under its own key.
    func testEachUploadSheetSendsOneFrozenKeyedAttempt() throws {
        let source = try screen("UploadDialog.swift")
        guard
            let document = source.range(of: "struct UploadDocumentDialog"),
            let collection = source.range(of: "struct UploadCollectionDialog")
        else { return XCTFail("UploadDialog.swift no longer declares both sheets") }
        let sheets: [(String, Substring)] = [
            ("UploadDocumentDialog", source[document.lowerBound ..< collection.lowerBound]),
            ("UploadCollectionDialog", source[collection.lowerBound...]),
        ]
        for (name, body) in sheets {
            XCTAssertTrue(body.contains("@State private var submit = CreateSubmit()"), "\(name) lost its canonical attempt")
            XCTAssertTrue(body.contains("uploadSnapshot(submit, owner: owner"), "\(name) no longer freezes its attempt")
            XCTAssertTrue(body.contains("@State private var owner: WriteOwner"),
                          "\(name) must keep the family it opened in, not the one it is re-rendered with")
            XCTAssertTrue(body.contains("submit.begin(snapshot: proposal)"), "\(name) no longer begins the frozen attempt")
            XCTAssertTrue(body.contains("runFormWrite(snapshot: frozen)"), "\(name) is not bounded by the keyed runner")
            XCTAssertTrue(body.contains("submit.editsLocked"), "\(name) no longer locks its fields during an attempt")
            XCTAssertTrue(body.contains("FormActionMessage("), "\(name) no longer shows the recovery line")
            XCTAssertTrue(body.contains("onRetry: submit.canRetry"), "\(name) no longer offers Retry of the same attempt")
        }
        let documents = try screen("DocumentsScreen.swift")
        for endpoint in ["documents", "collections"] {
            XCTAssertTrue(documents.contains("owner: vm.uploadWriteOwner(session, endpoint: \"\(endpoint)\")"), endpoint)
        }
        XCTAssertTrue(documents.contains("vm.uploadDocument(session: session, frozen: sending, idempotencyKey: sending.key)"),
                      "DocumentsScreen drops the document attempt's key")
        XCTAssertTrue(documents.contains("vm.uploadCollection(session: session, frozen: sending, idempotencyKey: sending.key)"),
                      "DocumentsScreen drops the study attempt's key")
    }

    /// A failed upload keeps the sheet and its attempt: the failure becomes the runner's error
    /// (its typed cause, so a lost answer is UNKNOWN with Retry), and only a verified answer closes.
    func testAFailedUploadKeepsTheSheetAndItsAttempt() throws {
        let source = try screen("UploadDialog.swift")
        guard
            let document = source.range(of: "struct UploadDocumentDialog"),
            let collection = source.range(of: "struct UploadCollectionDialog")
        else { return XCTFail("UploadDialog.swift no longer declares both sheets") }
        for body in [source[document.lowerBound ..< collection.lowerBound], source[collection.lowerBound...]] {
            XCTAssertTrue(body.contains("case .Failed(let message, let cause): throw cause ?? LocalWriteRefusal(message: message)"),
                          "a failed upload no longer hands its typed cause to the keyed runner")
            XCTAssertTrue(body.contains("if result.outcome != nil && result.error == nil { onDismiss() }"),
                          "an upload sheet closes on something other than a verified answer")
        }
    }

    /// A Close or a swipe down hides a send still on the wire: the attempt becomes UNKNOWN (the
    /// canonical in-flight rule), and the late answer is dropped by the shared settle guard, so a
    /// stale task can neither close nor write a reopened sheet.
    func testAHiddenUploadNeitherClosesNorWritesTheSheet() throws {
        let source = try screen("UploadDialog.swift")
        guard
            let document = source.range(of: "struct UploadDocumentDialog"),
            let collection = source.range(of: "struct UploadCollectionDialog")
        else { return XCTFail("UploadDialog.swift no longer declares both sheets") }
        let sheets: [(String, Substring)] = [
            ("UploadDocumentDialog", source[document.lowerBound ..< collection.lowerBound]),
            ("UploadCollectionDialog", source[collection.lowerBound...]),
        ]
        for (name, body) in sheets {
            XCTAssertGreaterThanOrEqual(occurrences(of: "submit.parkForPersonSwitch()", in: body), 2,
                                        "\(name) must hide its attempt on Close and on disappear")
            XCTAssertTrue(body.contains("guard submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }"),
                          "\(name) acts on a hidden upload's answer")
        }
    }
    func testTheDocumentPreviewIsBoundedAndASeriesDownloadFailureIsReported() throws {
        let documents = try screen("DocumentsScreen.swift")
        for call in [
            "loadDocumentPreview(",
            "Button(\"Retry preview\") { retryRead { retry += 1 } }",
            "repo.tokens.refreshOwner()?.generation",
            "Couldn't download",
        ] {
            XCTAssertTrue(documents.contains(call), "DocumentsScreen.swift no longer has `\(call)`")
        }
        XCTAssertFalse(
            documents.contains("let bytes = try await repo.api.documentContent(familyId, doc.id)"),
            "the preview's unbounded read is back"
        )
    }
    func testExporterBindsPreparedBytesTypeAndNameAndPreviewHasNoInteractivePDF() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let exporter = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/DocumentDownload.swift"), encoding: .utf8)
        XCTAssertTrue(exporter.contains("DocumentDownloadFile(bytes: $0.bytes)"))
        XCTAssertTrue(exporter.contains("UTType(mimeType: $0.safety.contentType)"))
        XCTAssertTrue(exporter.contains("defaultFilename: pending?.filename"))
        XCTAssertFalse(exporter.contains("defaultFilename: doc.filename"))
        let preview = try screen("DocumentsScreen.swift")
        XCTAssertFalse(preview.contains("PDFView"))
        let pages = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/ImagePreview.swift"), encoding: .utf8)
        XCTAssertFalse(pages.contains("PDFView"))
        XCTAssertTrue(pages.contains("ctx.drawPDFPage(pdfPage)"))
        let original = try screen("RecordExplanationOriginal.swift")
        XCTAssertTrue(original.contains("concealed:pending || checking"), "a full-screen page would stay up during an access check")
        XCTAssertTrue(preview.contains("Task.isCancelled"))
    }

}
