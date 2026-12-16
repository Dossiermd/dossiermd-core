import XCTest
@testable import DossierMD

/// Read-budget copy. TWIN: web `readBudgetMessages.test.ts` ↔ Android `ReadBudgetMessagesTest.kt`.
final class ReadBudgetMessagesTests: XCTestCase {
    private let table: [String: String] = [
        "raw_window_too_large": "Choose a shorter date range or use hourly or daily views to show this data.",
        "measurement_summary_too_large": "Choose a shorter date range to calculate this summary.",
        "import_dedup_window_too_large": "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again.",
        "history_page_too_large": "Choose fewer items per page. You can download the full record from Your data.",
        "invalid_history_cursor": "This list changed. Reload it from the start.",
        "clinical_history_too_large": "There is too much lab history to calculate this estimate. Download the full record from Your data.",
        "clinical_text_too_large": "This field is too long. Use 16 KiB or less.",
    ]

    private func refusal(_ status: Int, _ body: String) -> ApiError {
        .http(status: status, body: body, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    func testEveryCodeHasItsExactSentenceOnlyAt422() {
        for (code, message) in table {
            XCTAssertEqual(readBudgetMessage(422, code), message)
            XCTAssertNil(readBudgetMessage(400, code))
            XCTAssertNil(readBudgetMessage(503, code))
        }
        XCTAssertNil(readBudgetMessage(422, "something_else"))
        XCTAssertNil(readBudgetMessage(422, nil))
    }

    func testReadsTheCodeFromTheServersRefusalAndLoadStatesUseIt() {
        let error = refusal(422, #"{"detail":{"code":"import_dedup_window_too_large","message":"x","max_readings":100000}}"#)
        XCTAssertEqual(readBudgetMessage(error), table["import_dedup_window_too_large"])
        XCTAssertEqual(friendlyError(error), table["import_dedup_window_too_large"])
        XCTAssertEqual(readBudgetRefusal(friendlyError(error)), table["import_dedup_window_too_large"])
        XCTAssertNil(readBudgetRefusal("Could not load measurement history."))
        XCTAssertNil(readBudgetMessage(URLError(.notConnectedToInternet)))
    }

    func testABudgetRefusalIsNeverOfflineNorASessionEnd() {
        let error = refusal(422, #"{"detail":{"code":"raw_window_too_large","message":"x","max_readings":100000}}"#)
        XCTAssertFalse(OfflinePolicy.isUnreachable(error))
        XCTAssertFalse(OfflinePolicy.isApiRejection(error))
    }
}
