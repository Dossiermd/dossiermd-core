import XCTest
@testable import DossierMD

// TWIN: Android OnboardingShellTest.kt (OnboardingShellLogicTest) ↔ web onboardingRecap.test.ts /
// GettingStartedWizard goal-gate tests.
//
// The pure shell decisions: screen order, goal-gate state, the discard decision, the recap. The
// Android draft-holder and end-to-end wizard cases are not ported as XCTests: the iOS draft holders
// are private to Screens/Onboarding.swift, so `OnboardingWriteSitesTests` pins them as source
// tripwires instead.
final class OnboardingShellTests: XCTestCase {
    private let manager = GoalContext(canManage: true, soloMembers: false, soloUsers: false, emailInEnabled: true, medicationsEnabled: true, labsEnabled: true, documentsEnabled: true)
    private let solo = GoalContext(canManage: true, soloMembers: true, soloUsers: true, emailInEnabled: true, medicationsEnabled: true, labsEnabled: true, documentsEnabled: true)
    private let base = ["profile", "member", "record", "measurement", "document"]

    func testZeroGoalsGoStraightFromTheGateToTheRecap() {
        XCTAssertEqual(base + ["goals", "recap"], wizardKeys(base, [], manager))
    }

    func testTickedGoalsAddTheirStepsInFixedOrderBetweenTheGateAndTheRecap() {
        XCTAssertEqual(
            base + ["goals"] + ["medication", "lab", "device", "targets"] + ["recap"],
            wizardKeys(base, ["everyday", "condition"], manager))
    }

    func testAGoalWhoseStepsAreAllFilteredOutAddsNoEmptyScreen() {
        // "documents" without the flag or manager role keeps only moreDocuments; nothing is left over,
        // so no dead "Step 1 of 0".
        let member = GoalContext(canManage: false, soloMembers: false, soloUsers: false, emailInEnabled: false, medicationsEnabled: true, labsEnabled: true, documentsEnabled: true)
        XCTAssertEqual(base + ["goals", "moreDocuments", "recap"], wizardKeys(base, ["documents"], member))
        let keys = wizardKeys(base, ["condition", "family", "documents", "everyday"], member)
        XCTAssertTrue(keys.allSatisfy { !["device", "invite", "emailIn"].contains($0) })
    }

    func testTheGatePreTicksStoredGoalsAndDropsUnknownOrUnofferedOnes() {
        XCTAssertEqual(["condition", "documents"], gateSelection(["documents", "bogus", "condition"], manager))
        XCTAssertEqual(["condition"], gateSelection(["family", "condition"], solo))
        XCTAssertEqual([], gateSelection(nil, manager))
        XCTAssertEqual([], gateSelection("family", manager))
    }

    func testTogglingKeepsRegistryOrderAndIgnoresAnOfferedOutGoal() {
        XCTAssertEqual(["condition", "everyday"], toggleGoal(["everyday"], "condition", manager))
        XCTAssertEqual(["everyday"], toggleGoal(["condition", "everyday"], "condition", manager))
        XCTAssertEqual([], toggleGoal([], "family", solo))
    }

    func testGoalsAreSavedOnlyWhenTheyDifferFromWhatIsStored() {
        XCTAssertFalse(goalsChanged(["family", "condition"], ["condition", "family"]))
        XCTAssertFalse(goalsChanged([String](), []))
        XCTAssertTrue(goalsChanged([String](), ["condition"]))
        XCTAssertTrue(goalsChanged(["condition"], []))
    }

    func testTheDiscardPromptShowsOnlyForTypedInputAndNeverBesideTheUnconfirmedSavePrompt() {
        XCTAssertFalse(needsDiscardConfirm(dirty: false, unresolved: false))
        XCTAssertTrue(needsDiscardConfirm(dirty: true, unresolved: false))
        XCTAssertFalse(needsDiscardConfirm(dirty: true, unresolved: true))
        XCTAssertFalse(needsDiscardConfirm(dirty: false, unresolved: true))
    }

    func testReplayStartsOnTheScreenHoldingAnUnresolvedAttemptElseTheFirst() {
        // TWIN: Android OnboardingShellTest.replayStartsOnTheScreenHoldingAnUnresolvedAttemptElseTheFirst.
        let keys = ["profile", "member", "record", "measurement", "document", "goals", "medication", "recap"]
        XCTAssertEqual(0, replayStartStep(keys, nil))
        XCTAssertEqual(0, replayStartStep(keys, "lab")) // not on the list
        XCTAssertEqual(6, replayStartStep(keys, "medication"))
        XCTAssertEqual(1, replayStartStep(keys, "member"))
    }

    func testNativeCopyEqualsTheWebCopy() {
        // TWIN: web onboardingRecap.ts GROUPS, GoalGate.tsx hint and followUps.tsx titles/descriptions.
        XCTAssertEqual("Measurements", RECAP_KIND_TITLES["measurement"])
        XCTAssertEqual("Connected devices", RECAP_KIND_TITLES["device"])
        XCTAssertEqual("Pick any that fit, or none. We'll suggest a few extra steps to match.", GOAL_GATE_HINT)
        XCTAssertEqual("Type in one result from a recent test. You can add the full report later.",
                       followUpDef(FollowUpKey.lab).description)
        XCTAssertEqual("Add your close relatives", followUpDef(FollowUpKey.relatives).title)
        XCTAssertEqual("Invite someone to join", followUpDef(FollowUpKey.invite).title)
        XCTAssertEqual("Set up your email-in address", followUpDef(FollowUpKey.emailIn).title)
        XCTAssertEqual("Pick a few daily goals. All optional.",
                       followUpDef(FollowUpKey.targets).description)
    }

    func testTheDiscardCopyIsTheFrozenCopy() {
        XCTAssertEqual("Discard what you've typed?", DISCARD_TITLE)
        XCTAssertEqual("Discard", DISCARD_CONFIRM)
        XCTAssertEqual("Keep editing", DISCARD_KEEP)
    }

    func testRecapGroupsFollowTheFixedKindOrderAndKeepEachKindsItemsInSaveOrder() {
        let items = [
            RecapItem(kind: "document", id: "", label: "Document", route: "documents/m"),
            RecapItem(kind: "member", id: "p2", label: "Anna", route: "person/p2"),
            RecapItem(kind: "record", id: "r1", label: "Asthma", route: "records"),
            RecapItem(kind: "member", id: "p3", label: "Ben", route: "person/p3"),
        ]
        let groups = recapGroups(items)
        XCTAssertEqual(["member", "record", "document"], groups.map(\.kind))
        XCTAssertEqual(["People", "Health records", "Documents"], groups.map(\.title))
        XCTAssertEqual(["Anna", "Ben"], groups[0].items.map(\.label))
    }

    func testARetriedSaveListsOnceButUnidentifiedItemsAreNeverCollapsed() {
        let twice = [
            RecapItem(kind: "record", id: "r1", label: "Asthma", route: "records"),
            RecapItem(kind: "record", id: "r1", label: "Asthma", route: "records"),
        ]
        XCTAssertEqual(1, recapGroups(twice).first?.items.count)
        let readings = [
            RecapItem(kind: "measurement", id: "", label: "Weight reading", route: "m"),
            RecapItem(kind: "measurement", id: "", label: "Weight reading", route: "m"),
        ]
        XCTAssertEqual(2, recapGroups(readings).first?.items.count)
    }

    func testNothingSavedIsAnEmptyRecapWithTheFrozenSentence() {
        XCTAssertEqual([], recapGroups([]))
        XCTAssertEqual("Nothing was saved this time. You can add anything later from the menu.", RECAP_NOTHING_SAVED)
    }

    func testAnUnknownKindStillGetsAGroupAfterTheKnownOnes() {
        let groups = recapGroups([
            RecapItem(kind: "zzz", id: "1", label: "Thing", route: "r"),
            RecapItem(kind: "member", id: "2", label: "Anna", route: "p"),
        ])
        XCTAssertEqual(["member", "zzz"], groups.map(\.kind))
        XCTAssertEqual("Zzz", groups.last?.title)
    }
}
