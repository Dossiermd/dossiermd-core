import SwiftUI
import XCTest
@testable import DossierMD

/// A read that failed is never shown as "none", as a start form or as a prediction, on any screen
/// that states a fact about a person. TWIN: Android FailedReadEmptyStateTest.kt.
@MainActor final class FailedReadEmptyStateTests: XCTestCase {
    private var fixture: VMFixture!

    // A refusal, not a 5xx: an unreachable server would mark the whole app offline.
    private let refused = RecoveryURLProtocol.Reply(status: 400, body: #"{"detail":"Not now"}"#)
    private let empty = RecoveryURLProtocol.Reply(body: "[]")

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/members", .init(body: #"""
        [{"id":"member-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","sex":"male","birth_date":"2024-03-01","journal_visibility":"private"}]
        """#))
        for path in ["/supplements", "/supplement-intakes", "/records", "/events", "/measurements", "/measurements/summary", "/sleep",
                     "/assessments", "/metric-ranges", "/cycle-logs", "/pregnancies", "/pregnancy-logs", "/links"] {
            RecoveryURLProtocol.route(path, empty)
        }
        RecoveryURLProtocol.route("/cycle-preference", .init(body: #"{"member_id":"member-1"}"#))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func session() throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert Ellison").utf8))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                       featureFlags: ["pregnancy": true, "documents": true], role: "owner", flagResolution: .resolved)
    }

    private func has(_ host: DecimalFormHost<AnyView>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    private func unread(_ subject: String) -> String { "We can't tell you about \(subject) yet" }

    // MARK: Me

    private func me(_ given: Session? = nil, vm: MainViewModel? = nil) throws -> DecimalFormHost<AnyView> {
        let vm = vm ?? MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let session = try given ?? session()
        return DecimalFormHost(AnyView(MeScreen(vm: vm, session: session, onOpenPerson: { _ in },
            onOpenMedications: { _ in }, onOpenSupplements: { _ in }, onOpenAllergies: { _ in },
            onOpenCalendar: { _ in }, onOpenMeasurements: { _ in }, onOpenHistory: { _ in },
            onOpenDocuments: { _ in }, onOpenImmunizations: { _ in }, onOpenDashboard: {})
            .environment(\.currentFeatureSession, { session })))
    }

    func testMeNeverReportsAFailedReadAsNothingRecorded() async throws {
        for path in ["/supplements", "/records", "/events", "/measurements"] { RecoveryURLProtocol.route(path, refused) }
        let host = try me()
        defer { host.close() }
        try await host.waitFor {
            ["your medications", "your supplements", "your calendar", "your allergies"].allSatisfy { self.has(host, self.unread($0)) }
                && self.has(host, LIST_READ_ERROR)
        }
        for claim in ["No active medications.", "No active supplements.", "Nothing scheduled.", "None recorded.", "No readings yet."] {
            XCTAssertFalse(has(host, claim), claim)
        }
    }

    /// Setting up a phrase, a passkey or an authenticator app needs a connection.
    func testMeOffersNoAccountSetUpWhileOffline() async throws {
        var profile = try session().me
        profile.mfa_enrolled = false
        profile.recovery_phrase_needed = ["family-1"]
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let host = try me(Session(me: profile, activeFamilyId: "family-1", selfMemberId: "member-1", role: "owner", flagResolution: .resolved), vm: vm)
        defer { host.close() }
        // A finished restore puts the app online, so it must not land after `markOffline` below.
        try await host.waitFor { if case .LoggedIn = vm.auth { return true } else { return false } }
        try await host.waitFor { self.has(host, RECOVERY_PROMPT_TITLE) && self.has(host, MFA_PROMPT_TITLE) }

        let clock = Date()
        OfflineState.shared.now = { clock } // an answered read cannot end the offline state
        defer { OfflineState.shared.now = { Date() } }
        OfflineState.shared.markOffline(nil)
        try await host.waitFor { !self.has(host, RECOVERY_PROMPT_TITLE) && !self.has(host, MFA_PROMPT_TITLE) }

        // Again at each check: a read answered from the saved copy marks the app offline when it ends,
        // which can be after the first call, and the stopped clock would keep it there.
        try await host.waitFor {
            OfflineState.shared.markOnline()
            return self.has(host, RECOVERY_PROMPT_TITLE) && self.has(host, MFA_PROMPT_TITLE)
        }
    }

    func testMeRetryReadsAgainAndAnEmptyAnswerKeepsItsCopy() async throws {
        RecoveryURLProtocol.route("/records", refused)
        let host = try me()
        defer { host.close() }
        try await host.waitFor { self.has(host, self.unread("your allergies")) && self.has(host, "No active medications.") }
        RecoveryURLProtocol.route("/records", empty)
        try await host.activate("Try again")
        // Every card reads again, and they answer in any order.
        try await host.waitFor {
            ["None recorded.", "No active supplements.", "Nothing scheduled."].allSatisfy { self.has(host, $0) }
        }
        XCTAssertFalse(has(host, unread("your allergies")))
    }

    func testMeFailedRosterDoesNotInviteAFirstPerson() async throws {
        RecoveryURLProtocol.route("/members", refused)
        let host = try me()
        defer { host.close() }
        try await host.waitFor { self.has(host, LIST_READ_ERROR) }
        XCTAssertFalse(has(host, "Add a person to get started."))
    }

    // MARK: Allergies

    private func allergies() throws -> DecimalFormHost<AnyView> {
        let session = try session()
        return DecimalFormHost(AnyView(AllergiesScreen(repo: fixture.repository, session: session, preselectMemberId: "member-1")
            .environment(\.currentFeatureSession, { session })))
    }

    func testAllergiesNeverReportAFailedReadAsNoneKnown() async throws {
        RecoveryURLProtocol.route("/records", refused)
        let host = try allergies()
        defer { host.close() }
        try await host.waitFor { self.has(host, self.unread("this person's allergies")) }
        XCTAssertFalse(has(host, "No known allergies"))
        RecoveryURLProtocol.route("/records", empty)
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "No known allergies or intolerances") }
    }

    /// A saved copy that stopped at its size limit has lost its oldest rows: it is shown, and proves no absence.
    /// TWIN: Android AllRecordsScreensTest.
    func testAllergiesAndMeNeverSayNoneFromACopyThatMayBeIncomplete() async throws {
        RecoveryURLProtocol.route("/records", .init(status: 503, body: "{}"))
        fixture.vault.setActiveScope("user-1", "family-1")
        func save(_ type: String, ended: String = "null") {
            let row = #"{"id":"r","member_id":"member-1","record_type":"\#(type)","title":"Penicillin","ended_on":\#(ended)}"#
            fixture.vault.write("user-1", "family-1", VaultDatasets.RECORDS, #"{"rows":[\#(row)],"complete":false}"#)
        }
        save("visit")
        let none = try allergies()
        defer { none.close() }
        try await none.waitFor { self.has(none, EMERGENCY_INCOMPLETE) }
        XCTAssertFalse(has(none, "No known allergies"))
        save("allergy", ended: #""2020-01-01""#)
        let past = try allergies()
        defer { past.close() }
        try await past.waitFor { self.has(past, "Penicillin") && self.has(past, EMERGENCY_INCOMPLETE) }
        XCTAssertFalse(has(past, "None active."))
        save("allergy")
        let some = try allergies()
        defer { some.close() }
        try await some.waitFor { self.has(some, EMERGENCY_INCOMPLETE) && self.has(some, "Penicillin") }
        let profile = try me()
        defer { profile.close() }
        try await profile.waitFor { self.has(profile, EMERGENCY_INCOMPLETE) && self.has(profile, "Penicillin") }
        XCTAssertFalse(has(profile, "None recorded."))
    }

    // MARK: Cycle

    private let period = RecoveryURLProtocol.Reply(body: #"[{"id":"c1","member_id":"member-1","logged_on":"\#(dayFromNow(-5))","flow":"medium"}]"#)

    private func cycle() throws -> DecimalFormHost<AnyView> {
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        return DecimalFormHost(AnyView(CycleScreen(vm: vm, session: try session(), preselectMemberId: "member-1")))
    }

    func testCycleFailedHistoryWithholdsTheStatusAndItsRetryReads() async throws {
        RecoveryURLProtocol.route("/cycle-logs", refused, empty)
        let host = try cycle()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Your cycle history could not be loaded") }
        for claim in ["Log your most recent period", "Log a few periods", "No entries yet"] { XCTAssertFalse(has(host, claim), claim) }
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "Log your most recent period") && self.has(host, "No entries yet") }
    }

    func testCycleFailedSettingsWithholdsThePredictionAndTheForm() async throws {
        RecoveryURLProtocol.route("/cycle-logs", period)
        RecoveryURLProtocol.route("/cycle-preference", refused)
        let host = try cycle()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Your pregnancies or cycle settings could not be loaded") }
        try await host.waitFor { self.has(host, "Your last logged period started") }
        try await host.waitFor { self.has(host, self.unread("your cycle settings")) }
        XCTAssertFalse(has(host, "Cycle insights"))
    }

    func testCycleFailedPregnanciesGivesNoCycleDay() async throws {
        RecoveryURLProtocol.route("/cycle-logs", period)
        RecoveryURLProtocol.route("/pregnancies", refused)
        let host = try cycle()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Your pregnancies or cycle settings could not be loaded") }
        XCTAssertFalse(has(host, "Your last logged period started"))
    }

    func testCycleFailedRemindersDoNotOfferANewOne() async throws {
        RecoveryURLProtocol.route("/events", refused)
        let host = try cycle()
        defer { host.close() }
        try await host.waitFor { self.has(host, self.unread("your cycle reminders")) }
        XCTAssertFalse(has(host, "Remind me daily"))
    }

    // MARK: Growth, Pregnancy

    func testGrowthFailedReadingsDoNotClaimNoneInRange() async throws {
        RecoveryURLProtocol.route("/measurements", refused, empty)
        let host = DecimalFormHost(AnyView(GrowthScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, "This person's growth readings could not be loaded") }
        XCTAssertFalse(has(host, "readings in range yet"))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "readings in range yet") }
    }

    // The saved copy holds only recent readings. TWIN: Android OnlyRecentReadingsTest.kt.
    private func goOffline(birthDate: String) {
        let member = #"[{"id":"member-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_date":"\#(birthDate)","journal_visibility":"private"}]"#
        fixture.vault.setActiveScope("user-1", "family-1")
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEMBERS, member)
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEASUREMENTS, "[]")
        OfflineState.shared.markOffline(nil)
    }

    func testGrowthOfflineNeverTellsAnAdultThatThereAreNoChildhoodReadings() async throws {
        goOffline(birthDate: "1984-03-01")
        let host = DecimalFormHost(AnyView(GrowthScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, "Growth curves stop at age 20. \(ONLY_RECENT_READINGS)") }
        XCTAssertFalse(has(host, "there are no readings"))
    }

    func testGrowthOfflineSpeaksOnlyOfThisDeviceForAChild() async throws {
        goOffline(birthDate: "2024-03-01")
        let host = DecimalFormHost(AnyView(GrowthScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, "readings saved on this device.") }
        XCTAssertTrue(has(host, ONLY_RECENT_READINGS))
        XCTAssertFalse(has(host, "in range yet"))
    }

    func testMeasurementTableOfflineNeverSaysNoReadings() async throws {
        goOffline(birthDate: "1984-03-01")
        ActivePerson.shared.memberId = "member-1"
        defer { ActivePerson.shared.memberId = nil }
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let host = DecimalFormHost(AnyView(MeasurementDataScreen(vm: vm, session: try session())))
        defer { host.close() }
        try await host.waitFor { self.has(host, ONLY_RECENT_READINGS) }
        XCTAssertFalse(has(host, "No readings."))
    }

    func testGrowthFailedRosterDoesNotAskForABirthDate() async throws {
        RecoveryURLProtocol.route("/members", refused)
        let host = DecimalFormHost(AnyView(GrowthScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, LIST_READ_ERROR) }
        XCTAssertFalse(has(host, "Add this person's date of birth"))
    }

    func testPregnancyFailedReadDoesNotOfferTheStartForm() async throws {
        RecoveryURLProtocol.route("/pregnancies", refused, empty)
        let host = DecimalFormHost(AnyView(PregnancyScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, "This person's pregnancy record could not be read") }
        XCTAssertFalse(has(host, "Start tracking"))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "Start tracking") }
    }

    func testPregnancyFailedLogsAreNotNoLogsYet() async throws {
        RecoveryURLProtocol.route("/pregnancies", .init(body: #"[{"id":"p1","member_id":"member-1","due_date":"\#(dayFromNow(100))","started_on":"\#(dayFromNow(-180))","active":true}]"#))
        RecoveryURLProtocol.route("/pregnancy-logs", refused, empty)
        let host = DecimalFormHost(AnyView(PregnancyScreen(repo: fixture.repository, session: try session(), preselectMemberId: "member-1")))
        defer { host.close() }
        try await host.waitFor { self.has(host, "Recent logs could not be loaded.") }
        XCTAssertFalse(has(host, "No logs yet."))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "No logs yet.") }
    }

    // MARK: Connections

    func testConnectionFailedLinksAreNotNoPeopleLinked() async throws {
        RecoveryURLProtocol.route("/connection-code", .init(body: #"{"exists":false}"#))
        RecoveryURLProtocol.route("/connections", .init(body: #"[{"id":"conn-1","status":"accepted","direction":"outgoing","other_family_id":"family-2","other_family_name":"The Lowes"}]"#))
        RecoveryURLProtocol.route("/links", refused, empty)
        RecoveryURLProtocol.route("/members", refused)
        let host = DecimalFormHost(AnyView(ConnectionsScreen(repo: fixture.repository, session: try session())))
        defer { host.close() }
        try await host.waitFor { self.has(host, "The people linked on this connection could not be loaded.") }
        XCTAssertFalse(has(host, "No people linked yet."))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "No people linked yet.") }
        try await host.activate("Manage links")
        try await host.waitFor { self.has(host, self.unread("your people")) }
    }

    // MARK: Person

    private func person(birthYear: Int? = nil, emergencyProfile: EmergencyProfile? = nil,
                        flagResolution: FlagResolution = .resolved) throws -> DecimalFormHost<AnyView> {
        var held = try self.session()
        held.flagResolution = flagResolution
        let session = held
        return DecimalFormHost(AnyView(PersonHealthSections(repo: fixture.repository, session: session,
            currentSession: { session }, memberId: "member-1", memberName: "Robert Ellison", editable: true, actions: ActionWrites(),
            onOpenCollection: { _ in }, onOpenSleep: {}, onOpenCycle: {}, onOpenNutrition: {}, onOpenExercise: {},
            onOpenMeasurements: {}, onOpenLabs: {}, labsEnabled: false, birthYear: birthYear, emergencyProfile: emergencyProfile)))
    }

    func testTheEmergencyCardWaitsForThePersonsProfile() async throws {
        let unread = try person()
        defer { unread.close() }
        try await unread.waitFor { self.has(unread, "Allergies & intolerances") }
        XCTAssertFalse(has(unread, "Share as text"))

        let row = try JSONDecoder().decode(MemberDto.self, from: Data(
            #"{"id":"member-1","display_name":"Robert Ellison","is_self":true,"blood_type":"O-","journal_visibility":"private"}"#.utf8))
        let read = try person(emergencyProfile: EmergencyProfile(memberId: "member-1", member: row, roster: nil))
        defer { read.close() }
        try await read.waitFor { self.has(read, "Share as text") }
        XCTAssertFalse(has(read, "Saved copy"))

        // Offline the row comes from the saved roster, and the card says so.
        let saved = ReadObservation()
        saved.record(failure: ReadFailure(kind: .connection))
        let roster = ObservedRead(value: [row], observation: saved)
        XCTAssertNil(EmergencyProfile(memberId: "member-9", member: nil, roster: roster))
        XCTAssertNil(EmergencyProfile(memberId: "member-1", member: row, roster: roster)?.observation)
        XCTAssertNil(EmergencyProfile(memberId: "member-2", member: row, roster: nil), "another person's row")
        let linked = try JSONDecoder().decode(MemberDto.self, from: Data(
            #"{"id":"member-3","display_name":"Rosa Ellison","is_self":false,"linked_unit_name":"Rosa's family","journal_visibility":"private"}"#.utf8))
        XCTAssertNil(EmergencyProfile(memberId: "member-3", member: nil, roster: ObservedRead(value: [linked], observation: saved)))
        let offline = try person(emergencyProfile: EmergencyProfile(memberId: "member-1", member: nil, roster: roster))
        defer { offline.close() }
        try await offline.waitFor { self.has(offline, "Saved copy") }
    }

    func testPersonSummariesNeverReportAFailedReadAsNothingLogged() async throws {
        for path in ["/sleep", "/food-entries", "/workouts", "/documents", "/collections"] {
            RecoveryURLProtocol.route(path, refused)
        }
        let host = try person()
        defer { host.close() }
        try await host.waitFor {
            ["this person's sleep", "this person's food diary", "this person's workouts", "this person's documents"]
                .allSatisfy { self.has(host, self.unread($0)) }
        }
        for claim in ["No sleep logged", "Nothing logged yet", "No workouts logged yet.", "No documents yet."] {
            XCTAssertFalse(has(host, claim), claim)
        }
    }

    func testPersonDocumentsWithOneFailedHalfAreMarkedIncomplete() async throws {
        RecoveryURLProtocol.route("/documents", .init(body: #"[{"id":"doc-1","member_id":"member-1","filename":"letter.pdf","content_type":"application/pdf","document_type":"letter","scan_status":"clean"}]"#))
        RecoveryURLProtocol.route("/collections", refused)
        let host = try person()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Some of this person's documents could not be loaded, so this list is incomplete.") }
        XCTAssertTrue(has(host, "letter.pdf"))
    }

    func testPersonCycleCardGivesNoCycleDayWithoutThePregnancies() async throws {
        RecoveryURLProtocol.route("/cycle-logs", period)
        RecoveryURLProtocol.route("/pregnancies", refused)
        let host = try person()
        defer { host.close() }
        try await host.waitFor { self.has(host, "This person's cycle summary couldn't be loaded.") }
        XCTAssertFalse(has(host, "Last entry"))
    }

    func testPersonCycleCardIsPausedAfterAPregnancyUntilThePeriodReturns() async throws {
        RecoveryURLProtocol.route("/cycle-logs", .init(body: #"[{"id":"c1","member_id":"member-1","logged_on":"\#(dayFromNow(-300))","flow":"medium"}]"#))
        RecoveryURLProtocol.route("/pregnancies", .init(body: #"[{"id":"p1","member_id":"member-1","started_on":"2026-01-01","active":false,"ended_on":"\#(dayFromNow(-20))"}]"#))
        let host = try person()
        defer { host.close() }
        try await host.waitFor { self.has(host, "predictions paused") }
    }

    /// The Assessments section may hold a questionnaire's warning, so only a known "off" hides it.
    func testPersonKeepsAssessmentsWhenTheFeatureFlagsCantBeRead() async throws {
        RecoveryURLProtocol.route("/questionnaire-catalog", .init(body:
            #"{"questionnaires":[],"crisis_resources":{"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Fixture help"}}"#))
        let unread = try person(flagResolution: .error)
        defer { unread.close() }
        try await unread.waitFor { self.has(unread, "No assessments yet") }

        let off = try person()
        defer { off.close() }
        try await off.waitFor { self.has(off, "Allergies & intolerances") }
        XCTAssertFalse(has(off, "No assessments yet"))
    }

    func testCaregiverOverviewNamesEachFailedReadAndKeepsTheOthers() async throws {
        RecoveryURLProtocol.route("/records", refused)
        RecoveryURLProtocol.route("/assessments", refused)
        let host = try person(birthYear: 1940)
        defer { host.close() }
        try await host.waitFor {
            self.has(host, self.unread("this person's falls and incidents"))
                && self.has(host, self.unread("this person's function screens"))
                && self.has(host, "None scheduled") && self.has(host, "0 active")
        }
        XCTAssertFalse(has(host, "Falls / incidents (6 mo)"))
    }

    func testAFailedRecordsReadNeverWidensThePickedConditions() {
        let picked: Set<String> = ["condition-1"]
        XCTAssertEqual(keptConditionSelection(picked, records: .failed("no"), []), picked)
        XCTAssertEqual(keptConditionSelection(picked, records: .loading, []), picked)
        // A saved copy can be older than the condition; a live read that no longer offers it drops it.
        func read(_ live: Bool) -> LoadState<RecordsRead> {
            let observation = ReadObservation()
            if !live { observation.record(failure: ReadFailure(kind: .connection), syncedAt: 1) }
            return .loaded(RecordsRead(rows: [], complete: true, observation: observation))
        }
        XCTAssertEqual(keptConditionSelection(picked, records: read(false), []), picked)
        XCTAssertEqual(keptConditionSelection(picked, records: read(true), []), [])
        // Nor does a read that left the private entries out: the condition can be one of them.
        let leftOut = ReadObservation()
        leftOut.recordPrivateLeftOut()
        XCTAssertEqual(keptConditionSelection(picked, records: .loaded(RecordsRead(rows: [], complete: true, observation: leftOut)), []), picked)
    }

    /// The targets editor saves the whole record, so it never opens on defaults over an unread goal.
    func testTargetsCannotBeEditedUntilTheSavedOnesAreRead() async throws {
        RecoveryURLProtocol.route("/food-entries", empty)
        RecoveryURLProtocol.route("/nutrition-goal", refused)
        let host = DecimalFormHost(ScrollView {
            NutrientsCard(repo: fixture.repository, familyId: "family-1", memberId: "member-1", country: "GB",
                          day: today(), zone: "UTC", imperial: false, editable: true)
        })
        defer { host.close() }
        func targetsUsable() -> Bool {
            host.accessibleObjects.contains { $0.accessibilityLabel == "Targets" && $0.accessibilityTraits.contains(.button)
                && !$0.accessibilityTraits.contains(.notEnabled) }
        }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains("Couldn't load your targets.") == true } }
        XCTAssertFalse(targetsUsable())
        RecoveryURLProtocol.route("/nutrition-goal", .init(body: #"{"member_id":"member-1","calorie_target":1800}"#))
        try await host.activate("Try again")
        try await host.waitFor { targetsUsable() }
    }

    // MARK: the read helpers

    func testAPairIsKnownOnlyWhenBothReadsLandedAndAFailureOutranksAPendingRead() {
        let known = LoadState<Int>.loaded(1), pending = LoadState<Int>.loading, failed = LoadState<Int>.failed("no")
        XCTAssertEqual(zipKnown(known, known).value.map { $0.0 + $0.1 }, 2)
        XCTAssertTrue(zipKnown(known, pending).isLoading)
        XCTAssertEqual(zipKnown(pending, failed).error, "no")
        XCTAssertEqual(zipKnown(failed, pending).error, "no")
        XCTAssertEqual(known.map { "\($0)" }.value, "1")
        XCTAssertEqual(failed.map { "\($0)" }.error, "no")
    }
}

private func dayFromNow(_ offset: Int64) -> String { addDays(today(), offset) }
