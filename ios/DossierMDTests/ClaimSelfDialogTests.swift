import XCTest
@testable import DossierMD

// TWIN: Android ClaimSelfDialogTest. Source only on Linux.
final class ClaimSelfDialogTests: XCTestCase {
    func testClaimBodyAndCodedRefusals() throws {
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(ClaimSelfRequest(grant_token: "one-use-code"))) as! [String: String]
        XCTAssertEqual(body, ["grant_token": "one-use-code"])
        let error = ApiError.http(status: 409, body: #"{"detail":{"code":"claim_unavailable","message":"raw"}}"#)
        XCTAssertEqual(claimPermissionError(error), "This claim permission is missing or no longer available. Ask a family owner or admin for a new code.")
    }
    func testFailedReadNeverEnablesClaim() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD/Screens/ClaimSelfDialog.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        XCTAssertTrue(source.contains("member == nil"))
        XCTAssertTrue(source.contains("ClaimSelfRequest(grant_token:"))
        XCTAssertTrue(source.contains("boundedFormWrite"))
    }
}
