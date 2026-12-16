import XCTest
@testable import DossierMD

/// Why DossierMD refused a refresh, read off its JSON answer. Twin of Android
/// `data/RefreshRefusalTest.kt`: the same four codes, and everything else is `.unknown`.
final class RefreshRefusalTests: XCTestCase {

    private func refused(_ status: Int, _ body: String, _ contentType: String? = "application/json") -> Error {
        ApiError.http(status: status, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    }

    private func refusedWithCode(_ code: String) -> Error {
        refused(401, #"{"detail":{"code":"\#(code)","message":"session expired, please sign in again"}}"#)
    }

    // TWIN: Android RefreshRefusalTest.recoveryResponsesAreNotSessionEnds.
    func testRecoveryResponsesAreNotSessionEnds() {
        for (status, type, code) in [
            (409, "application/json", "refresh_superseded"),
            (429, "application/json", "refresh_retry_limit"),
            (503, "application/json", "security_store_unavailable"),
            (503, "application/json", "network_blocked"),
            (401, "text/html", "proxy"), (403, "text/html", "proxy"),
        ] {
            let error = refused(status, #"{"detail":{"code":"\#(code)"}}"#, type)
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
            XCTAssertFalse(RefreshRefusal.of(error).keepsOfflineData)
        }
        XCTAssertFalse(RefreshRefusal.fromCode("refresh_superseded").keepsOfflineData)
        XCTAssertTrue(RefreshRefusal.fromCode("refresh_expired").keepsOfflineData)
    }

    func testEachOfTheFourCodesMaps() {
        XCTAssertEqual(.expired, RefreshRefusal.of(refusedWithCode("refresh_expired")))
        XCTAssertEqual(.revoked, RefreshRefusal.of(refusedWithCode("revoked")))
        XCTAssertEqual(.deviceRevoked, RefreshRefusal.of(refusedWithCode("device_revoked")))
        XCTAssertEqual(.invalid, RefreshRefusal.of(refusedWithCode("invalid")))
        // A JSON 403 is DossierMD speaking too.
        XCTAssertEqual(.revoked, RefreshRefusal.of(refused(403, #"{"detail":{"code":"revoked","message":"x"}}"#)))
    }

    func testAStringDetailIsUnknown() {
        // What a DossierMD from before the refusal codes answers.
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(401, #"{"detail":"Invalid refresh token"}"#)))
    }

    func testADetailWithoutACodeOrWithAnUnknownCodeIsUnknown() {
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(401, #"{"detail":{"message":"no code"}}"#)))
        XCTAssertEqual(.unknown, RefreshRefusal.of(refusedWithCode("password_changed")))
        XCTAssertEqual(.unknown, RefreshRefusal.of(refusedWithCode("unknown")))
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(401, "")))
    }

    func testAnHtml401IsUnknown() {
        // A reverse proxy's auth gate: not DossierMD, even with a code-shaped body.
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(401, "<html>401 Authorization Required</html>", "text/html")))
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(
            401, #"{"detail":{"code":"refresh_expired"}}"#, "text/html"
        )))
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(401, #"{"detail":{"code":"refresh_expired"}}"#, nil)))
    }

    func testATransportFailureOrNoErrorIsUnknown() {
        XCTAssertEqual(.unknown, RefreshRefusal.of(URLError(.notConnectedToInternet)))
        XCTAssertEqual(.unknown, RefreshRefusal.of(URLError(.timedOut)))
        XCTAssertEqual(.unknown, RefreshRefusal.of(nil))
        // A JSON 500 carrying a code is not a refusal either.
        XCTAssertEqual(.unknown, RefreshRefusal.of(refused(500, #"{"detail":{"code":"refresh_expired"}}"#)))
    }

    func testFromCode() {
        XCTAssertEqual(.expired, RefreshRefusal.fromCode("refresh_expired"))
        XCTAssertEqual(.deviceRevoked, RefreshRefusal.fromCode("device_revoked"))
        XCTAssertEqual(.unknown, RefreshRefusal.fromCode(nil))
        XCTAssertEqual(.unknown, RefreshRefusal.fromCode("unknown"))
        XCTAssertEqual(.unknown, RefreshRefusal.fromCode("expired"))
    }

    func testOnlyAnExpiredRefreshKeepsOfflineData() {
        XCTAssertTrue(RefreshRefusal.expired.keepsOfflineData)
        for refusal in [RefreshRefusal.revoked, .deviceRevoked, .invalid, .unknown] {
            XCTAssertFalse(refusal.keepsOfflineData, "\(refusal)")
        }
    }
}
