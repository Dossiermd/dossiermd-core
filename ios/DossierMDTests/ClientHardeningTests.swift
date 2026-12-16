import XCTest
@testable import DossierMD

/// The OAuth deep link is taken only as the server's callback, only for a connect this login
/// started; and a path segment can never step out of the endpoint it was built for.
@MainActor
final class ClientHardeningTests: XCTestCase {
    func testOnlyTheOAuthCallbackAddressIsACallback() {
        let ok = PendingOAuth.callback(from: URL(string: "dossiermd://oauth-callback?code=a&state=b")!)
        XCTAssertEqual(ok?.code, "a")
        XCTAssertEqual(ok?.state, "b")
        for raw in [
            "dossiermd://oauth?code=a&state=b",
            "dossiermd://evil.example/oauth-callback?code=a&state=b",
            "https://oauth-callback?code=a&state=b",
            "dossiermd://oauth-callback?code=a",
            "dossiermd://oauth-callback?state=b",
            "dossiermd://oauth-callback?code=&state=b",
        ] {
            XCTAssertNil(PendingOAuth.callback(from: URL(string: raw)!), raw)
        }
    }

    func testACallbackWithNoConnectPendingIsDropped() {
        let pending = PendingOAuth()
        pending.deliver("a", "b")
        XCTAssertNil(pending.code)
        pending.begin(ownerUserId: "u1", familyId: "f", provider: "oura", memberId: "m")
        pending.deliver("a", "b")
        XCTAssertEqual(pending.code, "a")
        XCTAssertTrue(pending.belongs(to: "u1"))
        XCTAssertFalse(pending.belongs(to: "u2"))
        pending.clear()
        XCTAssertNil(pending.code)
        XCTAssertFalse(pending.belongs(to: "u1"))
    }

    func testAPathSegmentCannotBeADotSegment() {
        XCTAssertEqual(ApiService.pathSegment("."), "%2E")
        XCTAssertEqual(ApiService.pathSegment(".."), "%2E%2E")
        XCTAssertEqual(ApiService.pathSegment("a/b?c"), "a%2Fb%3Fc")
        XCTAssertEqual(ApiService.pathSegment("abc-123"), "abc-123")
    }

    func testARequestPathWithADotSegmentIsRefused() {
        XCTAssertTrue(ApiService.isSafeApiPath("/api/families/f1/members/m1"))
        XCTAssertTrue(ApiService.isSafeApiPath("/api/files/a.b"))
        for path in ["/api/families/../admin", "/api/./x", "/api/%2e%2E/x", "/api/%2E/x", "/api/a\\b"] {
            XCTAssertFalse(ApiService.isSafeApiPath(path), path)
        }
    }
}
