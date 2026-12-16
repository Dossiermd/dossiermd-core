import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twin: Android ui/PatientFormattingDisplayTest.kt. The formatter source gate covers each sink.
// Exact raw-dateOf caller matrix: FamilyHistoryScreen history/shared fallback; SharingScreen
// expires/last access; ImportDataScreen sync; AuditScreen created; VitalsScreen measurement/sync;
// SupplementDialogs history; MeasurementsScreen annotation; DocumentRows created/expires;
// IntegrationsScreen Health/device sync; ParseDocumentScreen document; NotificationsScreen
// supplement/medication/measurement/assessment/default due; PersonSections doses; SupportScreen
// ticket/opened; PregnancyScreen session fallback; DocumentsScreen document; UsersScreen
// invite expiry/sent; IntakeWizard created/expires/submitted; AllergiesScreen ended;
// EventDetailDialog resolved; DashboardScreen due/audit; AssessmentsScreen history/row.
// GrowthScreen monthsBetween/measurement grouping deliberately KEEP ISO extraction.
// Other boundaries: CalendarScreen agenda/reminders; CalendarMonth event chips; CycleScreen
// month/reminder; SleepScreen reminder; ReportsScreen latest/generated; ExerciseScreen sync;
// MeScreen short dates; MeasurementChart axis; WidgetRefresh prepared strings/medication clocks.
// Scanner additions: ExerciseCards baseline accessibility; ExerciseScreen upcoming/day navigator;
// FamilyHistory expanded date; OfflineWorkoutEntry receipt dates; PersonScreen report links;
// Analytics cumulative best day; Pregnancy review's canonical date/time input pairs.
final class PatientFormattingDisplayTests: XCTestCase {
    override func setUp() async throws {
        await MainActor.run {
            OfflineState.shared.now = { Date(timeIntervalSince1970: 1_782_129_600) }
            DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", timezone: "Asia/Kathmandu"),
                                  runtime: DisplayRuntime(locale: "en-US", timezone: "America/New_York"))
        }
    }
    override func tearDown() async throws {
        await MainActor.run { DateFormatPrefs.clear(); OfflineState.shared.now = { Date() } }
    }
    private func event(clock: String? = "08:05", day: String = "2026-06-22", completed: String? = "2026-06-22T23:30:00Z") throws -> EventOut {
        var json: [String: Any] = ["id": "event-1", "member_id": "mem-1", "event_type": "appointment",
                                  "scheduled_for": day, "status": "completed", "title": "Follow-up", "reminder_days_before": 0]
        json["scheduled_time"] = clock; json["completed_on"] = completed
        return try JSONDecoder().decode(EventOut.self, from: JSONSerialization.data(withJSONObject: json))
    }
    @MainActor private func detail(_ event: EventOut) -> EventDetailDialog {
        EventDetailDialog(e: event, today: "2026-06-22", readOnly: true, onResolve: { _ in },
                          onEdit: {}, onDelete: {}, onReschedule: { _ in }, onDismiss: {})
    }
    @MainActor func testCivilDayAndResolvedInstantUpdateInTheMountedDetail() async throws {
        let host = UIHostingController(rootView: detail(try event()))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "When: 22/06/2026 08:05") }
        XCTAssertTrue(hasLabel(host.view, "Resolved: 23/06/2026"))
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Kathmandu"),
                              runtime: DisplayRuntime(locale: "en-GB", timezone: "Europe/London"))
        try await waitFor { self.hasLabel(host.view, "When: 06/22/2026 8:05 AM") }
        XCTAssertTrue(hasLabel(host.view, "Resolved: 06/23/2026"))
        XCTAssertFalse(hasLabel(host.view, "08:05 AM"))
    }
    @MainActor func testOptionalMissingFieldsAreAbsentAndInvalidNonemptyFieldsAreUnavailable() async throws {
        let host = UIHostingController(rootView: detail(try event(clock: nil, completed: nil)))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "When: 22/06/2026") }
        XCTAssertFalse(hasLabel(host.view, "Resolved:"))
        XCTAssertFalse(hasLabel(host.view, "unavailable"))
        host.rootView = detail(try event(clock: "", completed: ""))
        try await waitFor { self.hasLabel(host.view, "When: 22/06/2026") }
        XCTAssertFalse(hasLabel(host.view, "Resolved:"))
        host.rootView = detail(try event(clock: "bad", day: "2026-02-30", completed: "bad"))
        try await waitFor { self.hasLabel(host.view, "When: Date unavailable Time unavailable") }
        XCTAssertTrue(hasLabel(host.view, "Resolved: Date unavailable"))
    }
    @MainActor func testCreatedAndExpiryRowsUseCompleteInstants() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let row = try JSONDecoder().decode(ShareLinkOut.self, from: Data(#"{"id":"link-1","created_at":"2026-06-22T23:30:00Z","expires_at":"2026-06-23T23:30:00Z","access_count":0,"password_protected":false,"emailed":false}"#.utf8))
        let host = UIHostingController(rootView: ShareLinkDialog(repo: fixture.repository, familyId: "family-1",
            key: "document-1", titleName: "Report", scope: "document", loadLinks: { [row] },
            createLink: { _, _ in row }, onDismiss: {}))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Created 23/06/2026") }
        XCTAssertTrue(hasLabel(host.view, "Expires 24/06/2026"))
    }
    @MainActor func testRealSleepReminderCardFormatsOptionalAndInvalidClocks() async throws {
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "UTC"))
        var valid = try event(); valid.id = "valid"
        var absent = try event(clock: nil); absent.id = "absent"
        var invalid = try event(clock: "bad"); invalid.id = "invalid"
        let host = UIHostingController(rootView: SleepReminderCard(existing: [valid, absent, invalid],
            write: nil, onCreate: { _ in true }, onClear: { _ in }, memberId: "mem-1"))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Every day at 8:05 AM") }
        XCTAssertTrue(hasLabel(host.view, "Every day at Time unavailable"))
        XCTAssertTrue(hasLabel(host.view, "Every day", exact: true))
        XCTAssertFalse(hasLabel(host.view, "Every day at —"))
    }

    @MainActor func testMedicationWidgetPreparedClockUsesAnExplicitContextWithoutChangingWireSlots() throws {
        let medication = try JSONDecoder().decode(SupplementOut.self, from: Data(#"{"id":"med-1","member_id":"mem-1","name":"Daily","active":true,"frequency":"daily","kind":"medication","reminder_times":["08:05"],"target_per_day":1,"doses_today":0}"#.utf8))
        let us = resolveFormatContext(AccountFormatPreferences(country: "US", timezone: "UTC"), DisplayRuntime(locale: "en-GB", timezone: "UTC"))
        let result = WidgetRefresh.medsSlices([medication], today: "2026-06-22", context: us)
        XCTAssertEqual(result.meds.first?.time, "8:05 AM")
        XCTAssertEqual(medication.reminder_times, ["08:05"])
    }

    @MainActor func testWearableSyncAndProgressAccessibilityFormatOriginalDates() async throws {
        let reading = try JSONDecoder().decode(MeasurementOut.self, from: Data(#"{"id":"reading-1","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-06-22T23:30:00Z","source":"health_app"}"#.utf8))
        let sessions = try JSONDecoder().decode([WorkoutSessionOut].self, from: Data(#"""
        [
          {"id":"old","member_id":"mem-1","performed_on":"2026-05-22","exercises":[{"name":"Squat","sets":[{"weight":50,"reps":5,"completed":true}]}]},
          {"id":"new","member_id":"mem-1","performed_on":"2026-06-22","exercises":[{"name":"Squat","sets":[{"weight":50,"reps":5,"completed":true}]}]}
        ]
        """#.utf8))
        let host = UIHostingController(rootView: ScrollView { VStack {
            WearablesCard(rows: [reading])
            ExerciseProgressCard(sessions: sessions)
            RecentWorkoutsCard(window: [sessions.last!], history: sessions, onPick: { _ in })
        } })
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "last sync 23/06/2026") }
        XCTAssertTrue(hasLabel(host.view, "vs 22/05/2026"))
        XCTAssertTrue(hasLabel(host.view, "22/06/2026"))
    }

    @MainActor func testCumulativeBestDayUsesCanonicalYearlessFieldsWithoutChangingTotals() async throws {
        let rows = (0...6).map { i in #"{"id":"s\#(i)","member_id":"mem-1","metric_type":"steps","unit":"steps","value":\#((i + 1) * 100),"measured_at":"2026-06-\#(16 + i)T12:00:00Z"}"# }
        let series = try JSONDecoder().decode([MeasurementOut].self, from: Data(("[" + rows.joined(separator: ",") + "]").utf8))
        let host = UIHostingController(rootView: MetricAnalyticsPanel(series: series, metric: "steps", customMetric: nil,
            unit: "steps", low: nil, high: nil, cumulative: true))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Best day · 22 Jun") }
        XCTAssertEqual(analyzeSeries(series, true)?.bestDay?.0, "2026-06-22")
        XCTAssertEqual(analyzeSeries(series, true)?.total, 2800)
    }

    @MainActor func testPendingWorkoutDayUsesTheAccountFormatWithoutChangingTheStoredBody() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        fixture.seedVault()
        let queue = try XCTUnwrap(fixture.repository.offlineQueue())
        let json = #"{"member_id":"member-1","performed_on":"2026-06-22","title":"Saved workout","exercises":[],"started_at":"2026-06-22T23:30:00Z","ended_at":"2026-06-23T00:30:00Z"}"#
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "workout-format", kind: "workout", familyId: "family-1",
            pathSuffix: "workout-sessions", bodyJson: json, capturedAtEpochMs: 1_782_129_600_000))
        try await queue.setFailure("workout-format", 422)
        let host = UIHostingController(rootView: PendingWorkouts(repo: fixture.repository, familyId: "family-1", memberId: "member-1", editable: false))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "22/06/2026", exact: true) }
        let stored = await queue.snapshot()
        XCTAssertEqual(stored.first?.bodyJson, json)
    }

    @MainActor func testExplanationReferenceReviewDayUsesTheAccountFormat() async throws {
        struct Fixture: Decodable { struct Row: Decodable { let explanation: ExplanationOut }; let cases: [Row] }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_explanations_v1", withExtension: "json"))
        var out = try ExplanationJSONCodec.decode(Fixture.self, from: Data(contentsOf: url)).cases[0].explanation
        out.result!.mode = .basic
        out.result!.statements = []
        out.result!.terms = [ExplainedTerm(evidence_ids: [out.result!.sources[0].blocks[0].id], reference_id: "review", term: "Example")]
        out.result!.references = [ReferenceDefinition(definition: "An example definition.", id: "review", review_status: .clinical_reviewed,
            reviewed_on: "2026-06-22", source_title: "Supplied glossary", source_url: nil, version: "1")]
        let host = UIHostingController(rootView: RecordExplanationContent(out: out, canSave: false, saving: false,
            returningCitation: nil, evidence: { _, _, _ in }, save: { _, _, _ in }))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Supplied glossary · Reviewed 22/06/2026 · 1") }
    }

    @MainActor func testSelectedHeadingFieldsUseEnglishAndAccountDateOrder() {
        XCTAssertEqual(fmtDayHeading("2026-06-22"), "Monday, 22 June")
        let us = resolveFormatContext(AccountFormatPreferences(country: "US", timezone: "UTC"), DisplayRuntime(locale: "en-GB", timezone: "UTC"))
        XCTAssertEqual(fmtDayHeading("2026-06-22", context: us), "Monday, June 22")
        XCTAssertEqual(fmtDayHeading("2026-06-22T23:30:00Z"), "Tuesday, 23 June")
        XCTAssertEqual(fmtDayHeading("2026-02-30"), "Date unavailable")
        XCTAssertEqual(fmtWeekdayName(1, short: false), "Monday")
        XCTAssertEqual(fmtWeekdayName(7), "Sun")
        XCTAssertEqual(fmtMonthName(6, short: false), "June")
    }

    @MainActor func testMountedCalendarMonthHeaderUsesTheAccountYearOrder() async throws {
        let host = UIHostingController(rootView: MonthGrid(events: [], members: [], hidePast: false,
            today: LocalDate(year: 2026, month: 6, day: 22), onEventClick: { _ in }))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "June 2026") }
        DateFormatPrefs.dateStyle = "ymd"
        try await waitFor { self.hasLabel(host.view, "2026 June") }
    }

    @MainActor func testInspectionHeadingsIncludeTheYearWithoutShiftingCivilDates() {
        for (order, expected) in [("dmy", "Saturday, 12 September 2026"),
            ("mdy", "Saturday, September 12, 2026"), ("ymd", "Saturday, 2026 September 12")] {
            let context = resolveFormatContext(AccountFormatPreferences(date_style: order, timezone: "Asia/Kathmandu"),
                DisplayRuntime(locale: "en-GB", timezone: "UTC"))
            XCTAssertEqual(fmtDayHeading("2026-09-12", context: context, includeYear: true), expected)
        }
        XCTAssertEqual(fmtDayHeading("2026-06-22T23:30:00Z", includeYear: true), "Tuesday, 23 June 2026")
        XCTAssertEqual(fmtDayHeading("2026-02-30", includeYear: true), "Date unavailable")
    }

    @MainActor func testHistoryInspectionDayUsesTheSameLongHeadingAndUpdatesWhileOpen() async throws {
        let host = UIHostingController(rootView: RegimenDaySheet(date: "2026-09-12", personName: "Pat",
            supplement: SupplementOut(id: "regimen", member_id: "mem-1", name: "Example medicine"),
            history: .loaded([]), editable: false, busy: false, error: nil, onDismiss: {}, onRemove: { _ in }))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Pat · Example medicine · Saturday, 12 September 2026", exact: true) }
        DateFormatPrefs.dateStyle = "ymd"
        try await waitFor { self.hasLabel(host.view, "Pat · Example medicine · Saturday, 2026 September 12", exact: true) }
    }

    @MainActor func testHereditaryAndRecordRowsFormatCivilDatesAcrossMountedAccountChanges() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let risk = try JSONDecoder().decode(HereditaryRiskOut.self, from: Data(#"{"title":"Family condition","occurred_on":"2026-06-22"}"#.utf8))
        let record = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"record-1","member_id":"member-1","record_type":"condition","title":"Recorded condition","occurred_on":"2026-06-22","ended_on":"2026-06-23","occurred_on_approximate":true}"#.utf8))
        let host = UIHostingController(rootView: VStack {
            HereditaryRiskRow(risk: risk)
            RecordRow(r: record, repo: fixture.repository, explanationSession: nil, onClick: nil)
        })
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "~22/06/2026 → 23/06/2026") }
        XCTAssertTrue(hasLabel(host.view, "22/06/2026", exact: true))
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Kathmandu"))
        try await waitFor { self.hasLabel(host.view, "~06/22/2026 → 06/23/2026") }
        XCTAssertTrue(hasLabel(host.view, "06/22/2026", exact: true))
        XCTAssertEqual(risk.occurred_on, "2026-06-22")
    }

    @MainActor func testStoppedRegimenDatesHandleValidMissingAndInvalidValuesInBothRowBranches() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Formatting").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1", flagResolution: .resolved)
        let inactive = try JSONDecoder().decode([SupplementOut].self, from: Data(#"""
        [
          {"id":"valid","member_id":"member-1","name":"Valid date","active":false,"ended_on":"2026-06-22"},
          {"id":"missing","member_id":"member-1","name":"Missing date","active":false},
          {"id":"invalid","member_id":"member-1","name":"Invalid date","active":false,"ended_on":"bad"}
        ]
        """#.utf8))
        let host = UIHostingController(rootView: StoppedRegimensSection(repo: fixture.repository, session: session,
            familyId: "family-1", noun: "medication", editable: false, inactive: inactive, onSaved: {}))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "stopped 22/06/2026") }
        XCTAssertTrue(hasLabel(host.view, "stopped Date unavailable"))
        XCTAssertTrue(hasLabel(host.view, "Missing date"))
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Kathmandu"))
        try await waitFor { self.hasLabel(host.view, "stopped 06/22/2026") }
        host.rootView = StoppedRegimensSection(repo: fixture.repository, session: session,
            familyId: "family-1", noun: "medication", editable: true, inactive: inactive, onSaved: {})
        try await waitFor { self.hasLabel(host.view, "stopped 06/22/2026") }
        XCTAssertTrue(hasLabel(host.view, "Reactivate"))
        XCTAssertEqual(inactive[0].ended_on, "2026-06-22")
    }

    @MainActor func testRealChartCaptionAndAccessibleAxisPreserveInstantsAndResponseZone() async throws {
        let points = try JSONDecoder().decode([MeasurementOut].self, from: Data(#"""
        [
          {"id":"first","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-06-22T23:30:00Z"},
          {"id":"last","member_id":"mem-1","metric_type":"weight","unit":"kg","value":71,"measured_at":"2026-06-22T23:45:00Z"}
        ]
        """#.utf8))
        let host = UIHostingController(rootView: MeasurementChart(points: points, showControls: false, showSummary: false))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "23/06/2026 – 23/06/2026") }
        XCTAssertTrue(hasLabel(host.view, "Date axis 23 Jun – 23 Jun."))
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Kathmandu"),
                              runtime: DisplayRuntime(locale: "en-GB", timezone: "UTC"))
        try await waitFor { self.hasLabel(host.view, "06/23/2026 – 06/23/2026") }
        XCTAssertTrue(hasLabel(host.view, "Date axis Jun 23 – Jun 23."))
        host.rootView = MeasurementChart(points: points, showControls: false, showSummary: true, labelZone: TimeZone(identifier: "UTC")!)
        try await waitFor { self.hasLabel(host.view, "06/22/2026 – 06/22/2026 · range") }
        XCTAssertTrue(hasLabel(host.view, "Date axis Jun 22 – Jun 22."))
        XCTAssertEqual(millisDate(isoMillis(points[0].measured_at)!), "2026-06-22")
        XCTAssertEqual(points[0].measured_at, "2026-06-22T23:30:00Z")
    }

    @MainActor func testChartAxisUsesAccountOrderAndZoneButRetainsAnExplicitResponseZone() {
        let ms = isoMillis("2026-06-22T23:30:00Z")!
        XCTAssertEqual(axisDate(ms), "23 Jun")
        XCTAssertEqual(axisDate(ms, in: TimeZone(identifier: "UTC")!), "22 Jun")
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Kathmandu"))
        XCTAssertEqual(axisDate(ms), "Jun 23")
    }
    @MainActor func testPregnancyReviewUsesTheCanonicalDateAndTimeFieldsWithoutWriting() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let refused = OfflineQueue.PendingWrite(idempotencyKey: "preg-review", kind: "pregnancy_log",
            familyId: "family-1", pathSuffix: "pregnancy-logs", bodyJson: #"{"pregnancy_id":"preg-1","kind":"kick_session","started_at":"2026-06-22T23:30:42Z","ended_at":"2026-06-22T23:40:42Z","count":4}"#,
            capturedAtEpochMs: 1_782_129_600_000)
        var saved = 0
        let review = ReviewPregnancySession(repo: fixture.repository, fid: "family-1",
            refused: refused, onDismiss: {}, onSaved: { _ in saved += 1 })
        let original = Date(timeIntervalSince1970: Double(isoMillis("2026-06-22T23:30:42Z")!) / 1000)
        XCTAssertEqual(review.picked(original, day: "2026-06-23"), original)
        XCTAssertEqual(review.picked(original, time: "05:15"), original)
        XCTAssertEqual(review.picked(original, time: ""), original)
        XCTAssertEqual(Int64(review.picked(original, time: "05:16").timeIntervalSince1970 * 1000), isoMillis("2026-06-22T23:31:00Z")!)
        let host = UIHostingController(rootView: review)
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.hasLabel(host.view, "Started date", exact: true) }
        XCTAssertTrue(hasLabel(host.view, "Started time", exact: true))
        XCTAssertTrue(hasLabel(host.view, "Ended date", exact: true))
        XCTAssertTrue(hasLabel(host.view, "Ended time", exact: true))
        XCTAssertEqual(saved, 0)
    }

    // TWIN: Android PregnancyOfflineCaptureTest. Clear must retain an empty draft, never midnight.
    @MainActor func testClearingThePregnancyReviewStartTimeBlocksSave() async throws {
        try await clearPregnancyReviewTime("Started time")
    }
    @MainActor func testClearingThePregnancyReviewEndTimeBlocksSave() async throws {
        try await clearPregnancyReviewTime("Ended time")
    }
    @MainActor private func clearPregnancyReviewTime(_ label: String) async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        fixture.seedVault()
        let queue = try XCTUnwrap(fixture.repository.offlineQueue())
        let refused = OfflineQueue.PendingWrite(idempotencyKey: "preg-clear", kind: "pregnancy_log",
            familyId: "family-1", pathSuffix: "pregnancy-logs", bodyJson: #"{"pregnancy_id":"preg-1","kind":"kick_session","started_at":"2026-06-22T23:30:42Z","ended_at":"2026-06-22T23:40:42Z","count":4}"#,
            capturedAtEpochMs: 1_782_129_600_000)
        try await queue.enqueue(refused)
        try await queue.setFailure("preg-clear", 422)
        let before = await queue.snapshot()
        var saved = 0
        let host = UIHostingController(rootView: ReviewPregnancySession(repo: fixture.repository, fid: "family-1",
            refused: refused, onDismiss: {}, onSaved: { _ in saved += 1 }))
        let window = mount(host)
        defer { window.isHidden = true }
        try await waitFor { self.button(window, "Save session") != nil }
        XCTAssertFalse(try XCTUnwrap(button(window, "Save session")).accessibilityTraits.contains(.notEnabled))
        activate(try XCTUnwrap(button(window, label)))
        try await waitFor { self.button(window, "Clear") != nil }
        activate(try XCTUnwrap(button(window, "Clear")))
        try await waitFor { self.button(window, "Clear") == nil && self.button(window, "Save session") != nil }
        let save = try XCTUnwrap(button(window, "Save session"))
        XCTAssertTrue(save.accessibilityTraits.contains(.notEnabled))
        XCTAssertEqual(button(window, label)?.accessibilityValue, "No time")
        activate(save)
        XCTAssertEqual(saved, 0)
        let after = await queue.snapshot()
        XCTAssertEqual(after.map(\.bodyJson), before.map(\.bodyJson))
        XCTAssertEqual(after.map(\.idempotencyKey), before.map(\.idempotencyKey))
    }

    @MainActor private func activate(_ control: NSObject) {
        if let button = control as? UIButton { button.sendActions(for: .touchUpInside) }
        else { _ = control.accessibilityActivate() }
    }
    @MainActor private func button(_ root: NSObject, _ label: String) -> NSObject? {
        var seen = Set<ObjectIdentifier>()
        func find(_ object: NSObject) -> NSObject? {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return nil }
            if object.accessibilityLabel == label && object.accessibilityTraits.contains(.button) { return object }
            if let view = object as? UIView {
                for child in view.subviews { if let match = find(child) { return match } }
            }
            if let elements = object.accessibilityElements {
                for case let child as NSObject in elements { if let match = find(child) { return match } }
            }
            let count = object.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count {
                    if let child = object.accessibilityElement(at: index) as? NSObject, let match = find(child) { return match }
                }
            }
            return nil
        }
        return find(root)
    }

    @MainActor func testGrowthKeepsTheIsoDateKeyAndSleepKeepsItsWireClock() {
        let day = dateOf("2026-06-22T23:30:00Z")
        XCTAssertEqual(day, "2026-06-22")
        XCTAssertNotNil(LocalDate.parse(day))
        XCTAssertEqual(monthsBetween("2026-05-22", day), monthsBetween("2026-05-22", "2026-06-22"))
        XCTAssertEqual(fmtDate("2026-06-22T23:30:00Z"), "23/06/2026")
        XCTAssertEqual(fmtClock(485), "08:05")
    }
    @MainActor private func mount<V: View>(_ host: UIHostingController<V>) -> UIWindow {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        return window
    }
    @MainActor private func hasLabel(_ root: UIView, _ text: String, exact: Bool = false) -> Bool {
        root.layoutIfNeeded()
        var seen = Set<ObjectIdentifier>()
        func find(_ object: NSObject) -> Bool {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return false }
            if (exact ? object.accessibilityLabel == text : object.accessibilityLabel?.contains(text) == true) { return true }
            if let view = object as? UIView, view.subviews.contains(where: { find($0) }) { return true }
            if let elements = object.accessibilityElements {
                return elements.contains { ($0 as? NSObject).map(find) ?? false }
            }
            let count = object.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count {
                    if let child = object.accessibilityElement(at: index) as? NSObject, find(child) { return true }
                }
            }
            return false
        }
        return find(root)
    }
    @MainActor private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<100 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
        XCTFail("Patient display did not settle")
        throw NSError(domain: "PatientFormattingDisplayTests", code: 1)
    }
}
