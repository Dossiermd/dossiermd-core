import XCTest
@testable import DossierMD

/// Every create the backend keys (the form kinds and the offline-queue kinds) takes an optional
/// `idempotencyKey` and sends it as the `Idempotency-Key` header — and sends NO header when the
/// caller passes none, so an unkeyed call keeps today's behaviour exactly.
///
/// Why the header matters: a create whose response is lost after the server committed it (a
/// dropped socket, the 10 s inactivity timer, a quick-log's 6 s deadline) leaves the form open with
/// its fields intact, and the retry was a second row — a duplicate person holding a second seat, a
/// second dose. With the form's key on both attempts, the server answers the retry with the first
/// row instead (`app/services/idempotency.py`, `QUEUE_KINDS` and `FORM_KINDS`).
///
/// Xcode-only like the rest of DossierMDTests (see ApiServiceAuthTests); uses its `AuthStubURLProtocol`.
final class CreateIdempotencyTests: XCTestCase {
    // The refresh is sent only to the base the tokens were minted for, so both use one base.
    private let tokens = TokenStore(apiBase: { "http://localhost/" })
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    /// One keyed create: the path it posts to and how to call it with (or without) a key. The
    /// stub answers `{}`, which most return types cannot decode — irrelevant here, the assertion
    /// is on the request that went out.
    private struct Create {
        let path: String
        let send: (ApiService, String?) async throws -> Void
    }

    private let creates: [Create] = [
        Create(path: "/families/f/care-providers") { api, key in
            let body = try JSONDecoder().decode(CareProviderCreate.self, from: Data(#"{"member_id":"m","name":"W2B GP"}"#.utf8))
            _ = try await api.createCareProvider("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/insurance-policies") { api, key in
            let body = try JSONDecoder().decode(InsurancePolicyCreate.self, from: Data(#"{"member_id":"m","insurer":"W2B cover"}"#.utf8))
            _ = try await api.createInsurancePolicy("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/insurance-claims") { api, key in
            let body = try JSONDecoder().decode(InsuranceClaimCreate.self, from: Data(#"{"member_id":"m","description":"W2B claim","service_date":"2026-10-16"}"#.utf8))
            _ = try await api.createInsuranceClaim("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/medical-expenses") { api, key in
            let body = try JSONDecoder().decode(MedicalExpenseCreate.self, from: Data(#"{"member_id":"m","expense_date":"2026-10-16","amount":12.5,"paid_to":"W2B clinic"}"#.utf8))
            _ = try await api.createMedicalExpense("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/genetic-variants") { api, key in
            let body = try JSONDecoder().decode(GeneticVariantCreate.self, from: Data(#"{"member_id":"m","gene":"HFE"}"#.utf8))
            _ = try await api.createGeneticVariant("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/pregnancies") { api, key in
            let body = try JSONDecoder().decode(PregnancyCreate.self, from: Data(#"{"member_id":"m","due_date":"2027-05-01"}"#.utf8))
            _ = try await api.createPregnancy("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/measurement-annotations") { api, key in
            let body = try JSONDecoder().decode(MeasurementAnnotationCreate.self, from: Data(#"{"member_id":"m","metric_type":"weight","at":"2026-10-16T08:15:00Z","note":"Fictional"}"#.utf8))
            _ = try await api.createAnnotation("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/food-catalog") { api, key in
            let body = try JSONDecoder().decode(FoodCatalogCreate.self, from: Data(#"{"name":"W2B food","calories":100}"#.utf8))
            _ = try await api.createFood("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/meal-presets") { api, key in
            let body = try JSONDecoder().decode(MealPresetCreate.self, from: Data(#"{"name":"W2B meal","nutrients":{}}"#.utf8))
            _ = try await api.createMealPreset("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/exercise-catalog") { api, key in
            let body = try JSONDecoder().decode(ExerciseCatalogItemOut.self, from: Data(#"{"id":"x","name":"W2B exercise","measurement_type":"duration"}"#.utf8))
            _ = try await api.createExercise("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/workout-routines") { api, key in
            let body = try JSONDecoder().decode(RoutineCreate.self, from: Data(#"{"name":"W2B routine","exercises":[]}"#.utf8))
            _ = try await api.createRoutine("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/workout-plans") { api, key in
            let body = try JSONDecoder().decode(WorkoutPlanCreate.self, from: Data(#"{"name":"W2B plan","days":[]}"#.utf8))
            _ = try await api.createWorkoutPlan("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/supplement-catalog") { api, key in
            let body = try JSONDecoder().decode(SupplementCatalogCreate.self, from: Data(#"{"name":"W2B supplement","kind":"supplement"}"#.utf8))
            _ = try await api.createSupplementCatalog("f", idempotencyKey: key, body)
        },
        Create(path: "/families/f/report-templates") { api, key in
            let body = try JSONDecoder().decode(ReportTemplateCreate.self, from: Data(#"{"member_id":"m","name":"W2B report","sections":[]}"#.utf8))
            _ = try await api.createReportTemplate("f", idempotencyKey: key, body)
        },
        Create(path: "/connections/f/copy-routine") { api, key in
            let body = try JSONDecoder().decode(RoutineCopy.self, from: Data(#"{"routine_id":"r"}"#.utf8))
            _ = try await api.copyRoutine("f", familyId: "f", idempotencyKey: key, body)
        },

        // Offline-queue kinds (QUEUE_KINDS; the workout goes through replayQuickLog).
        Create(path: "/families/f/measurements") { api, key in
            _ = try await api.createMeasurement("f", idempotencyKey: key,
                                                bodyJson: #"{"member_id":"m","metric_type":"weight","value":70}"#)
        },
        Create(path: "/families/f/doses") { api, key in
            _ = try await api.createDose("f", idempotencyKey: key, DoseLogCreate(member_id: "m", name: "Ibuprofen"))
        },
        Create(path: "/families/f/sleep-entries") { api, key in
            _ = try await api.createSleep("f", idempotencyKey: key, SleepEntryCreate(member_id: "m", night_of: "2026-09-23"))
        },
        Create(path: "/families/f/supplements/s/log") { api, key in
            _ = try await api.logSupplement("f", "s", idempotencyKey: key, SupplementIntakeCreate())
        },
        Create(path: "/families/f/newborn-logs") { api, key in
            _ = try await api.createNewbornLog("f", idempotencyKey: key,
                                               NewbornLogCreate(member_id: "m", kind: "feed", started_at: "2026-09-23T08:00:00Z"))
        },
        Create(path: "/families/f/episodes") { api, key in
            _ = try await api.createEpisode("f", idempotencyKey: key,
                                            EpisodeCreate(member_id: "m", started_at: "2026-09-23T08:00:00Z", kind: "migraine"))
        },
        Create(path: "/families/f/daily-checkins") { api, key in
            _ = try await api.createCheckin("f", idempotencyKey: key, DailyCheckinCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Create(path: "/families/f/stand-tests") { api, key in
            _ = try await api.createStandTest("f", idempotencyKey: key,
                                              StandTestCreate(member_id: "m", taken_at: "2026-09-23T08:00:00Z", supine_hr: 60))
        },
        Create(path: "/families/f/intimacy-log") { api, key in
            _ = try await api.logIntimacy("f", idempotencyKey: key, IntimacyLogCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Create(path: "/families/f/pregnancy-logs") { api, key in
            _ = try await api.createPregnancyLog("f", idempotencyKey: key,
                                                 PregnancyLogCreate(pregnancy_id: "p", kind: "kick", started_at: "2026-09-23T08:00:00Z"))
        },
        Create(path: "/families/f/food-entries") { api, key in
            _ = try await api.logFood("f", idempotencyKey: key,
                                      FoodEntryCreate(member_id: "m", logged_on: "2026-09-23", name: "Apple", nutrients: Nutrients()))
        },
        Create(path: "/families/f/meal-presets/p/log") { api, key in
            _ = try await api.logMealPreset("f", "p", idempotencyKey: key, MealPresetLog(member_id: "m", logged_on: "2026-09-23"))
        },
        Create(path: "/families/f/cycle-logs") { api, key in
            _ = try await api.logCycle("f", idempotencyKey: key, CycleLogCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Create(path: "/families/f/journal-entries") { api, key in
            _ = try await api.upsertJournalEntry("f", idempotencyKey: key,
                                                 JournalEntryUpsert(member_id: "m", entry_date: "2026-09-23", text: "Slept well"))
        },
        // Form creates (FORM_KINDS).
        Create(path: "/families/f/members") { api, key in
            _ = try await api.createMember("f", idempotencyKey: key, FamilyMemberCreate(display_name: "Ada"))
        },
        Create(path: "/families/f/records") { api, key in
            _ = try await api.createRecord("f", idempotencyKey: key,
                                           RecordCreate(member_id: "m", record_type: "condition", title: "Asthma"))
        },
        Create(path: "/families/f/supplements") { api, key in
            _ = try await api.addSupplement("f", idempotencyKey: key, SupplementCreate(member_id: "m", name: "Vitamin D"))
        },
        Create(path: "/families/f/relationships") { api, key in
            _ = try await api.createRelationship("f", idempotencyKey: key,
                                                 RelationshipCreate(from_member_id: "a", to_member_id: "b", relation_type: "parent"))
        },
        Create(path: "/families/f/events") { api, key in
            _ = try await api.createEvent("f", idempotencyKey: key,
                                          EventCreate(member_id: "m", scheduled_for: "2026-09-24", title: "GP"))
        },
        Create(path: "/families/f/events/e/resolve") { api, key in
            _ = try await api.resolveEvent("f", "e", idempotencyKey: key, EventResolve(status: "completed", scheduled_for: "2026-09-01"))
        },
        Create(path: "/families/f/treatment-cycles") { api, key in
            _ = try await api.createTreatmentCycle("f", idempotencyKey: key, TreatmentCycleCreate(
                member_id: "m", regimen: "FOLFOX", started_on: "2026-09-01", cycle_length_days: 14
            ))
        },
        Create(path: "/families/f/lab-panels") { api, key in
            _ = try await api.createLabPanel("f", idempotencyKey: key, LabPanelCreate(
                member_id: "m", panel_type: "cbc", panel_name: "Full blood count", collected_on: "2026-09-23"
            ))
        },
        Create(path: "/families/f/immunizations") { api, key in
            _ = try await api.createImmunization("f", idempotencyKey: key, ImmunizationCreate(member_id: "m", vaccine_code: "MMR"))
        },
        Create(path: "/families/f/documents") { api, key in
            _ = try await api.uploadDocument("f", "m", "other", nil, nil, idempotencyKey: key,
                                             MultipartPart(name: "file", filename: "note.txt", contentType: "text/plain",
                                                           data: Data("hello".utf8)))
        },
        // The three remaining uploads send the frozen attempt's key.
        Create(path: "/families/f/collections") { api, key in
            _ = try await api.uploadCollection("f", "m", "Study", "imaging", nil, idempotencyKey: key,
                                               [MultipartPart(name: "files", filename: "slice.dcm", contentType: "application/dicom",
                                                              data: Data("slice".utf8))])
        },
        Create(path: "/families/f/meal-photos") { api, key in
            _ = try await api.uploadMealPhoto("f", "m", "2026-10-20", "breakfast", idempotencyKey: key,
                                              MultipartPart(name: "file", filename: "meal.jpg", contentType: "image/jpeg",
                                                            data: Data("jpeg".utf8)))
        },
        Create(path: "/families/f/workout-sessions/import") { api, key in
            _ = try await api.importWorkoutRoute("f", "m", idempotencyKey: key,
                                                 MultipartPart(name: "file", filename: "walk.gpx", contentType: "application/gpx+xml",
                                                               data: Data("<gpx/>".utf8)))
        },
        Create(path: "/families/f/members/m/intake-submissions") { api, key in
            _ = try await api.submitIntake("f", "m", idempotencyKey: key, IntakeSubmissionCreate(answers: IntakeAnswers()))
        },
        Create(path: "/families/f/voice-intent/apply") { api, key in
            _ = try await api.voiceIntentApply("f", idempotencyKey: key, VoiceApplyRequest(kind: "measurement", member_id: "m"))
        },
        Create(path: "/units/f/invitations") { api, key in
            _ = try await api.inviteMember("f", idempotencyKey: key, InvitationCreate(email: "ada@example.com"))
        },
    ]

    func testEveryKeyedCreateSendsItsKeyAndOnlyItsKey() async {
        for create in creates {
            AuthStubURLProtocol.reset()
            try? await create.send(api, "form-key-0001")
            let keyed = AuthStubURLProtocol.requests.filter { $0.url?.path == create.path }
            XCTAssertEqual(1, keyed.count, create.path)
            XCTAssertEqual("form-key-0001", keyed.first?.value(forHTTPHeaderField: "Idempotency-Key"), create.path)

            AuthStubURLProtocol.reset()
            try? await create.send(api, nil)
            let unkeyed = AuthStubURLProtocol.requests.filter { $0.url?.path == create.path }
            XCTAssertEqual(1, unkeyed.count, create.path)
            XCTAssertNil(unkeyed.first?.value(forHTTPHeaderField: "Idempotency-Key"), create.path)
        }
    }

    /// A 401 re-send is the SAME attempt, so it carries the same key. A fresh key on
    /// the retry would let an attempt whose first send already landed create a second person.
    func testARefreshRetryResendsTheSameKey() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 200, contentType: "application/json",
                             body: #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"#)
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer new-access" {
                return .init(status: 201, contentType: "application/json", body: #"{"id":"m-1","display_name":"Ada"}"#)
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }

        _ = try? await api.createMember("f", idempotencyKey: "form-key-0002", FamilyMemberCreate(display_name: "Ada"))

        let sends = AuthStubURLProtocol.requests.filter { $0.url?.path == "/families/f/members" }
        XCTAssertEqual(["Bearer old-access", "Bearer new-access"], sends.map { $0.value(forHTTPHeaderField: "Authorization") ?? "" })
        XCTAssertEqual(["form-key-0002", "form-key-0002"], sends.map { $0.value(forHTTPHeaderField: "Idempotency-Key") ?? "" })
    }
}
