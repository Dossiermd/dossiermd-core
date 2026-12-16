import XCTest
@testable import DossierMD

/// TWIN: Android FoodBatchCreateResultTest; web api.test.ts food batch acknowledgement.
final class FoodBatchCreateResultTests: XCTestCase {
    private let row = #"{"id":"food-1","member_id":"m-batch","logged_on":"2026-10-16","meal":"lunch","name":"Fictional oats","nutrients":{"calories":100}}"#
    private func decode(_ json: String) throws -> FoodBatchCreateResult {
        try JSONDecoder().decode(FoodBatchCreateResult.self, from: Data(json.utf8)).verifiedFor("m-batch")
    }
    func testCreatedAndReplayedRemainDistinct() throws {
        guard case .created(let entries) = try decode("[\(row)]") else { return XCTFail("Expected rows") }
        XCTAssertEqual(entries.map(\.id), ["food-1"])
        XCTAssertEqual(entries[0].nutrients.calories, 100)
        guard case .replayed(let memberId) = try decode(#"{"id":"m-batch","idempotent_replay":true}"#) else { return XCTFail("Expected replay") }
        XCTAssertEqual(memberId, "m-batch")
    }
    func testMalformedAndWrongMemberAreNotAcknowledgements() {
        let bad = ["", "null", "{}", "[]", "[null]", "[{}]", "[\(row),{}]",
            "[\(row.replacingOccurrences(of: "m-batch", with: "wrong"))]",
            "[\(row.replacingOccurrences(of: "\"food-1\"", with: "42"))]",
            #"{"id":"m-batch"}"#, #"{"id":"m-batch","idempotent_replay":false}"#,
            #"{"id":"m-batch","idempotent_replay":"true"}"#,
            #"{"id":" ","idempotent_replay":true}"#, #"{"id":42,"idempotent_replay":true}"#,
            #"{"id":"wrong","idempotent_replay":true}"#]
        for json in bad { XCTAssertThrowsError(try decode(json), "Accepted \(json)") }
        let fields = [#""quantity":"1""#, #""quantity":null"#, #""serving_unit":2"#, #""source":false"#,
            #""brand":1"#, #""confidence":"0.5""#, #""meal_photo_id":true"#]
        for field in fields { XCTAssertThrowsError(try decode("[\(row.dropLast()),\(field)}]")) }
        XCTAssertThrowsError(try decode("[\(row.replacingOccurrences(of: "100", with: "\"oops\""))]"))

    }
    func testTransportKeepsKeyAndChecksMember() async throws {
        let tokens = TokenStore()
        tokens.clear()
        AuthStubURLProtocol.reset()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        try tokens.save(TokenPair(access_token: "batch-access", refresh_token: "batch-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let body = try JSONDecoder().decode(FoodEntryBatch.self, from: Data(#"{"member_id":"m-batch","logged_on":"2026-10-16","meal":"lunch","entries":[{"name":"Fictional oats","nutrients":{"calories":100}}]}"#.utf8))
        AuthStubURLProtocol.respond { request in
            XCTAssertEqual(request.url?.path, "/families/f-batch/food-entries/batch")
            XCTAssertEqual(request.value(forHTTPHeaderField: "Idempotency-Key"), "w2b-batch-key")
            return AuthStubURLProtocol.Reply(status: 200, contentType: "application/json", body: #"{"id":"wrong","idempotent_replay":true}"#)
        }
        do {
            _ = try await api.logFoodBatch("f-batch", idempotencyKey: "w2b-batch-key", body)
            XCTFail("Wrong member acknowledged")
        } catch { /* malformed acknowledgement retains the existing attempt */ }
    }
}
