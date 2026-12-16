import XCTest
@testable import DossierMD

/// The "Save to my foods" half (`Screens/NutritionDialogs.swift`
/// `AddFoodDialog`): ticking it puts a catalogue write IN FRONT of the food's quick-log.
///
/// That row used to be `_ = try? await repo.api.createFood(…)` with no deadline. On a link that
/// trickles bytes URLSession's inactivity timer never fires, so "Add to diary" sat disabled for up
/// to the 600 s resource cap before the food's own bounded quick-log even began — and a sheet
/// swiped away meanwhile left a Task that later logged the food a second time. Known-offline, the
/// `try?` swallowed the failure: the entry was queued, the sheet closed as saved, and the food the
/// user asked to keep never reached "My foods", with nothing said.
///
/// The row is therefore part of the save: bounded so the quick-log keeps its whole attempt and its
/// capture, and when DossierMD cannot be asked the save is refused with the reason, the draft kept.
///
/// Twin: Android `ui/NutritionCatalogueDeadlineTest.kt`.
final class SaveToMyFoodsDeadlineTests: XCTestCase {

    private final class Flag: @unchecked Sendable {
        private let lock = NSLock()
        private var raised = false
        var value: Bool {
            lock.lock()
            defer { lock.unlock() }
            return raised
        }
        func raise() {
            lock.lock()
            raised = true
            lock.unlock()
        }
    }

    /// Waits `seconds` and IGNORES cancellation, as a body read on a trickling link does.
    private static func hang(_ seconds: TimeInterval) async {
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { done.resume() }
        }
    }

    func testTheRowIsBoundedSoTheQuickLogKeepsItsWholeAttemptAndCapture() {
        XCTAssertEqual(
            SAVE_TO_MY_FOODS_DEADLINE,
            OfflinePolicy.formWriteDeadline - 2 * OfflinePolicy.writeDeadline,
            "what is left of the form deadline once the quick-log has had its attempt and its capture (Android's bound)"
        )
        XCTAssertEqual(SAVE_TO_MY_FOODS_DEADLINE, 8)
    }

    func testACatalogueRowSlowerThanItsBoundRefusesTheSaveAtTheBound() async {
        let started = Date()
        do {
            try await saveToMyFoodsRow(deadline: 0.2) { await Self.hang(3) }
            XCTFail("a row that outran its bound must refuse the save, not let the food log without it")
        } catch {
            XCTAssertTrue(error is SaveToMyFoodsUnconfirmed, "expected the may-already-be-saved refusal, got \(error)")
        }
        XCTAssertLessThan(
            Date().timeIntervalSince(started), 2.0,
            "the save waited on the catalogue row past its bound — the food's own quick-log had not even started"
        )
    }

    func testARowDossierMDCouldNotBeAskedForRefusesTheSaveWithTheNetworkCopy() async {
        let unreachable: [Error] = [
            URLError(.notConnectedToInternet), // ApiService's known-offline short-circuit
            URLError(.timedOut),
            ApiError.http(status: 503, body: "<h1>Service Unavailable</h1>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 403, body: "<html>Sign in to the Wi-Fi</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
        ]
        for failure in unreachable {
            do {
                try await saveToMyFoodsRow { throw failure }
                XCTFail("\(failure): an unwritten row was swallowed, so the food would log without it")
            } catch {
                XCTAssertTrue(error is SaveToMyFoodsNeedsNetwork, "\(failure) → \(error)")
            }
        }
    }

    func testDossierMDsOwnRefusalOfTheRowIsSaidAsItself() async {
        let answered: [ApiError] = [
            .http(status: 422, body: #"{"detail":"Name is required"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            .http(status: 401, body: #"{"detail":"Not authenticated"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
        ]
        for failure in answered {
            do {
                try await saveToMyFoodsRow { throw failure }
                XCTFail("\(failure.status): a refused row was swallowed")
            } catch {
                XCTAssertEqual(
                    (error as? ApiError)?.status, failure.status,
                    "DossierMD answered, so its own reason is shown — not \"that needs a connection\""
                )
            }
        }
    }

    func testAWrittenRowLetsTheFoodLog() async throws {
        let wrote = Flag()
        try await saveToMyFoodsRow { wrote.raise() }
        XCTAssertTrue(wrote.value)
    }

    /// T193: POST /food-catalog is unkeyed, so a row that ran out of time may well have been
    /// written. "That needs a connection" was false, and a retry with the tick still on filed a
    /// second "My foods" row — the copy has to say it may already be there.
    func testAStalledSaveToMyFoodsSaysItMayAlreadyBeSaved() async {
        do {
            try await saveToMyFoodsRow(deadline: 0.2) { await Self.hang(3) }
            XCTFail("a row that outran its bound must refuse the save")
        } catch {
            XCTAssertEqual(saveToMyFoodsRefusal(error), SAVE_TO_MY_FOODS_UNCONFIRMED)
            XCTAssertNotEqual(saveToMyFoodsRefusal(error), SAVE_TO_MY_FOODS_NEEDS_NETWORK)
        }
        XCTAssertEqual(
            SAVE_TO_MY_FOODS_UNCONFIRMED,
            "DossierMD didn't answer in time, so this may already be in your foods. Untick \"Save to my foods for next time\" to log it now."
        )
    }

    func testAnOfflineSaveToMyFoodsStillSaysItNeedsAConnection() async {
        do {
            try await saveToMyFoodsRow { throw URLError(.notConnectedToInternet) }
            XCTFail("an offline row must refuse the save")
        } catch {
            XCTAssertEqual(saveToMyFoodsRefusal(error), SAVE_TO_MY_FOODS_NEEDS_NETWORK)
        }
    }

    func testDossierMDsOwnRefusalIsNotASaveToMyFoodsCopy() {
        XCTAssertNil(saveToMyFoodsRefusal(ApiError.http(status: 422, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
    }

    func testTheRefusalSaysWhatToUntickLikeAndroid() {
        XCTAssertEqual(
            SAVE_TO_MY_FOODS_NEEDS_NETWORK,
            "Couldn't save this to your foods — that needs a connection. Untick \"Save to my foods for next time\" to log it now."
        )
    }
}
