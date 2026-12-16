import XCTest
@testable import DossierMD

@MainActor
private final class CallCounter { var value = 0 }

/// Twin vectors: web documentPreparation.test.ts ↔ Android DocumentPreparationTest.kt.
@MainActor
final class DocumentPreparationTests: XCTestCase {
    private func refusal(_ status: Int, _ body: String) -> ApiError {
        ApiError.http(status: status, body: body, contentType: "application/json")
    }

    func testMatchesTheExactStatusAndCodeOnly() {
        XCTAssertTrue(documentPreparationRequired(409, "extraction_not_ready"))
        XCTAssertFalse(documentPreparationRequired(409, "file_scan_pending"))
        XCTAssertFalse(documentPreparationRequired(409, "private_source"))
        XCTAssertFalse(documentPreparationRequired(503, "extraction_not_ready"))
        XCTAssertFalse(documentPreparationRequired(409, nil))
    }

    func testPinsTheCopyByteForByte() {
        XCTAssertEqual(EXTRACTION_NOT_READY, "Text is not ready. Prepare this document to extract readings.")
        XCTAssertEqual(PREPARE_DOCUMENT, "Prepare this document")
        XCTAssertEqual(DOCUMENT_PREPARING, "Preparing this document. You can come back when it is ready.")
        XCTAssertEqual(PREPARE_FAILED, "Could not prepare this document. Try again.")
    }

    func testReadsTheRealStructuredRefusal() {
        XCTAssertTrue(isExtractionNotReady(refusal(409, #"{"detail":{"code":"extraction_not_ready","message":"x"}}"#)))
        XCTAssertFalse(isExtractionNotReady(refusal(409, #"{"detail":{"code":"file_scan_pending"}}"#)))
        XCTAssertFalse(isExtractionNotReady(refusal(409, #"{"detail":"extraction_not_ready"}"#)))
        XCTAssertFalse(isExtractionNotReady(URLError(.notConnectedToInternet)))
    }

    func testAParser503StaysUnreachableAndNeverOffersPreparation() {
        let busy = refusal(503, #"{"detail":{"code":"parser_busy","message":"Busy."}}"#)
        XCTAssertFalse(isExtractionNotReady(busy))
        XCTAssertTrue(OfflinePolicy.isUnreachable(busy))
    }

    func testChoosesTheSentenceForEachState() {
        XCTAssertEqual(preparationMessage(.idle, documentPending: false), EXTRACTION_NOT_READY)
        XCTAssertEqual(preparationMessage(.submitting, documentPending: false), EXTRACTION_NOT_READY)
        XCTAssertEqual(preparationMessage(.queued, documentPending: false), DOCUMENT_PREPARING)
        XCTAssertEqual(preparationMessage(.idle, documentPending: true), DOCUMENT_PREPARING)
        XCTAssertEqual(preparationMessage(.failed, documentPending: false), PREPARE_FAILED)
    }

    func testADoubleTapMakesOneCallAndThenReadsQueued() async throws {
        let action = DocumentPreparationAction()
        let key = preparationKey(1, "family-1", "document-1")
        let calls = CallCounter()
        let gate = AsyncStream<Void>.makeStream()
        let first = Task { @MainActor in try await action.prepare(key, currentKey: { key }) {
            calls.value += 1
            for await _ in gate.stream { break }
        } }
        await Task.yield()
        let second = try await action.prepare(key, currentKey: { key }) { calls.value += 1 }
        XCTAssertNil(second)
        XCTAssertEqual(calls.value, 1)
        XCTAssertEqual(action.state(key), .submitting)
        gate.continuation.yield(())
        let result = try await first.value
        XCTAssertEqual(result, .queued)
        XCTAssertEqual(action.state(key), .queued)
    }

    func testALateAnswerForAnotherScopePublishesNothing() async throws {
        let action = DocumentPreparationAction()
        let old = preparationKey(1, "family-1", "document-1")
        var current = old
        let result = try await action.prepare(old, currentKey: { current }) {
            current = preparationKey(2, "family-2", "document-1") // sign-out / family switch
        }
        XCTAssertNil(result)
        XCTAssertEqual(action.state(current), .idle)
        XCTAssertEqual(action.state(old), .idle)
    }

    func testAFailureIsExplicitAndNeverRetried() async throws {
        let action = DocumentPreparationAction()
        let key = preparationKey(1, "family-1", "document-1")
        var calls = 0
        let result = try await action.prepare(key, currentKey: { key }) {
            calls += 1
            throw refusal(503, #"{"detail":{"code":"parser_busy"}}"#)
        }
        XCTAssertEqual(result, .failed)
        XCTAssertEqual(calls, 1)
        XCTAssertEqual(action.state(key), .failed)
    }
}
