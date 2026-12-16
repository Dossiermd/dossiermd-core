import XCTest
@testable import DossierMD

// TWIN: Android data/AuthContractTest.kt.
final class AuthContractTests: XCTestCase {
    func testNewErrorsDecodeWithoutOptionalPartBFields() throws {
        let decoder = JSONDecoder()
        let retry = try decoder.decode(RateLimitError.self, from: Data(#"{"detail":{"code":"rate_limited","message":"Wait","retry_after_seconds":2}}"#.utf8))
        XCTAssertEqual(retry.detail.retry_after_seconds, 2)
        XCTAssertNil(retry.detail.next_action)
        XCTAssertNil(retry.detail.email_link_available)
        let busy = try decoder.decode(SecurityStoreError.self, from: Data(#"{"detail":{"code":"resource_busy","message":"Try again"}}"#.utf8))
        XCTAssertEqual(busy.detail.code, "resource_busy")
        let large = try decoder.decode(PayloadError.self, from: Data(#"{"detail":{"code":"payload_too_large","message":"Too large"}}"#.utf8))
        XCTAssertEqual(large.detail.code, "payload_too_large")
    }

    func testPreviousSuccessAndErrorBodiesStayUsable() throws {
        let decoder = JSONDecoder()
        let session = try decoder.decode(TokenPair.self, from: Data(#"{"access_token":"old-access","refresh_token":"old-refresh","token_type":"bearer"}"#.utf8))
        XCTAssertEqual(session.access_token, "old-access")
        let result = try decoder.decode(LoginResult.self, from: Data(#"{"totp_required":true,"challenge":"old-challenge"}"#.utf8))
        XCTAssertEqual(result.challenge, "old-challenge")
        for status in [400, 413, 429, 503] {
            let failure = ApiError.http(status: status, body: #"{"detail":"Old server message"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(failure.detail, "Old server message")
            XCTAssertFalse(OfflinePolicy.isSessionRejected(failure))
        }
    }
}
