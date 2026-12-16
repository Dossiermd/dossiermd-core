import XCTest
@testable import DossierMD

/// Pending-intake review: answers fetched only when a row's details are opened, Approve only
/// over a loaded detail, one write at a time and typed refusals that keep the item. TWIN: web
/// `src/components/IntakeCard.test.tsx` ↔ Android `IntakeReviewTest.kt` (which drives the real
/// Compose section; here the section's state object is driven directly).
@MainActor
final class IntakeReviewTests: XCTestCase {
    private final class Box: @unchecked Sendable {
        var count = 0
        var release: CheckedContinuation<Void, Never>?
    }

    private func submission(_ json: String = #"{"conditions":[{"label":"Asthma","code_system":"icd10","code":"J45"}]}"#) throws -> IntakeSubmissionOut {
        try JSONDecoder().decode(IntakeSubmissionOut.self, from: Data(
            #"{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z","summary":{"conditions":1},"answers":\#(json)}"#.utf8))
    }

    func testADetailIsReadOnceAndEnablesApprove() async throws {
        let state = IntakeReviewState()
        let box = Box()
        let sub = try submission()
        XCTAssertFalse(state.canApprove("sub-1"), "Approve waits for the answers")
        await state.openDetail("sub-1") { box.count += 1; return sub }
        await state.openDetail("sub-1") { box.count += 1; return sub }
        XCTAssertEqual(box.count, 1)
        XCTAssertEqual(state.details["sub-1"], .loaded(sub.answers))
        XCTAssertTrue(state.canApprove("sub-1"))
    }

    func testAFailedDetailSaysSoKeepsApproveDisabledAndMayBeAskedAgain() async throws {
        let state = IntakeReviewState()
        let box = Box()
        for status in [404, 422, 503] {
            await state.openDetail("sub-1") {
                box.count += 1
                throw ApiError.http(status: status, body: #"{"detail":{"code":"history_page_too_large","message":"x"}}"#, contentType: "application/json")
            }
            XCTAssertEqual(state.details["sub-1"], .failed)
            XCTAssertFalse(state.canApprove("sub-1"))
        }
        XCTAssertEqual(box.count, 3, "a failed read is retried on request")
    }

    func testAnInvalidatedReadIsDiscarded() async throws {
        let state = IntakeReviewState()
        let box = Box()
        let sub = try submission()
        let read = Task { @MainActor in
            await state.openDetail("sub-1") {
                await withCheckedContinuation { box.release = $0 }
                return sub
            }
        }
        while box.release == nil { await Task.yield() }
        state.invalidate()
        box.release?.resume()
        await read.value
        XCTAssertNil(state.details["sub-1"], "a late answer from before the refresh belongs to nobody")
    }

    func testADoubleTapWritesOnce() async throws {
        let state = IntakeReviewState()
        let box = Box()
        let sub = try submission()
        await state.openDetail("sub-1") { sub }
        let first = Task { @MainActor in
            await state.review(approve: true) {
                box.count += 1
                await withCheckedContinuation { box.release = $0 }
            }
        }
        while box.release == nil { await Task.yield() }
        XCTAssertTrue(state.busy)
        XCTAssertFalse(state.canApprove("sub-1"))
        let second = await state.review(approve: true) { box.count += 1 }
        XCTAssertFalse(second)
        box.release?.resume()
        let landed = await first.value
        XCTAssertTrue(landed)
        XCTAssertEqual(box.count, 1)
        XCTAssertTrue(state.details.isEmpty, "a confirmed review drops every loaded detail")
        XCTAssertFalse(state.busy)
    }

    func testRefusalsKeepTheItemWithTheirSentence() async throws {
        let cases: [(Bool, ApiError, String, Bool)] = [
            (true, .http(status: 409, body: #"{"detail":"submission already processed"}"#, contentType: "application/json"), INTAKE_ALREADY_REVIEWED_MESSAGE, true),
            (true, .http(status: 422, body: #"{"detail":{"code":"intake_answers_unprocessable","message":"server text"}}"#, contentType: "application/json"), INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE, false),
            (true, .http(status: 404, body: #"{"detail":"submission not found"}"#, contentType: "application/json"), "This submission is no longer available.", false),
            (false, .http(status: 500, body: "{}", contentType: "application/json"), "Could not reject this submission.", false),
        ]
        for (approve, error, copy, refresh) in cases {
            let state = IntakeReviewState()
            let sub = try submission()
            await state.openDetail("sub-1") { sub }
            let landed = await state.review(approve: approve) { throw error }
            XCTAssertFalse(landed)
            XCTAssertEqual(state.reviewError, copy)
            XCTAssertEqual(state.offerRefresh, refresh)
            XCTAssertTrue(state.canApprove("sub-1"), "the item and its loaded answers stay")
        }
    }

    func testRefreshAfterAlreadyReviewedClearsTheMessageAndDetails() async throws {
        let state = IntakeReviewState()
        let sub = try submission()
        await state.openDetail("sub-1") { sub }
        _ = await state.review(approve: true) {
            throw ApiError.http(status: 409, body: #"{"detail":"submission already processed"}"#, contentType: "application/json")
        }
        state.invalidate()
        XCTAssertNil(state.reviewError)
        XCTAssertFalse(state.offerRefresh)
        XCTAssertTrue(state.details.isEmpty)
    }

    // MARK: - The raw-answers reader (same vectors as Android IntakeReviewTest)

    func testDetailLinesReadOnlyLabelStringsAndNeverTheCodeSystem() throws {
        let answers = try JSONDecoder().decode([String: JSONValue].self, from: Data(#"""
            {"demographics":{"sex":"female","birth_date":"1990-01-02","blood_type":7},
             "conditions":[{"label":"Asthma","display":"Asthma (childhood)","code_system":7},{"label":"Gout","code_system":{"x":1}},{"display":5}],
             "medications":[{"name":"Salbutamol"}],"allergies":[{"substance":"Penicillin","code_system":"old-system"}],
             "procedures":[{"name":"Appendectomy"}],"family_history":[{"condition":"Diabetes","code_system":null}],
             "immunizations":[{"vaccine":"MMR"}],"lifestyle":{"smoking":"never","alcohol":3},
             "screeners":[{"key":"phq9","answers":{"q1":1}}],"unknown_domain":[{"label":"ignored"}]}
            """#.utf8))
        XCTAssertEqual(intakeDetailLines(answers), [
            IntakeDetailLine(label: "Profile", value: "female, 1990-01-02"),
            IntakeDetailLine(label: "Conditions", value: "Asthma (childhood), Gout"),
            IntakeDetailLine(label: "Medications", value: "Salbutamol"),
            IntakeDetailLine(label: "Allergies", value: "Penicillin"),
            IntakeDetailLine(label: "Procedures", value: "Appendectomy"),
            IntakeDetailLine(label: "Family history", value: "Diabetes"),
            IntakeDetailLine(label: "Vaccines", value: "MMR"),
            IntakeDetailLine(label: "Lifestyle", value: "never"),
            IntakeDetailLine(label: "Questionnaires", value: "PHQ9"),
        ])
        XCTAssertEqual(intakeDetailLines([:]), [])
        XCTAssertEqual(intakeDetailLines(nil), [])
        XCTAssertEqual(intakeDetailLines(["conditions": .string("not-a-list"), "demographics": .number(3)]), [])
    }

    func testTheReviewCopyIsExact() {
        XCTAssertEqual(INTAKE_NO_ANSWERS, "No answers were provided.")
        XCTAssertEqual(INTAKE_VIEW_DETAILS, "View submitted details")
        XCTAssertEqual(INTAKE_HIDE_DETAILS, "Hide submitted details")
        XCTAssertEqual(INTAKE_REFRESH, "Refresh")
        XCTAssertEqual(INTAKE_REVOKE_FAILED, "Couldn't revoke the link.")
    }

    // MARK: - The section's wiring (no SwiftUI view-test harness here; pin the source)

    func testTheSectionReadsMetadataPagesAndGatesApproveOnTheDetail() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: app.appendingPathComponent("Screens/IntakeWizard.swift"), encoding: .utf8)
        let section = try XCTUnwrap(source.components(separatedBy: "// MARK: - Pending review").dropFirst().first)
        XCTAssertTrue(section.contains("repo.intakeSubmissionHistory(familyId, memberId: memberId, status: \"pending\")"))
        XCTAssertFalse(section.contains(".filter { $0.member_id == memberId }"), "the person filter is the server's")
        XCTAssertTrue(section.contains("HistoryContinuation(rows: $subs, state: $more"))
        XCTAssertTrue(section.contains("more.complete ? \"Intake to review (\\(pending.count))\" : \"Intake to review\""))
        XCTAssertTrue(section.contains(".disabled(!canApprove)"))
        XCTAssertTrue(section.contains("if expanded { onOpen() }"), "answers are read only when opened")
        XCTAssertFalse(section.contains("try? await"))
    }
}
