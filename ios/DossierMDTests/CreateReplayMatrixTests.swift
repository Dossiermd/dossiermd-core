import XCTest
@testable import DossierMD

/// TWIN: Android data/CreateReplayMatrixTest.kt. The real adapter owns dispatch/decoding.
final class CreateReplayMatrixTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!
    private let frozen = #"{ "member_id":"m", "logged_on":"2026-10-16", "entries":[], "notes":"café 🌱", "value2":null }"#
    private let key = "w2b-frozen-create"
    override func setUp() {
        RepoStubURLProtocol.reset(); tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "http://localhost/")! })
    }
    override func tearDown() { tokens.clear(); RepoStubURLProtocol.reset() }
    private struct Adapter {
        let path: String
        let method: String
        let queue: Bool
        let call: (ApiService, String, String) async throws -> Void
    }
    private let adapters: [Adapter] = [
        Adapter(path: "/families/f/members/p/hubs", method: "POST", queue: false) { api, key, body in
            _ = try await api.createHub("f", "p", bodyJson: body, idempotencyKey: key)
        },
        Adapter(path: "/families/f/journal-entries", method: "PUT", queue: true) { api, key, body in
            _ = try await api.upsertJournalEntry("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/report-templates", method: "POST", queue: false) { api, key, body in
            _ = try await api.createReportTemplate("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/report-schedules", method: "POST", queue: false) { api, key, body in
            _ = try await api.createReportSchedule("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/lab-panels", method: "POST", queue: false) { api, key, body in
            _ = try await api.createLabPanel("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/care-providers", method: "POST", queue: false) { api, key, body in
            _ = try await api.createCareProvider("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/insurance-policies", method: "POST", queue: false) { api, key, body in
            _ = try await api.createInsurancePolicy("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/insurance-claims", method: "POST", queue: false) { api, key, body in
            _ = try await api.createInsuranceClaim("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/medical-expenses", method: "POST", queue: false) { api, key, body in
            _ = try await api.createMedicalExpense("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/genetic-variants", method: "POST", queue: false) { api, key, body in
            _ = try await api.createGeneticVariant("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/treatment-cycles", method: "POST", queue: false) { api, key, body in
            _ = try await api.createTreatmentCycle("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/newborn-logs", method: "POST", queue: true) { api, key, body in
            _ = try await api.createNewbornLog("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/episodes", method: "POST", queue: true) { api, key, body in
            _ = try await api.createEpisode("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/members", method: "POST", queue: false) { api, key, body in
            _ = try await api.createMember("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/relationships", method: "POST", queue: false) { api, key, body in
            _ = try await api.createRelationship("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/measurements", method: "POST", queue: true) { api, key, body in
            _ = try await api.createMeasurement("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/events", method: "POST", queue: false) { api, key, body in
            _ = try await api.createEvent("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/events/p/resolve", method: "POST", queue: false) { api, key, body in
            _ = try await api.resolveEvent("f", "p", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/records", method: "POST", queue: false) { api, key, body in
            _ = try await api.createRecord("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/doses", method: "POST", queue: true) { api, key, body in
            _ = try await api.createDose("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/daily-checkins", method: "POST", queue: true) { api, key, body in
            _ = try await api.createCheckin("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/stand-tests", method: "POST", queue: true) { api, key, body in
            _ = try await api.createStandTest("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/assessments", method: "POST", queue: false) { api, key, body in
            _ = try await api.createAssessment("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/measurement-annotations", method: "POST", queue: false) { api, key, body in
            _ = try await api.createAnnotation("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/sleep-entries", method: "POST", queue: true) { api, key, body in
            _ = try await api.createSleep("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/cycle-logs", method: "POST", queue: true) { api, key, body in
            _ = try await api.logCycle("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/intimacy-log", method: "POST", queue: true) { api, key, body in
            _ = try await api.logIntimacy("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/pregnancies", method: "POST", queue: false) { api, key, body in
            _ = try await api.createPregnancy("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/pregnancy-logs", method: "POST", queue: true) { api, key, body in
            _ = try await api.createPregnancyLog("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/immunizations", method: "POST", queue: false) { api, key, body in
            _ = try await api.createImmunization("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/food-entries", method: "POST", queue: true) { api, key, body in
            _ = try await api.logFood("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/food-catalog", method: "POST", queue: false) { api, key, body in
            _ = try await api.createFood("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/food-entries/batch", method: "POST", queue: false) { api, key, body in
            _ = try await api.logFoodBatch("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/meal-presets", method: "POST", queue: false) { api, key, body in
            _ = try await api.createMealPreset("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/meal-presets/p/log", method: "POST", queue: true) { api, key, body in
            _ = try await api.logMealPreset("f", "p", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/exercise-catalog", method: "POST", queue: false) { api, key, body in
            _ = try await api.createExercise("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/workout-sessions", method: "POST", queue: true) { api, key, body in
            _ = try await api.logWorkout("f", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/workout-routines", method: "POST", queue: false) { api, key, body in
            _ = try await api.createRoutine("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/connections/p/copy-routine", method: "POST", queue: false) { api, key, body in
            _ = try await api.copyRoutine("p", familyId: "f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/workout-plans", method: "POST", queue: false) { api, key, body in
            _ = try await api.createWorkoutPlan("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/supplements", method: "POST", queue: false) { api, key, body in
            _ = try await api.addSupplement("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/supplements/p/log", method: "POST", queue: true) { api, key, body in
            _ = try await api.logSupplement("f", "p", idempotencyKey: key, bodyJson: body).verifiedId()
        },
        Adapter(path: "/families/f/supplement-catalog", method: "POST", queue: false) { api, key, body in
            _ = try await api.createSupplementCatalog("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/units/f/invitations", method: "POST", queue: false) { api, key, body in
            _ = try await api.inviteMember("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/members/p/intake-submissions", method: "POST", queue: false) { api, key, body in
            _ = try await api.submitIntake("f", "p", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/voice-intent/apply", method: "POST", queue: false) { api, key, body in
            _ = try await api.voiceIntentApply("f", idempotencyKey: key, bodyJson: body)
        },
        Adapter(path: "/families/f/voice-intent/apply-batch", method: "POST", queue: false) { api, key, body in
            _ = try await api.voiceIntentApplyBatch("f", key, bodyJson: body)
        },
    ]

    func testFrozenOverloadsSendExactUtf8AndKeysThroughExistingEndpoints() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"saved","idempotent_replay":true}"#) }
        for adapter in adapters {
            // The form's full-resource decoder intentionally remains strict.
            let before = RepoStubURLProtocol.requests.count
            _ = try? await adapter.call(api, key, frozen)
            XCTAssertEqual(RepoStubURLProtocol.requests.count, before + 1, adapter.path)
            let request = try XCTUnwrap(RepoStubURLProtocol.requests.last)
            XCTAssertEqual(request.request.url?.path, adapter.path)
            XCTAssertEqual(request.request.httpMethod, adapter.method)
            XCTAssertEqual(request.request.value(forHTTPHeaderField: "Idempotency-Key"), key)
            XCTAssertEqual(request.body, Data(frozen.utf8))
        }
    }

    func testEveryQueueAdapterAcceptsIdOnlyReplayAndRejectsMalformedSuccess() async throws {
        for adapter in adapters.filter({ $0.queue }) {
            for response in [#"{"id":"saved"}"#, #"{"id":"saved","idempotent_replay":true}"#] {
                RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: response) }
                try await adapter.call(api, key, frozen)
            }
            for response in ["", "{}", "[]", "{", #"{"id":4}"#, #"{"id":true}"#, #"{"id":" "}"#, #"{"id":"saved","idempotent_replay":"true"}"#] {
                RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: response) }
                do { try await adapter.call(api, key, frozen); XCTFail(adapter.path + " accepted malformed success") }
                catch { /* Capture must remain replayable; repository tests pin that boundary. */ }
            }
        }
    }
    func testMultipartRetrySendsFrozenFieldsMetadataAndBinaryParts() async throws {
        var bytes = Data([1, 2, 3])
        let snapshot = WriteSnapshot(owner: WriteOwner(epoch: nil, userId: "u", familyId: "f", subjectId: "m", endpoint: "documents"),
            bodyJson: #"{"member_id":"m","document_type":"other","password":"fictional"}"#, key: key,
            capturedAtEpochMs: 1_792_152_000_000, upload: WriteUpload(parts: [WriteUploadPart(
                fieldName: "file", filename: "fictional.bin", contentType: "application/octet-stream", bytes: bytes)]))
        bytes[0] = 99
        var wire = [[String]]()
        for attempt in 0..<2 {
            RepoStubURLProtocol.respond { _ in .init(status: attempt == 0 ? 503 : 201, contentType: "application/json", body: "[]") }
            let fields = try JSONDecoder().decode([String: String].self, from: Data(snapshot.bodyJson.utf8))
            let part = try XCTUnwrap(snapshot.upload?.parts.first)
            _ = try? await api.uploadDocument(snapshot.owner.familyId, try XCTUnwrap(fields["member_id"]),
                try XCTUnwrap(fields["document_type"]), nil, fields["password"], idempotencyKey: snapshot.key,
                MultipartPart(name: part.fieldName, filename: part.filename, contentType: part.contentType, data: part.bytes))
            let request = try XCTUnwrap(RepoStubURLProtocol.requests.last)
            XCTAssertEqual(request.request.url?.path, "/families/f/documents")
            XCTAssertEqual(request.request.value(forHTTPHeaderField: "Idempotency-Key"), key)
            let contentType = try XCTUnwrap(request.request.value(forHTTPHeaderField: "Content-Type"))
            let boundary = try XCTUnwrap(contentType.components(separatedBy: "boundary=").last)
            let raw = try XCTUnwrap(String(data: try XCTUnwrap(request.body), encoding: .isoLatin1))
            let parts = raw.components(separatedBy: "--" + boundary).filter { $0.hasPrefix("\r\nContent-Disposition:") }
                .map { String($0.dropFirst().dropLast()) }  // "\r\n" is one Character
            XCTAssertEqual(parts.count, 4)
            XCTAssertTrue(parts.last?.contains("name=\"file\"; filename=\"fictional.bin\"") == true)
            XCTAssertTrue(parts.last?.contains("Content-Type: application/octet-stream") == true)
            XCTAssertTrue(parts.last?.hasSuffix(String(data: Data([1, 2, 3]), encoding: .isoLatin1)!) == true)
            wire.append(parts)
        }
        XCTAssertEqual(wire[0], wire[1])
    }

}
