import SwiftUI
import XCTest
@testable import DossierMD

/// TWIN: web lib/regimenCreation.test.ts and AddSupplementDialog.test.tsx "dose and course choices"
/// ↔ Android RegimenCreationTest.kt — the same literal vectors and the same form rules.
@MainActor
final class RegimenCreationTests: XCTestCase {
    override func tearDown() async throws {
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline()
    }

    func testRegimenDoseVectors() {
        let vectors: [(String, String, Bool, RegimenDose?)] = [
            ("2,5", " mg ", false, RegimenDose(dose: 2.5, dose_unit: "mg")),
            ("0.0001", "drops", false, RegimenDose(dose: 0.0001, dose_unit: "drops")),
            ("", "", true, RegimenDose(dose: nil, dose_unit: nil)),
            ("", "", false, nil),
            ("5", "", false, nil),
            ("", "mg", false, nil),
            ("0", "mg", false, nil),
            ("-1", "mg", false, nil),
            ("1e3", "mg", false, nil),
            ("NaN", "mg", false, nil),
        ]
        for (amount, unit, unknown, expected) in vectors {
            XCTAssertEqual(regimenDose(amount, unit, unknown: unknown), expected, "\(amount) \(unit) \(unknown)")
        }
    }

    func testCourseDaysVectors() {
        let vectors: [(String, Int?)] = [
            ("7", 7), (" 14 ", 14), ("1", 1), ("9999", 9999),
            ("", nil), ("0", nil), ("-1", nil), ("+7", nil), ("7.5", nil), ("1e1", nil),
            ("10000", nil), ("٧", nil), ("seven", nil),
        ]
        for (raw, expected) in vectors { XCTAssertEqual(parseCourseDays(raw), expected, raw) }
    }

    private func item(_ dose: Double?, _ unit: String?) -> SupplementOut {
        var s = SupplementOut(id: "s1", member_id: "m1", name: "Metformin")
        s.kind = "medication"
        s.dose = dose
        s.dose_unit = unit
        return s
    }

    /// The Inbox's draft mode: the real form, with nothing read or written.
    private func add(onDraft: @escaping (SupplementCreate) -> Void) async throws -> DecimalFormHost<AddSupplementDialog> {
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let host = DecimalFormHost(AddSupplementDialog(repo: repo, familyId: "f1", memberId: "m1", kind: "medication",
            onDismiss: {}, onSaved: {}, onDraft: onDraft))
        try await host.activate("Custom")
        try await host.waitFor { host.fields.contains { $0.placeholder == "Name" || $0.accessibilityLabel == "Name" } }
        try await host.paste("Metformin", into: host.field("Name"))
        return host
    }

    private func button<C: View>(_ host: DecimalFormHost<C>, _ label: String, enabled: Bool) async throws {
        try await host.waitFor { host.accessibleObjects.contains {
            $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button)
                && $0.accessibilityTraits.contains(.notEnabled) != enabled
        } }
    }

    func testAddIsHeldUntilTheDoseIsWholeOrMarkedNotKnown() async throws {
        var body: SupplementCreate?
        let host = try await add { body = $0 }
        defer { host.close() }
        try await host.reveal(REGIMEN_DOSE_PROMPT)
        try await button(host, "Add medication", enabled: false)
        try await host.paste("500", into: host.field("Dose"))
        try await button(host, "Add medication", enabled: false)
        try await host.activate("mg")
        try await button(host, "Add medication", enabled: true)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == REGIMEN_DOSE_PROMPT })
        try await host.paste("0", into: host.field("Dose"))
        try await button(host, "Add medication", enabled: false)
        // "Not known" clears and holds both fields.
        try await host.toggle(DOSE_NOT_KNOWN)
        try await button(host, "Add medication", enabled: true)
        XCTAssertEqual(try host.field("Dose").text, "")
        XCTAssertFalse(try host.field("Dose").isEnabled)
        try await host.activate("Add medication")
        try await host.waitFor { body != nil }
        XCTAssertNil(body?.dose)
        XCTAssertNil(body?.dose_unit)
    }

    func testACourseNeedsAWholeNumberOfDays() async throws {
        var body: SupplementCreate?
        let host = try await add { body = $0 }
        defer { host.close() }
        try await host.toggle(DOSE_NOT_KNOWN)
        try await host.activate("Course")
        try await host.waitFor { host.fields.contains { $0.placeholder == "Course length (days)" || $0.accessibilityLabel == "Course length (days)" } }
        try await button(host, "Add medication", enabled: false)
        for raw in ["0", "7.5", "1e1", "10000"] {
            try await host.paste(raw, into: host.field("Course length (days)"))
            try await button(host, "Add medication", enabled: false)
        }
        try await host.paste("7", into: host.field("Course length (days)"))
        try await host.activate("Add medication")
        try await host.waitFor { body != nil }
        XCTAssertEqual(body?.is_course, true)
        XCTAssertEqual(body?.ended_on, suppAddDaysIso(try XCTUnwrap(body?.started_on), 6))
    }

    func testAnUntouchedOldDoseIsLeftOutOfAnUnrelatedEdit() async throws {
        for (dose, unit) in [(500, nil), (nil, "mg"), (0, "mg")] as [(Double?, String?)] {
            var saved: SupplementUpdate?
            let host = DecimalFormHost(EditSupplementDialog(supplement: item(dose, unit), onDismiss: {},
                onSave: { update, _ in saved = update }, onDeactivate: {}, onDelete: {}))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.placeholder == "Name" || $0.accessibilityLabel == "Name" } }
            try await host.paste("Renamed", into: host.field("Name"))
            try await host.activate("Save")
            try await host.waitFor { saved != nil }
            XCTAssertEqual(saved?.name, "Renamed")
            let update = try XCTUnwrap(saved)
            XCTAssertNil(update.dose)
            XCTAssertNil(update.dose_unit)
            XCTAssertTrue(update.clear.isDisjoint(with: ["dose", "dose_unit"]), "omitted, not cleared")
            host.close()
        }
    }

    func testAnItemSavedWithoutADoseOpensAsNotKnown() {
        XCTAssertTrue(EditSupplementFields(item(nil, nil), today()).dose.unknown)
        XCTAssertFalse(EditSupplementFields(item(nil, "mg"), today()).dose.unknown)
    }

    func testACourseStartedAgainVectors() {
        let lengths: [(String?, String?, String)] = [
            ("2026-06-01", "2026-06-07", "7"), ("2026-06-01", "2026-06-01", "1"), ("2026-02-27", "2026-03-01", "3"),
            ("2026-06-01", "2026-05-31", ""), (nil, "2026-06-07", ""), ("2026-06-01", nil, ""),
        ]
        for (started, ended, days) in lengths {
            XCTAssertEqual(courseLength(started, ended), days, "\(started ?? "-") to \(ended ?? "-")")
        }
        XCTAssertEqual(restartedCourseEnd("2026-06-01", "2026-12-28", 7), "2027-01-03")
        XCTAssertEqual(restartedCourseEnd(nil, "2026-12-28", 1), "2026-12-28")
        // Its planned start is still ahead.
        XCTAssertEqual(restartedCourseEnd("2027-01-10", "2026-12-28", 7), "2027-01-16")
    }

    func testACourseStartedAgainCountsFromItsNewStart() {
        var course = item(500, "mg")
        course.is_course = true
        course.started_on = "2026-12-01"
        course.spans = [SupplementSpanOut(started_on: "2026-12-20", ended_on: nil),
                        SupplementSpanOut(started_on: "2026-12-01", ended_on: "2026-12-05")]
        var fields = EditSupplementFields(course, "2026-12-22")
        XCTAssertEqual(fields.courseDays, "")
        fields.courseDays = "7"
        XCTAssertEqual(fields.update(course, "2026-12-22").ended_on, "2026-12-26")
        course.ended_on = "2026-12-26"
        XCTAssertEqual(EditSupplementFields(course, "2026-12-22").courseDays, "7")
        XCTAssertEqual(courseStart("2026-12-01", []), "2026-12-01")
        XCTAssertNil(courseStart(nil, nil))
    }

    func testAnOldCourseWithoutAnEndIsHeldUntilItGetsALengthOrBecomesOngoing() async throws {
        var course = item(500, "mg")
        course.is_course = true
        course.started_on = "2026-01-01"
        let host = DecimalFormHost(EditSupplementDialog(supplement: course, onDismiss: {},
            onSave: { _, _ in }, onDeactivate: {}, onDelete: {}))
        defer { host.close() }
        try await button(host, "Save", enabled: false)
        try await host.activate("Ongoing")
        try await button(host, "Save", enabled: true)
    }
}
