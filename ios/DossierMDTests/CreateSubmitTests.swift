import XCTest
@testable import DossierMD

/// One create form's `Idempotency-Key` and submit state (`CreateSubmit`, Screens/WriteDialogs.swift):
/// the Add person, Add record and Add relationship sheets, and the Travel screen's one-tap rows.
///
/// The failure these pin: a create whose response was lost (a dropped socket, the 10 s inactivity
/// timer) used to be sent with no key, and the sheet closed on `try?` as if it had saved. The form
/// now stays open with its error, and the retry must carry the SAME key, so the server answers it
/// with the first row instead of filing a second person holding a second seat.
///
/// Xcode-only like the rest of DossierMDTests; uses ApiServiceAuthTests' `AuthStubURLProtocol`.
final class CreateSubmitTests: XCTestCase {
    func testASecondTapWhileTheFirstIsInFlightSendsNothing() {
        var submit = CreateSubmit()
        XCTAssertNotNil(submit.begin())
        XCTAssertTrue(submit.saving)
        XCTAssertNil(submit.begin(), "a second tap on Save raced the first")
    }

    func testAFailedSubmitRetriesUnderTheSameKeyAndClearsItsError() {
        var submit = CreateSubmit()
        let first = submit.begin()
        submit.end("Couldn't add this person. Your details are still here.")
        XCTAssertFalse(submit.saving)
        XCTAssertEqual(submit.error, "Couldn't add this person. Your details are still here.")
        XCTAssertEqual(submit.begin(), first, "the retry rotated the key, so a lost first response files a duplicate")
        XCTAssertNil(submit.error, "the old error stayed up over the retry")
    }

    func testEachFormGetsItsOwnKey() {
        XCTAssertNotEqual(CreateSubmit().key, CreateSubmit().key)
    }

    func testTheKeyIsOneTheBackendAccepts() throws {
        // An invalid key fails OPEN on the server (no replay protection), so the shape matters.
        let key = CreateSubmit().key
        XCTAssertNotNil(key.range(of: "^[A-Za-z0-9_-]{8,64}$", options: .regularExpression), key)
    }

    /// End to end through the real ApiService: a create that failed in transport, then its retry
    /// from the same open form, both carry that form's key.
    func testARetryAfterALostCreateSendsTheSameKey() async {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "a", refresh_token: "r", token_type: "bearer"))
        defer {
            tokens.clear()
            AuthStubURLProtocol.reset()
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config))
        var sends = 0
        AuthStubURLProtocol.respond { _ in
            sends += 1
            return sends == 1
                ? AuthStubURLProtocol.Reply(status: 0, contentType: nil, body: "", error: URLError(.timedOut))
                : AuthStubURLProtocol.Reply(
                    status: 201, contentType: "application/json",
                    body: #"{"id": "m1", "display_name": "Ada", "journal_visibility": "private"}"#
                )
        }
        let member = FamilyMemberCreate(display_name: "Ada", sex: "female", birth_year: 1950)

        var submit = CreateSubmit()
        for _ in 0..<2 {
            guard let key = submit.begin() else { return XCTFail("the form was still busy") }
            do {
                _ = try await api.createMember("f", idempotencyKey: key, member)
                submit.end(nil)
            } catch {
                submit.end(friendlyWriteError(error, "Couldn't add this person."))
            }
        }

        let keys = AuthStubURLProtocol.requests
            .filter { $0.url?.path.hasSuffix("/families/f/members") == true }
            .map { $0.value(forHTTPHeaderField: "Idempotency-Key") }
        XCTAssertEqual(keys.count, 2)
        XCTAssertEqual(keys, [submit.key, submit.key])
        XCTAssertNil(submit.error, "the retry landed, so nothing is left to show")
    }
}
