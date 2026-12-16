import XCTest
@testable import DossierMD

/// The create key reaches the wire: the repository wrappers for the
/// three form writes the backend deduplicates by `Idempotency-Key` — the intake submission, the
/// immunization and the document upload — pass the caller's key through to ApiService. Before, none
/// of them took one, so a sheet that retried after its answer was lost stored a second row (a second
/// file, and a second OCR run). Twin: Android `DossierMDRepository.submitIntake` /
/// `createImmunization` / `uploadDocument`, which already take `idempotencyKey`.
final class RepositoryCreateKeyTests: XCTestCase {
    private let tokens = TokenStore()
    private var repo: DossierMDRepository!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config),
                             baseURL: { URL(string: "http://localhost/")! })
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    /// The first attempt's answer is lost (a timeout), the second is answered with [body].
    private func loseTheFirstAnswer(_ pathSuffix: String, then body: String) {
        let lock = NSLock()
        var calls = 0
        AuthStubURLProtocol.respond { request in
            guard request.url?.path.hasSuffix(pathSuffix) == true else {
                return .init(status: 404, contentType: "application/json", body: #"{"detail":"unexpected"}"#)
            }
            lock.lock(); calls += 1; let n = calls; lock.unlock()
            if n == 1 { return .init(status: 0, contentType: nil, body: "", error: URLError(.timedOut)) }
            return .init(status: 201, contentType: "application/json", body: body)
        }
    }

    private func keys(_ pathSuffix: String) -> [String?] {
        AuthStubURLProtocol.requests
            .filter { $0.url?.path.hasSuffix(pathSuffix) == true }
            .map { $0.value(forHTTPHeaderField: "Idempotency-Key") }
    }

    /// Runs [write] twice — the first attempt times out, the retry lands — and checks both carried
    /// [key]; then once more with no key, which must send no header at all.
    private func assertTheKeyRidesBothAttempts(
        _ pathSuffix: String,
        answer: String,
        _ write: (String?) async throws -> Void,
        file: StaticString = #filePath,
        line: UInt = #line
    ) async throws {
        let key = "k-\(UUID().uuidString)"
        loseTheFirstAnswer(pathSuffix, then: answer)
        do {
            try await write(key)
            XCTFail("the first attempt's timeout must surface", file: file, line: line)
        } catch {
            XCTAssertEqual((error as? URLError)?.code, .timedOut, file: file, line: line)
        }
        try await write(key)
        XCTAssertEqual(keys(pathSuffix), [key, key],
                       "a retry under a different key (or none) stores the write twice", file: file, line: line)

        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: answer) }
        try await write(nil)
        XCTAssertEqual(keys(pathSuffix), [nil], "no key given, so no header", file: file, line: line)
    }

    func testAnIntakeSubmissionCarriesTheKeyItWasGiven() async throws {
        let repo = self.repo!
        try await assertTheKeyRidesBothAttempts(
            "/families/family-1/members/member-1/intake-submissions",
            answer: #"{"id":"i-1","member_id":"member-1","status":"applied","source":"local","created_at":"2026-09-24T08:00:00Z"}"#
        ) { key in
            _ = try await repo.submitIntake("family-1", "member-1", IntakeAnswers(), idempotencyKey: key)
        }
    }

    func testAnImmunizationCarriesTheKeyItWasGiven() async throws {
        let repo = self.repo!
        try await assertTheKeyRidesBothAttempts(
            "/families/family-1/immunizations",
            answer: #"{"id":"v-1","member_id":"member-1","vaccine_code":"MMR"}"#
        ) { key in
            _ = try await repo.createImmunization(
                "family-1", ImmunizationCreate(member_id: "member-1", vaccine_code: "MMR"), idempotencyKey: key
            )
        }
    }

    func testAnUploadCarriesTheKeyItWasGiven() async throws {
        let repo = self.repo!
        try await assertTheKeyRidesBothAttempts(
            "/families/family-1/documents",
            answer: #"[{"id":"d-1","member_id":"member-1","filename":"scan.pdf","content_type":"application/pdf","document_type":"other"}]"#
        ) { key in
            _ = try await repo.uploadDocument(
                familyId: "family-1", memberId: "member-1", documentType: "other", filename: "scan.pdf",
                mime: "application/pdf", bytes: Data("%PDF-1.4 test".utf8), password: nil, idempotencyKey: key
            )
        }
    }
}
