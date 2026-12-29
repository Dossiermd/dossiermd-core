import XCTest
@testable import DossierMD

/// `friendlyWriteError` (UI/Roles.swift) never lets a status line or a URLSession sentence reach a
/// form: no answer at all reads as `OFFLINE_WRITE_MESSAGE`, a refusal as DossierMD's own
/// `detail`, and a detail-less 5xx (a proxy's HTML page) as the caller's plain sentence.
/// Twin of Android `ui.RolesTest`.
final class FriendlyWriteErrorTests: XCTestCase {
    func testExportCleanup503UsesExactRetryCopy() {
        let expected = "We couldn't delete this export yet; please try again shortly."
        XCTAssertEqual(EXPORT_DELETE_RETRY_MESSAGE, expected)
        func failure(_ status: Int, _ detail: String) -> ApiError {
            .http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        XCTAssertEqual(friendlyWriteError(failure(503, "artifact_cleanup_deferred"), "Could not delete the export."), expected)
        XCTAssertNotEqual(friendlyWriteError(failure(409, "artifact_cleanup_deferred"), "Could not delete the export."), expected)
        XCTAssertNotEqual(friendlyWriteError(failure(503, "artifact_cleanup_deferred_later"), "Could not delete the export."), expected)
    }

    func testNoConnectionSaysOffline() {
        XCTAssertEqual(friendlyWriteError(URLError(.notConnectedToInternet), "Couldn't save."), OFFLINE_WRITE_MESSAGE)
    }

    func testACancelledRequestIsNotCalledOffline() {
        // SwiftUI cancels a task when its view leaves; that is not evidence of being offline.
        XCTAssertNotEqual(friendlyWriteError(URLError(.cancelled), "Couldn't save."), OFFLINE_WRITE_MESSAGE)
    }

    func testAnHtml503ShowsTheFallbackNotAStatusLine() {
        let error = ApiError.http(status: 503, body: "<html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(friendlyWriteError(error, "Couldn't save."), "Couldn't save.")
    }

    func testARefusalShowsDossierMDsDetail() {
        let error = ApiError.http(status: 422, body: #"{"detail":"x"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(friendlyWriteError(error, "Couldn't save."), "x")
    }

    func testAValidationListShowsItsSentencesAndNeverWhatWasTyped() {
        let body = #"{"detail":[{"type":"value_error","loc":["body","birth_year"],"msg":"Value error, Birth year can't be in the future.","input":"private text"}]}"#
        let error = ApiError.http(status: 422, body: body, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        let shown = friendlyWriteError(error, "Couldn't save.")
        XCTAssertTrue(shown.contains("Birth year can't be in the future."), shown)
        XCTAssertFalse(shown.contains("private text") || shown.contains("{"), shown)
    }

    func testAReadOnlyRefusalSaysViewOnly() {
        let error = ApiError.http(
            status: 403, body: #"{"detail":"This account has read-only access"}"#, contentType: "application/json"
        , requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(friendlyWriteError(error, "Couldn't save."), VIEW_ONLY_MESSAGE)
    }
}
