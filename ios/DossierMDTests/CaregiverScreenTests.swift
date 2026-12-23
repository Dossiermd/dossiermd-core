import SwiftUI
import XCTest
@testable import DossierMD

// Paired with web CaregiverPage.test.tsx and Android CaregiverScreenTest.kt.
@MainActor final class CaregiverScreenTests: XCTestCase {
    private var fixture: VMFixture!
    private var opened: [String] = []

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func row(_ id: String, _ name: String, _ edit: (inout CaregiverMemberRow) -> Void = { _ in }) -> CaregiverMemberRow {
        var m = CaregiverMemberRow(member_id: id, member_name: name)
        m.supplements_assessed = 0
        m.supplements_unassessed = 0
        edit(&m)
        return m
    }

    private func host(_ rows: [CaregiverMemberRow], canAdd: Bool = true) -> DecimalFormHost<AnyView> {
        var data = CaregiverOverviewOut(generated_on: "2026-10-19")
        data.members = rows
        data.adherence_window_days = 14
        return DecimalFormHost(AnyView(ScreenColumn("Caregiver overview", eyebrow: "Care") {
            CaregiverOverviewBody(
                overview: .loaded(data), canAddPerson: canAdd, onRetry: {},
                onOpenPerson: { self.opened.append($0) }, onOpenCalendar: { _ in },
                onOpenMedications: { self.opened.append("medications/\($0)") },
                onAddPerson: { self.opened.append("add") }
            )
        }))
    }

    private func has<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    func testFlaggedResultsAreToReviewNeverOnTrack() async throws {
        let host = host([row("p", "Robin") { $0.labs_recent = 3; $0.abnormal_labs_recent = 2 }])
        defer { host.close() }
        try await host.waitFor { self.has(host, "Results to review") }
        XCTAssertFalse(has(host, "On track"))
    }

    func testTheFigureSaysWhatItCovers() async throws {
        let host = host([row("p", "Robin") {
            $0.supplements_tracked = 7; $0.supplements_assessed = 4; $0.supplements_unassessed = 3
            $0.supplements_behind = 2; $0.supplement_adherence = 0.4
        }])
        defer { host.close() }
        try await host.waitFor {
            self.has(host, "2 of 7 items behind; 3 not yet assessed") && self.has(host, "Lowest assessed item")
                && self.has(host, "Over the last 14 days") && self.has(host, "none in last 90 days")
        }
    }

    func testASparseRegimenNamesItsWiderWindow() async throws {
        let host = host([row("p", "Robin") {
            $0.supplements_tracked = 1; $0.supplements_assessed = 1
            $0.supplement_adherence = 1; $0.supplement_adherence_window_days = 28
        }])
        defer { host.close() }
        try await host.waitFor { self.has(host, "Over the last 28 days") }
        XCTAssertFalse(has(host, "Over the last 14 days"))
    }

    func testNothingAssessedShowsNoFigureAndNoReassurance() async throws {
        let host = host([row("p", "Robin") { $0.supplements_tracked = 7; $0.supplements_unassessed = 7 }])
        defer { host.close() }
        try await host.waitFor { self.has(host, "Assessment incomplete") && self.has(host, "7 items tracked; none assessed yet") }
        XCTAssertFalse(has(host, "No flagged issues"))
        XCTAssertFalse(has(host, "%"))
    }

    func testPeopleWithNothingOnRecordAreListedTogetherByName() async throws {
        let host = host([row("c", "Robin") { $0.last_lab_on = "2025-05-03" }, row("b", "Sam")])
        defer { host.close() }
        try await host.waitFor { self.has(host, caregiverUntrackedNote) && self.has(host, "Last lab result \(fmtDate("2025-05-03"))") }
        XCTAssertFalse(has(host, "Upcoming"), "no grid of zeros")
        try await host.activate("Sam")
        XCTAssertEqual(opened, ["b"])
    }

    func testNobodyElseExplainsThePageAndOffersToAddSomeone() async throws {
        let host = host([row("me", "Robin") { $0.is_self = true; $0.labs_recent = 1 }])
        defer { host.close() }
        // The missed-dose notification opens this page, so their own figures stay.
        try await host.waitFor { self.has(host, caregiverSoloNote) && self.has(host, "No flagged issues") }
        try await host.activate("View my health")
        try await host.activate("Add a person")
        XCTAssertEqual(opened, ["me", "add"])
    }

    func testAnEmptyOverviewOffersOnlyWhatItCan() async throws {
        let host = host([], canAdd: false)
        defer { host.close() }
        try await host.waitFor { self.has(host, caregiverSoloNote) }
        XCTAssertFalse(has(host, "View my health"))
        XCTAssertFalse(has(host, "Add a person"))
    }

    func testAFlaggedCountIsNeverHiddenByAMissingTotal() async throws {
        let host = host([row("p", "Robin") { $0.abnormal_labs_recent = 4; $0.critical_labs_recent = 1 }])
        defer { host.close() }
        try await host.waitFor { self.has(host, "4 (1 crit)") }
        XCTAssertFalse(has(host, "none in last 90 days"))
    }

    func testAFailedOverviewIsAnErrorWithRetry() async throws {
        RecoveryURLProtocol.route("/caregiver/overview", .init(status: 400, body: #"{"detail":"Not now"}"#))
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robin").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                              featureFlags: ["caregiver": true], role: "owner", flagResolution: .resolved)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let host = DecimalFormHost(AnyView(CaregiverScreen(vm: vm, session: session, onOpenPerson: { _ in })
            .environment(\.currentFeatureSession, { session })))
        defer { host.close() }
        try await host.waitFor { self.has(host, LIST_READ_ERROR) }
        XCTAssertFalse(has(host, caregiverSoloNote))
        RecoveryURLProtocol.route("/caregiver/overview", .init(body: #"""
        {"generated_on":"2026-10-19","members":[{"member_id":"p","member_name":"Alex","labs_recent":1}]}
        """#))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "No flagged issues") }
    }

    func testLastRecordedCopy() {
        XCTAssertEqual(caregiverLastRecorded("3 May", "1 Apr"), "Last lab result 3 May · Last appointment 1 Apr")
        XCTAssertEqual(caregiverLastRecorded(nil, "1 Apr"), "Last appointment 1 Apr")
        XCTAssertNil(caregiverLastRecorded(nil, nil))
        XCTAssertEqual(caregiverUntrackedTitle, "No tracking data yet")
        XCTAssertEqual(caregiverUntrackedNote, "No appointments, recent lab results or scheduled regimen on record yet.")
        XCTAssertEqual(caregiverSoloNote, "Caregiver overview brings together the people you help care for.")
        XCTAssertTrue(caregiverIsSolo([]))
        XCTAssertFalse(caregiverIsSolo([row("p", "Alex")]))
    }
}
