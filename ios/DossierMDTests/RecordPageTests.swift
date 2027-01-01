import SwiftUI
import XCTest
@testable import DossierMD

/// The record page, its "Linked documents" panel, the "Linked records" card and the condition chips
/// on a person's Documents card, as drawn. "None" shows only after a read landed: a failed or
/// pending read never says it. TWIN: Android RecordPageTest.kt.
@MainActor final class RecordPageTests: XCTestCase {
    private var fixture: VMFixture!
    private var opened: [String] = []

    private let recordPath = "/records/condition-1"
    private let linksPath = "/records/condition-1/document-links"
    // A refusal, not a 5xx: an unreachable server would mark the whole app offline.
    private let refused = RecoveryURLProtocol.Reply(status: 400, body: #"{"detail":"Not now"}"#)
    private let linkedRecordsError = emergencySectionError("linked records")

    private static let asthma = #"{"id":"condition-1","member_id":"member-1","record_type":"condition","title":"Asthma","body":"Worse in winter","date_precision":"year","occurred_year":2015,"occurred_on_approximate":true}"#
    private static let migraine = #"{"id":"condition-2","member_id":"member-1","record_type":"condition","title":"Migraine"}"#
    private static let surgery = #"{"id":"procedure-1","member_id":"member-1","record_type":"procedure","title":"Appendectomy"}"#
    private static let othersAsthma = #"{"id":"condition-9","member_id":"member-2","record_type":"condition","title":"Asthma"}"#
    private static let letter = #"{"id":"letter-1","member_id":"member-1","filename":"Clinic letter.pdf","content_type":"application/pdf","document_type":"letter","document_date":"2026-09-01","scan_status":"clean","linked_record_ids":["condition-1"]}"#
    private static let scan = #"{"id":"scan-1","member_id":"member-1","filename":"Head scan.pdf","content_type":"application/pdf","document_type":"imaging","document_date":"2026-08-01","scan_status":"clean"}"#
    private static let slice = #"{"id":"slice-1","member_id":"member-1","collection_id":"study-1","filename":"slice-1.dcm","content_type":"application/dicom","document_type":"imaging","scan_status":"clean"}"#
    private static let study = #"{"id":"study-1","member_id":"member-1","name":"Chest CT","document_type":"imaging","document_count":2}"#

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        opened = []
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]"#))
        for path in ["/supplements", "/supplement-intakes", "/events", "/measurements", "/sleep", "/assessments",
                     "/metric-ranges", "/cycle-logs", "/pregnancies", "/collections", "/food-entries", "/workouts"] {
            RecoveryURLProtocol.route(path, .init(body: "[]"))
        }
        RecoveryURLProtocol.route(recordPath, .init(body: Self.asthma))
        RecoveryURLProtocol.route(linksPath, .init(body: #"{"documents":[\#(Self.letter),\#(Self.slice)],"collections":[\#(Self.study)]}"#))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func session(documents: Bool = true) throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert Ellison").utf8))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                       featureFlags: ["documents": documents], role: "owner", flagResolution: .resolved)
    }

    private func labels(_ host: DecimalFormHost<AnyView>) -> [String] {
        host.accessibleObjects.compactMap(\.accessibilityLabel)
    }

    private func has(_ host: DecimalFormHost<AnyView>, _ text: String) -> Bool {
        labels(host).contains { $0.contains(text) }
    }

    private func assertAbsent(_ host: DecimalFormHost<AnyView>, _ texts: String..., line: UInt = #line) {
        for text in texts { XCTAssertFalse(has(host, text), text, line: line) }
    }

    /// The button a row or chip reads as: a row's label is its title, then its subtitle.
    private func button(_ host: DecimalFormHost<AnyView>, _ title: String) -> NSObject? {
        host.accessibleObjects.first {
            $0.accessibilityTraits.contains(.button) && ($0.accessibilityLabel ?? "").hasPrefix(title)
        }
    }

    private func tap(_ host: DecimalFormHost<AnyView>, _ title: String, line: UInt = #line) throws {
        XCTAssertTrue(try XCTUnwrap(button(host, title), title, line: line).accessibilityActivate(), title, line: line)
    }

    private func isSelected(_ host: DecimalFormHost<AnyView>, _ chip: String) -> Bool {
        button(host, chip)?.accessibilityTraits.contains(.selected) == true
    }

    // MARK: The record page and its linked documents

    private func recordPage(documents: Bool = true) throws -> DecimalFormHost<AnyView> {
        let session = try session(documents: documents)
        return DecimalFormHost(AnyView(RecordDetailScreen(repo: fixture.repository, session: session, recordId: "condition-1",
            onOpenDocument: { self.opened.append("document \($0)") },
            onOpenCollection: { self.opened.append("collection \($0)") })
            .environment(\.currentFeatureSession, { session })))
    }

    func testRecordPageShowsTheRecordAndOpensItsLinkedDocuments() async throws {
        let host = try recordPage()
        defer { host.close() }
        try await host.waitFor {
            ["Asthma", "Robert Ellison", "Condition", "Around 2015", "Worse in winter", "Clinic letter.pdf", "Chest CT", "2 files"]
                .allSatisfy { self.has(host, $0) }
        }
        // A slice of the linked study is the study's row, not one of its own.
        assertAbsent(host, "slice-1.dcm", NO_LINKED_DOCUMENTS, LINKED_DOCUMENTS_ERROR)
        try tap(host, "Clinic letter.pdf")
        try tap(host, "Chest CT")
        XCTAssertEqual(opened, ["document letter-1", "collection study-1"])
    }

    func testRecordPageOpensTheConditionsOwnPageAndItsEditForm() async throws {
        RecoveryURLProtocol.route("/members/member-1/hubs", .init(body: #"[{"id":"hub-1","member_id":"member-1","record_id":"condition-1","title":"Breathing — Asthma"}]"#))
        var session = try session()
        session.featureFlags["condition_hubs"] = true
        let shown = session
        let host = DecimalFormHost(AnyView(RecordDetailScreen(repo: fixture.repository, session: shown, recordId: "condition-1",
            onOpenDocument: { _ in }, onOpenCollection: { _ in }, onOpenHub: { self.opened.append("hub \($0)") })
            .environment(\.currentFeatureSession, { shown })))
        defer { host.close() }
        try await host.waitFor { self.button(host, "Breathing page") != nil }
        try tap(host, "Breathing page")
        XCTAssertEqual(opened, ["hub hub-1"])
        XCTAssertNotNil(button(host, "Edit"))
        // The record has notes, so there is nothing to offer.
        XCTAssertNil(button(host, "Add a note"))
    }

    /// TWIN: Android MedicalHistoryRedesignTest.
    func testRecordFactsReadInOrder() throws {
        func record(_ json: String) throws -> RecordOut { try JSONDecoder().decode(RecordOut.self, from: Data(json.utf8)) }
        let condition = try record(#"{"id":"c","member_id":"m","record_type":"condition","title":"Type 1 diabetes","body":"Pump","occurred_on":"2026-06-11","code_system":"icd10","code":"E10","code_display":"type 1 diabetes"}"#)
        XCTAssertEqual(recordFacts(condition).map(\.label), ["Since", "Code", "Notes"])
        XCTAssertEqual(recordFacts(condition)[1].value, "ICD-10 E10")
        XCTAssertEqual(recordTag(condition)?.label, "Ongoing")
        let allergy = try record(#"{"id":"a","member_id":"m","record_type":"allergy","title":"Peanuts","body":"Use the pen","details":{"reaction":"Anaphylaxis","severity":"life-threatening","pattern":"perennial"}}"#)
        XCTAssertEqual(recordFacts(allergy).map(\.label), ["Pattern", "Reaction", "What to do", "First noticed"])
        XCTAssertEqual(recordFacts(allergy)[0].value, "Perennial (year-round)")
        XCTAssertEqual(recordTag(allergy)?.label, "Life-threatening")
        let over = try record(#"{"id":"o","member_id":"m","record_type":"allergy","title":"Egg","ended_on":"2020-02-01","details":{"severity":"severe"}}"#)
        XCTAssertEqual(recordTag(over)?.label, "Resolved")
        XCTAssertEqual(recordFacts(over).first?.value, "Severe")
        let procedure = try record(#"{"id":"p","member_id":"m","record_type":"procedure","title":"Appendectomy","occurred_on":"2020-02-01"}"#)
        XCTAssertEqual(recordFacts(procedure).map(\.label), ["Procedure date"])
        XCTAssertNil(recordTag(procedure))
    }

    func testEveryTimelineKindHasAFilter() {
        for (kind, label) in [("Condition", "Conditions"), ("Intolerance", "Allergies"), ("Lab panel", "Tests"), ("Immunisation", "Vaccines"),
                              ("Episode, 2 h", "Episodes"), ("Appointment · Completed", "Visits"), ("Note", "Other")] {
            XCTAssertEqual(historyCategory(kind).label, label)
            XCTAssertTrue(HISTORY_CATEGORIES.contains(label))
        }
    }

    func testFailedLinkedDocumentsKeepTheRecordAndNeverSayNone() async throws {
        RecoveryURLProtocol.route(linksPath, refused, .init(body: "{}"))
        let host = try recordPage()
        defer { host.close() }
        try await host.waitFor { self.has(host, LINKED_DOCUMENTS_ERROR) && self.has(host, "Around 2015") }
        assertAbsent(host, NO_LINKED_DOCUMENTS)
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, NO_LINKED_DOCUMENTS) }
        assertAbsent(host, LINKED_DOCUMENTS_ERROR, "Try again")
    }

    func testPendingLinkedDocumentsNeverSayNone() async throws {
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route(linksPath, .init(body: "{}", gate: gate))
        let host = try recordPage()
        defer { host.close() }
        try await host.waitFor { gate.isPending && self.has(host, "Around 2015") }
        XCTAssertTrue(has(host, "Linked documents"))
        assertAbsent(host, NO_LINKED_DOCUMENTS, LINKED_DOCUMENTS_ERROR)
        gate.release()
        try await host.waitFor { self.has(host, NO_LINKED_DOCUMENTS) }
    }

    func testFailedRecordCanBeReadAgainAndAMissingOneCannot() async throws {
        RecoveryURLProtocol.route(recordPath, refused, .init(status: 404, body: #"{"detail":"Not found"}"#))
        let host = try recordPage()
        defer { host.close() }
        // The panel reads on its own.
        try await host.waitFor { self.has(host, RECORD_READ_ERROR) && self.has(host, "Clinic letter.pdf") }
        assertAbsent(host, RECORD_NOT_FOUND)
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, RECORD_NOT_FOUND) }
        assertAbsent(host, RECORD_READ_ERROR, "Try again")
    }

    func testRecordPageHasNoDocumentsPanelWhileDocumentsAreOff() async throws {
        let host = try recordPage(documents: false)
        defer { host.close() }
        try await host.waitFor { self.has(host, "Around 2015") }
        assertAbsent(host, "Linked documents")
        XCTAssertEqual(RecoveryURLProtocol.count(linksPath), 0)
    }

    // MARK: The "Linked records" card

    private func records(_ json: String...) throws -> LoadState<[RecordOut]> {
        .loaded(try JSONDecoder().decode([RecordOut].self, from: Data("[\(json.joined(separator: ","))]".utf8)))
    }

    private func card(_ linked: [String], _ records: LoadState<[RecordOut]>) -> DecimalFormHost<AnyView> {
        DecimalFormHost(AnyView(LinkedRecordsCard(linkedIds: linked, memberId: "member-1", memberName: "Robert Ellison",
            records: records, onRetry: { self.opened.append("retry") }, onOpen: { self.opened.append($0.id) })))
    }

    func testLinkedRecordsCardLoadingNeverSaysNotLinked() async throws {
        let host = card(["condition-1"], .loading)
        defer { host.close() }
        try await host.waitFor { self.has(host, LINKED_RECORDS_HEADING) }
        assertAbsent(host, NOT_LINKED_YET, linkedRecordsError)
    }

    func testLinkedRecordsCardFailureSaysSoAndRetries() async throws {
        let host = card(["condition-1"], .failed("no answer"))
        defer { host.close() }
        try await host.waitFor { self.has(host, self.linkedRecordsError) }
        assertAbsent(host, NOT_LINKED_YET)
        try await host.activate("Try again")
        XCTAssertEqual(opened, ["retry"])
    }

    func testLinkedRecordsCardOpensOnlyThisPersonsRecord() async throws {
        let host = card(["condition-1", "condition-9"], try records(Self.asthma, Self.othersAsthma))
        defer { host.close() }
        try await host.waitFor { self.button(host, "Asthma · Robert Ellison") != nil }
        XCTAssertEqual(labels(host).filter { $0.contains("Asthma") }.count, 1)
        XCTAssertTrue(has(host, "Condition"))
        assertAbsent(host, NOT_LINKED_YET, linkedRecordsError)
        try tap(host, "Asthma · Robert Ellison")
        XCTAssertEqual(opened, ["condition-1"])
    }

    func testLinkedRecordsCardWithNoLinksSaysSoWhateverTheRecordsReadDid() async throws {
        let host = card([], .failed("no answer"))
        defer { host.close() }
        try await host.waitFor { self.has(host, NOT_LINKED_YET) }
        assertAbsent(host, "Try again")
    }

    func testLinkedRecordsCardWithNoResolvedLinkKeepsOnlyTheWritersAction() async throws {
        let unresolved = try records(Self.othersAsthma)
        let host = DecimalFormHost(AnyView(VStack {
            Text("Reader")
            LinkedRecordsCard(linkedIds: ["condition-9"], memberId: "member-1", memberName: "Robert Ellison",
                              records: unresolved, onRetry: {}, onOpen: nil)
        }))
        defer { host.close() }
        try await host.waitFor { self.has(host, "Reader") }
        assertAbsent(host, LINKED_RECORDS_HEADING, NOT_LINKED_YET)

        let writer = DecimalFormHost(AnyView(LinkedRecordsCard(linkedIds: ["condition-9"], memberId: "member-1",
            memberName: "Robert Ellison", records: unresolved, onRetry: {}, onOpen: nil) { Button("Link a record") {} }))
        defer { writer.close() }
        try await writer.waitFor { self.button(writer, "Link a record") != nil }
        XCTAssertTrue(has(writer, LINKED_RECORDS_HEADING))
        assertAbsent(writer, NOT_LINKED_YET)
    }

    // MARK: The condition chips on a person's Documents card

    func testPersonConditionChipsFilterThatPersonsDocuments() async throws {
        RecoveryURLProtocol.route("/records", .init(body: "[\(Self.asthma),\(Self.migraine),\(Self.surgery),\(Self.othersAsthma)]"))
        RecoveryURLProtocol.route("/documents", .init(body: "[\(Self.letter),\(Self.scan)]"))
        let session = try session()
        let host = DecimalFormHost(AnyView(PersonHealthSections(repo: fixture.repository, session: session,
            currentSession: { session }, memberId: "member-1", memberName: "Robert Ellison", editable: true, actions: ActionWrites(),
            onOpenCollection: { _ in }, onOpenSleep: {}, onOpenCycle: {}, onOpenNutrition: {}, onOpenExercise: {},
            onOpenMeasurements: {}, onOpenLabs: {}, labsEnabled: false)
            .environment(\.currentFeatureSession, { session })))
        defer { host.close() }
        try await host.waitFor { self.button(host, "Migraine") != nil && self.has(host, "Clinic letter.pdf") }

        // Conditions only, and only this person's: one "Asthma" chip, none for the operation.
        // The exact label: the operation's own history row reads "Appendectomy, Procedure".
        let chips = { (label: String) in
            host.accessibleObjects.filter { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }.count
        }
        XCTAssertEqual(chips("Asthma"), 1)
        XCTAssertEqual(chips("Appendectomy"), 0)
        XCTAssertFalse(isSelected(host, "Asthma"))

        try await host.activate("Asthma")
        try await host.waitFor { self.isSelected(host, "Asthma") && !self.has(host, "Head scan.pdf") }
        XCTAssertTrue(has(host, "Clinic letter.pdf"))

        try await host.activate("Asthma")
        try await host.waitFor { !self.isSelected(host, "Asthma") && self.has(host, "Head scan.pdf") }
        try await host.activate("Migraine")
        try await host.waitFor { self.has(host, "No documents match the filter.") }
        assertAbsent(host, "Clinic letter.pdf", "Head scan.pdf", "No documents yet.")

        try await host.activate("Migraine")
        try await host.waitFor { self.has(host, "Clinic letter.pdf") && self.has(host, "Head scan.pdf") }
    }
}
