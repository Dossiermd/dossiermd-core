import XCTest
@testable import DossierMD

final class SupplementReactivateTests: XCTestCase {
    func testJson409ReasonUsesTheCanonicalWriteMapper() {
        let error = ApiError.http(status: 409, body: "{\"detail\":\"Synthetic reactivation refusal\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(formWriteFailureMessage(error, "Could not reactivate."), "Synthetic reactivation refusal")
    }

    func testReactivateRetainsItsErrorAndRefreshesOnlyOnAcknowledgement() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/SupplementsScreen.swift"), encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "private func reactivateRegimen("))
        let end = try XCTUnwrap(source.range(of: "var body:", range: start.upperBound..<source.endIndex))
        let write = String(source[start.lowerBound..<end.lowerBound])
        XCTAssertTrue(write.contains("runFormWrite(key: createKey, failure: \"Could not reactivate.\")"))
        XCTAssertTrue(write.contains("let restart = SupplementUpdate(active: true, ended_on: endedOn)"))
        XCTAssertTrue(write.contains("try await repo.api.updateSupplement(fid, id, body)"))
        XCTAssertFalse(write.contains("try?"))
        XCTAssertTrue(write.contains("submit.end(asked.review == nil ? failure : nil)"))
        XCTAssertTrue(write.contains("if failure == nil { restartCourse = nil; onSaved() }"))
        XCTAssertTrue(source.contains("FormActionMessage(error: submit.error)"))
        XCTAssertTrue(source.contains(".disabled(submit.saving)"))
    }

    func testReactivateStateBelongsToTheAccountFamilyPersonAndKind() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/SupplementsScreen.swift"), encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "struct StoppedRegimensSection: View"))
        let section = String(source[start.lowerBound...])
        XCTAssertFalse(source[..<start.lowerBound].contains("@State private var reactivateSubmit"))
        XCTAssertTrue(source.contains(".id(\"\\(session.me.id)|\\(fid)|\\(memberId)|\\(kind)\")"))
        XCTAssertTrue(section.contains("@State private var submit = CreateSubmit()"))
        XCTAssertTrue(section.contains("@State private var writeTask: Task<Void, Never>?"))
        XCTAssertTrue(section.contains(".onDisappear {\n            writeTask?.cancel()\n            submit = CreateSubmit()\n            restartReview = nil"))
        let guardRange = try XCTUnwrap(section.range(of: "guard !Task.isCancelled else { return }"))
        let publishRange = try XCTUnwrap(section.range(of: "submit.end(asked.review == nil ? failure : nil)"))
        XCTAssertLessThan(guardRange.lowerBound, publishRange.lowerBound, "A departed section cannot publish its error or refresh the new person")
    }

    private actor HeldWrite {
        var started = false
        private var release: CheckedContinuation<Void, Error>?
        func wait() async throws {
            started = true
            try await withCheckedThrowingContinuation { release = $0 }
        }
        func fail() {
            release?.resume(throwing: ApiError.http(status: 409, body: "{\"detail\":\"Synthetic old-person refusal\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
            release = nil
        }
    }

    func testLeavingDuringAHeldWriteAbandonsItsLateFailure() async {
        let held = HeldWrite()
        let task = Task {
            await runFormWrite(key: "synthetic-reactivate-key", failure: "Could not reactivate.") { _ in
                try await held.wait()
            }
        }
        while !(await held.started) { await Task.yield() }
        // The source tripwire binds this cancellation to leaving the keyed person section,
        // and requires the cancellation check before either display or refresh publication.
        task.cancel()
        let result = await task.value
        XCTAssertEqual(result, UNCONFIRMED_WRITE_MESSAGE)
        await held.fail()
    }
}
