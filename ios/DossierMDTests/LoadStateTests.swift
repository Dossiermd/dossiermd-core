import Foundation
import XCTest
@testable import DossierMD

final class LoadStateTests: XCTestCase {
    func testUnreadableMeasurementsFailWithoutAnEmptyValueOrSessionEnd() async {
        let error = ApiError.http(status: 409, body: #"{"detail":{"code":"measurement_data_unreadable"}}"#,
                                  contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        let result = await LoadState<[MeasurementOut]>.bounded { throw error }
        XCTAssertNotNil(result?.error)
        XCTAssertNil(result?.value)
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        XCTAssertFalse(OfflinePolicy.isUnreachable(error))
    }

    func testUnreadableAssessmentGateDoesNotSettleAsFailure() async {
        let result = await LoadState<Int>.bounded { throw CancellationError() }
        XCTAssertNil(result, "A not-yet-readable gate must keep loading, never flash a read error")
        XCTAssertFalse(Task.isCancelled, "The gate's error is cancellation even when the caller is active")
    }

    func testOrdinaryReadFailureStillSettles() async {
        let result = await LoadState<Int>.bounded { throw URLError(.notConnectedToInternet) }
        XCTAssertNotNil(result?.error)
    }

    func testSuccessfulReadStillSettles() async {
        let result = await LoadState<Int>.bounded { 7 }
        XCTAssertEqual(result?.value, 7)
    }

    func testTimedOutReadStillOffersAnError() async {
        let result = await LoadState<Int>.bounded(within: 0.02) {
            try await Task.sleep(nanoseconds: 1_000_000_000)
            return 7
        }
        XCTAssertEqual(result?.error, LoadState<Int>.timedOutMessage)
    }
}
