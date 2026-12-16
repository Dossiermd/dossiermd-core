import XCTest
@testable import DossierMD

/// The policy used by the real screen before protected reads and one-shot take presentation.
/// Run with the iOS test target on a Mac; pure declarations also run in a Linux harness.
final class AssessmentEntryPolicyTests: XCTestCase {
    private let local = MemberDto(id: "local", display_name: "Maya")
    private let linked = MemberDto(id: "linked", display_name: "Robert", linked_unit_name: "Other unit")

    private func policy(_ members: [MemberDto]?, target: String = "local", editable: Bool = true,
                        enabled: Bool = true, keys: [String]? = ["phq9"]) -> AssessmentEntryPolicy {
        AssessmentEntryPolicy(memberId: target, members: members, editable: editable,
                              featureEnabled: enabled, requestedKey: "phq9", catalogKeys: keys)
    }

    func testDelayedRosterDoesNotReadOrConsumeBeforeResolution() {
        var consumed = false
        let waiting = policy(nil)
        XCTAssertFalse(waiting.canRead)
        XCTAssertFalse(waiting.canTake)
        XCTAssertNil(waiting.consumeTake(consumed: &consumed))
        XCTAssertFalse(consumed)
        XCTAssertEqual(policy([local]).consumeTake(consumed: &consumed), "phq9")
        XCTAssertTrue(consumed)
    }

    func testUnknownLinkedAndHiddenTargetsCannotReadOrWrite() {
        for gate in [policy([local], target: "unknown"), policy([linked], target: "linked"), policy([local], enabled: false)] {
            var consumed = false
            XCTAssertFalse(gate.canRead)
            XCTAssertFalse(gate.canTake)
            XCTAssertNil(gate.consumeTake(consumed: &consumed))
            XCTAssertTrue(consumed)
        }
    }

    func testViewerIntentIsDiscardedRatherThanOpeningAfterRoleUpgrade() {
        var consumed = false
        let viewer = policy([local], editable: false, keys: nil)
        XCTAssertTrue(viewer.canRead)
        XCTAssertFalse(viewer.canTake)
        XCTAssertNil(viewer.consumeTake(consumed: &consumed))
        XCTAssertTrue(consumed)
        XCTAssertNil(policy([local]).consumeTake(consumed: &consumed))
    }

    func testUnknownInstrumentIsConsumedRatherThanOpeningAfterCatalogChange() {
        var consumed = false
        XCTAssertNil(policy([local], keys: ["gad7"]).consumeTake(consumed: &consumed))
        XCTAssertTrue(consumed)
        XCTAssertNil(policy([local]).consumeTake(consumed: &consumed))
    }

    func testPermittedIntentWaitsForCatalogAndOpensOnlyOnce() {
        var consumed = false
        XCTAssertNil(policy([local], keys: nil).consumeTake(consumed: &consumed))
        XCTAssertFalse(consumed)
        XCTAssertEqual(policy([local]).consumeTake(consumed: &consumed), "phq9")
        XCTAssertNil(policy([local]).consumeTake(consumed: &consumed))
    }

    func testFailedCatalogRefreshKeepsTheLoadedInstrumentAndCrisisResources() throws {
        let loaded = try JSONDecoder().decode(QuestionnaireCatalogOut.self, from: Data(#"{"questionnaires":[{"key":"phq9","name":"PHQ-9","short_name":"PHQ-9","category":"mental_health","description":"Symptoms","instructions":"Choose an answer","disclaimer":"Screening aid","citation":"PHQ-9","max_score":27,"questions":[],"bands":[]}],"crisis_resources":{"country":"GB","lines":[],"fallback_url":"https://findahelpline.com","emergency_hint":"Call emergency services."}}"#.utf8))
        var catalog = AssessmentCatalogState()
        catalog.accept(.failed("First read failed."))
        XCTAssertNil(catalog.value)
        catalog.accept(.loaded(loaded))
        catalog.accept(.loading)
        XCTAssertEqual(["phq9"], catalog.value?.questionnaires.map(\.key))
        catalog.accept(.failed("Refresh failed."))
        XCTAssertEqual("Refresh failed.", catalog.state.error)
        XCTAssertEqual(["phq9"], catalog.value?.questionnaires.map(\.key))
        XCTAssertEqual("Call emergency services.", catalog.value?.crisis_resources.emergency_hint)
        // A real successful replacement remains authoritative, even when the catalog is empty.
        catalog.accept(.loaded(QuestionnaireCatalogOut(questionnaires: [], crisis_resources: loaded.crisis_resources)))
        XCTAssertEqual([], catalog.value?.questionnaires)
    }

    func testFirstCatalogFailureRemainsUnavailableUntilRetrySucceeds() {
        var catalog = AssessmentCatalogState()
        catalog.accept(.failed("First read failed."))
        XCTAssertNil(catalog.value)
        XCTAssertEqual("First read failed.", catalog.state.error)
        catalog.accept(.loading)
        XCTAssertTrue(catalog.state.isLoading)
        XCTAssertNil(catalog.value)
        catalog.accept(.loaded(QuestionnaireCatalogOut(questionnaires: [], crisis_resources:
            CrisisResourcesOut(country: "GB", lines: [], fallback_url: "https://example.test/help",
                emergency_hint: "Synthetic guidance."))))
        XCTAssertNotNil(catalog.value)
        XCTAssertNil(catalog.state.error)
    }

    func testFirstCatalogFailureWithEmptyHistoryKeepsTheHistoryGateClosedThroughRetry() {
        var catalog = AssessmentCatalogState()
        var history = AssessmentHistoryState()
        history.accept(.loaded([]), owner: "family|local")
        XCTAssertEqual([], history.read.value?.map(\.id))
        XCTAssertTrue(catalog.read.isLoading)
        XCTAssertNil(catalog.read.value)
        catalog.accept(.failed("Catalogue unavailable."))
        XCTAssertEqual("Catalogue unavailable.", catalog.read.error)
        XCTAssertNil(catalog.read.value)
        XCTAssertEqual("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.", emergencySectionError("questionnaires"))
        catalog.accept(.loading)
        XCTAssertTrue(catalog.read.isLoading)
        XCTAssertNil(catalog.read.value)
        XCTAssertEqual([], history.read.value?.map(\.id))
        catalog.accept(.loaded(QuestionnaireCatalogOut(questionnaires: [], crisis_resources:
            CrisisResourcesOut(country: "GB", lines: [], fallback_url: "https://example.test/help",
                emergency_hint: "Synthetic guidance."))))
        XCTAssertNotNil(catalog.read.value)
        XCTAssertNil(catalog.read.error)
        XCTAssertEqual([], history.read.value?.map(\.id))
    }

    func testCatalogAndEmptyHistoryReadMatrixOnlyOpensBothKnownGates() {
        let loaded = QuestionnaireCatalogOut(questionnaires: [], crisis_resources:
            CrisisResourcesOut(country: "GB", lines: [], fallback_url: "https://example.test/help",
                emergency_hint: "Synthetic guidance."))
        let states = ["first-pending", "first-failed", "known", "refresh-failed"]
        for (catalogIndex, catalogLabel) in states.enumerated() {
            for (historyIndex, historyLabel) in states.enumerated() {
                var catalog = AssessmentCatalogState()
                var history = AssessmentHistoryState()
                if catalogIndex >= 2 { catalog.accept(.loaded(loaded)) }
                if historyIndex >= 2 { history.accept(.loaded([]), owner: "family|local") }
                if catalogIndex == 1 || catalogIndex == 3 { catalog.accept(.failed("Catalogue unavailable.")) }
                if historyIndex == 1 || historyIndex == 3 { history.accept(.failed("History unavailable."), owner: "family|local") }
                let context = "catalogue=\(catalogLabel), history=\(historyLabel)"
                XCTAssertEqual(catalogIndex >= 2, catalog.read.value != nil, context)
                XCTAssertEqual(historyIndex >= 2, history.read.value != nil, context)
                if catalogIndex >= 2 && historyIndex >= 2 {
                    XCTAssertEqual([], history.read.value?.map(\.id), context)
                }
            }
        }
    }

    func testFailedPeopleRefreshKeepsTheTakePolicyAllowed() {
        var members = AssessmentMembersState()
        members.accept(.loaded([local]))
        XCTAssertTrue(policy(members.value).canTake)
        members.accept(.loading)
        XCTAssertTrue(policy(members.value).canTake)
        members.accept(.failed("People refresh failed."))
        XCTAssertEqual("People refresh failed.", members.state.error)
        XCTAssertTrue(policy(members.value).canRead)
        XCTAssertTrue(policy(members.value).canTake)
        // An authoritative successful replacement still closes a now-unavailable person's take.
        members.accept(.loaded([]))
        XCTAssertFalse(policy(members.value).canRead)
        XCTAssertFalse(policy(members.value).canTake)
        XCTAssertNil(members.state.error)
    }

    func testFirstPeopleFailureHasNoRosterUntilRetrySucceeds() {
        var members = AssessmentMembersState()
        members.accept(.failed("First read failed."))
        XCTAssertNil(members.value)
        XCTAssertFalse(policy(members.value).canRead)
        members.accept(.loading)
        XCTAssertTrue(members.state.isLoading)
        XCTAssertNil(members.value)
        members.accept(.loaded([local]))
        XCTAssertTrue(policy(members.value).canTake)
        XCTAssertNil(members.state.error)
    }

    private func historyRow(_ id: String = "assessment", score: Int = 3) -> AssessmentOut {
        AssessmentOut(id: id, member_id: "local", questionnaire_key: "phq9", taken_on: "2026-10-10",
            score: score, max_score: 27, interpretation: "Recorded", severity: "none", band_severity: "none",
            flags: [], answers: ["q1": score], notes: "Synthetic note", created_at: "2026-10-10T09:00:00Z")
    }

    func testFirstHistoryFailureStaysUnavailableThroughRetryUntilSuccess() {
        var history = AssessmentHistoryState()
        history.accept(.failed("History unavailable."), owner: "family|local")
        XCTAssertNil(history.read.value)
        XCTAssertEqual("History unavailable.", history.read.error)
        history.accept(.loading, owner: "family|local")
        XCTAssertTrue(history.read.isLoading)
        XCTAssertNil(history.read.value)
        history.accept(.loaded([historyRow()]), owner: "family|local")
        XCTAssertEqual(["assessment"], history.read.value?.map(\.id))
        XCTAssertNil(history.state.error)
    }

    func testFailedHistoryRefreshKeepsResultsUntilSuccessfulReplacementIncludingEmpty() {
        var history = AssessmentHistoryState()
        history.accept(.loaded([historyRow()]), owner: "family|local")
        history.accept(.loading, owner: "family|local")
        XCTAssertEqual([3], history.read.value?.map(\.score))
        history.accept(.failed("Refresh unavailable."), owner: "family|local")
        XCTAssertEqual("Refresh unavailable.", history.state.error)
        XCTAssertEqual(["Synthetic note"], history.read.value?.compactMap(\.notes))
        XCTAssertEqual([3], history.read.value?.map(\.score))
        history.accept(.loaded([historyRow("replacement", score: 6)]), owner: "family|local")
        XCTAssertEqual(["replacement"], history.read.value?.map(\.id))
        XCTAssertNil(history.state.error)
        history.accept(.loaded([]), owner: "family|local")
        XCTAssertEqual([], history.read.value?.map(\.id))
    }

    func testFailedCatalogAndHistoryRefreshKeepsBothValuesAndErrorsUntilRecovery() throws {
        let loaded = try JSONDecoder().decode(QuestionnaireCatalogOut.self, from: Data(#"{"questionnaires":[{"key":"phq9","name":"PHQ-9","short_name":"PHQ-9","category":"mental_health","description":"Symptoms","instructions":"Choose an answer","disclaimer":"Screening aid","citation":"PHQ-9","max_score":27,"questions":[],"bands":[]}],"crisis_resources":{"country":"GB","lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic guidance."}}"#.utf8))
        var catalog = AssessmentCatalogState()
        var history = AssessmentHistoryState()
        catalog.accept(.loaded(loaded))
        history.accept(.loaded([historyRow()]), owner: "family|local")
        catalog.accept(.loading)
        history.accept(.loading, owner: "family|local")
        XCTAssertEqual(["phq9"], catalog.value?.questionnaires.map(\.key))
        XCTAssertEqual([3], history.read.value?.map(\.score))
        catalog.accept(.failed("Catalogue refresh unavailable."))
        history.accept(.failed("History refresh unavailable."), owner: "family|local")
        XCTAssertEqual("Catalogue refresh unavailable.", catalog.state.error)
        XCTAssertEqual("History refresh unavailable.", history.state.error)
        XCTAssertEqual(["phq9"], catalog.value?.questionnaires.map(\.key))
        XCTAssertEqual([3], history.read.value?.map(\.score))
        XCTAssertTrue(policy([local], keys: catalog.value?.questionnaires.map(\.key)).canTake)
        catalog.accept(.loaded(loaded))
        history.accept(.loaded([historyRow("replacement", score: 6)]), owner: "family|local")
        XCTAssertNil(catalog.state.error)
        XCTAssertNil(history.state.error)
        XCTAssertEqual([6], history.read.value?.map(\.score))
    }

    func testAnotherPersonsHistoryIsUnknownBeforeItsReadStartsAndAfterItsFailure() {
        var history = AssessmentHistoryState()
        history.accept(.loaded([historyRow()]), owner: "family|local")
        let next = scopedRead(history.read, readScope: history.owner, owner: "family|other")
        XCTAssertTrue(next.isLoading)
        XCTAssertNil(next.value)
        history.accept(.loading, owner: "family|other")
        XCTAssertNil(history.read.value)
        history.accept(.failed("Other history unavailable."), owner: "family|other")
        XCTAssertNil(history.read.value)
        XCTAssertEqual("Other history unavailable.", history.read.error)
    }

    func testUnavailableTakeReportsTheNoticeOnlyForTheConsumedRequest() {
        let entry = AssessmentEntryPolicy(memberId: "local", members: [local], editable: true,
            featureEnabled: true, requestedKey: "mem8", catalogKeys: [], unavailableKeys: ["mem8"])
        var consumed = false
        var notice: String?
        XCTAssertNil(entry.consumeTake(consumed: &consumed, notice: &notice))
        XCTAssertEqual("This questionnaire isn't available for new assessments.", notice)
        XCTAssertTrue(consumed)
        notice = nil
        XCTAssertNil(entry.consumeTake(consumed: &consumed, notice: &notice))
        XCTAssertNil(notice)
    }

    func testUnknownTakeReportsTheNoticeOnlyAfterTheCatalogLoads() {
        var consumed = false
        var notice: String?
        let waiting = AssessmentEntryPolicy(memberId: "local", members: [local], editable: true,
            featureEnabled: true, requestedKey: "unknown-instrument", catalogKeys: nil)
        XCTAssertNil(waiting.consumeTake(consumed: &consumed, notice: &notice))
        XCTAssertFalse(consumed)
        XCTAssertNil(notice)
        let loaded = AssessmentEntryPolicy(memberId: "local", members: [local], editable: true,
            featureEnabled: true, requestedKey: "unknown-instrument", catalogKeys: ["phq9"])
        XCTAssertNil(loaded.consumeTake(consumed: &consumed, notice: &notice))
        XCTAssertTrue(consumed)
        XCTAssertEqual("This questionnaire isn't available for new assessments.", notice)
        notice = nil
        XCTAssertNil(loaded.consumeTake(consumed: &consumed, notice: &notice))
        XCTAssertNil(notice)
    }

    func testViewerConsumesUnknownAndUnavailableTakeIntentsSilently() {
        for requested in ["unknown-instrument", "mem8"] {
            var consumed = false
            var notice: String?
            // Consume before the catalog loads, so a later role change cannot revive the link.
            let viewer = AssessmentEntryPolicy(memberId: "local", members: [local], editable: false,
                featureEnabled: true, requestedKey: requested, catalogKeys: nil, unavailableKeys: ["mem8"])
            XCTAssertNil(viewer.consumeTake(consumed: &consumed, notice: &notice))
            XCTAssertTrue(consumed)
            XCTAssertNil(notice)
            let writer = AssessmentEntryPolicy(memberId: "local", members: [local], editable: true,
                featureEnabled: true, requestedKey: requested, catalogKeys: ["phq9"], unavailableKeys: ["mem8"])
            XCTAssertNil(writer.consumeTake(consumed: &consumed, notice: &notice))
            XCTAssertNil(notice)
        }
    }

    // Source-level request/policy coverage; actual SwiftUI sheet identity needs a Mac UI run.
    func testCancelledRequestStaysConsumedUntilAnotherExplicitSurveyRequest() {
        let route = "assessments/local?take=phq9"
        let first = nextAssessmentRequestGeneration(for: route, current: 0)
        var consumedByRequest: [Int: Bool] = [:]
        XCTAssertEqual(policy([local]).consumeTake(consumed: &consumedByRequest[first, default: false]), "phq9")
        // Cancelling/refreshing keeps this entry and its consumed bit. A catalog reload cannot reopen it.
        XCTAssertNil(policy([local], keys: nil).consumeTake(consumed: &consumedByRequest[first, default: false]))
        XCTAssertNil(policy([local]).consumeTake(consumed: &consumedByRequest[first, default: false]))
        let second = nextAssessmentRequestGeneration(for: route, current: first)
        XCTAssertNotEqual(second, first)
        XCTAssertEqual(policy([local]).consumeTake(consumed: &consumedByRequest[second, default: false]), "phq9")
        XCTAssertNil(policy([local]).consumeTake(consumed: &consumedByRequest[second, default: false]))
    }

    func testFreshRequestGenerationsCannotBypassEntryGates() {
        let blocked = [policy([local], editable: false), policy([local], enabled: false),
                       policy([local], target: "unknown"), policy([linked], target: "linked"),
                       policy([local], keys: ["gad7"])]
        for gate in blocked {
            var generation = 0
            var consumedByRequest: [Int: Bool] = [:]
            for _ in 0..<2 {
                generation = nextAssessmentRequestGeneration(for: "assessments/local?take=phq9", current: generation)
                XCTAssertNil(gate.consumeTake(consumed: &consumedByRequest[generation, default: false]))
                XCTAssertTrue(consumedByRequest[generation] == true)
                // A later role/catalog change must not turn this rejected request into a presentation.
                XCTAssertNil(policy([local]).consumeTake(consumed: &consumedByRequest[generation, default: false]))
            }
        }
    }
}
