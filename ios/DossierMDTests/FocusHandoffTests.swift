import XCTest
@testable import DossierMD

// Twin: Android FocusHandoffTest.kt (the pure policy) and FocusHandoffHostTest.kt (the host), case
// for case where the platforms share a lifecycle. A manual queue stands in for the
// host's main-actor turns, so every "frame" is explicit. Policy pins only: the actual-host lifecycle
// and VoiceOver/keyboard delivery are DossierMDUITests/FocusNavigationAccessibilityTests and the
// owner's device pass.
@MainActor
final class FocusHandoffTests: XCTestCase {
    private var calls: [String] = []
    private var queue: [@MainActor () -> Void] = []
    /// Work the host asked to run after `FOCUS_PRESENT_DEADLINE`; `deadlinePasses()` runs it.
    private var delayed: [@MainActor () -> Void] = []

    private func makeHost() -> FocusHandoffHost {
        FocusHandoffHost(
            schedule: { [unowned self] work in self.queue.append(work) },
            after: { [unowned self] _, work in self.delayed.append(work) }
        )
    }

    private func deadlinePasses() {
        let now = delayed
        delayed.removeAll()
        now.forEach { $0() }
    }

    /// One turn: run what is queued now; work it schedules waits for the next turn.
    private func turns(_ count: Int = 1) {
        for _ in 0..<count {
            let now = queue
            queue.removeAll()
            now.forEach { $0() }
        }
    }

    private func target(_ name: String, available: @escaping () -> Bool = { true }, accepts: Bool = true) -> FocusReturnTarget {
        FocusReturnTarget(isAvailable: available, requestFocus: { [unowned self] in
            self.calls.append(name)
            return accepts
        })
    }

    /// The controller holds a launcher weakly; its view keeps it alive in the app.
    private var anchors: [FocusAnchor] = []

    /// A registered launcher (as the shell's Add), mounted until the test detaches it.
    private func anchor(_ name: String) -> FocusAnchor {
        let anchor = FocusAnchor()
        anchors.append(anchor)
        attach(anchor, name)
        return anchor
    }

    private func attach(_ anchor: FocusAnchor, _ name: String) {
        anchor.attach { [unowned self] in self.calls.append(name) }
    }

    // MARK: - the pure policy (Android FocusHandoffTest)

    func testDetachedLauncherUsesHeadingAfterFinalClose() {
        var available = true
        var calls: [String] = []
        let focus = FocusHandoff()
        focus.begin(FocusReturnTarget(isAvailable: { available }, requestFocus: {
            calls.append("launcher"); return true
        }))
        focus.handoff()
        XCTAssertEqual(calls, [])
        available = false
        focus.finish(fallback: FocusReturnTarget(isAvailable: { true }, requestFocus: {
            calls.append("heading"); return true
        }))
        XCTAssertEqual(calls, ["heading"])
        focus.clear()
        XCTAssertEqual(calls, ["heading"])
    }

    func testFailedRequestFallsThroughToHeading() {
        let focus = FocusHandoff()
        focus.begin(target("launcher", accepts: false))
        focus.finish(fallback: target("heading"))
        XCTAssertEqual(calls, ["launcher", "heading"])
    }

    func testIndependentFlowsRetainTheirOwnLaunchers() {
        let parent = FocusHandoff()
        let child = FocusHandoff()
        let fallback = target("heading")
        parent.begin(target("page launcher"))
        child.begin(target("editor control"))
        child.finish(fallback: fallback)
        XCTAssertEqual(calls, ["editor control"])
        parent.finish(fallback: fallback)
        XCTAssertEqual(calls, ["editor control", "page launcher"])
    }

    func testSessionClearCancelsPendingReturn() {
        let launcher = target("launcher")
        let focus = FocusHandoff()
        focus.begin(launcher)
        focus.handoff()
        focus.clear()
        focus.finish(fallback: launcher)
        XCTAssertEqual(calls, [])
    }

    func testHiddenOrDisabledTargetsAreNeverRequested() {
        let unavailable = target("unavailable", available: { false })
        let focus = FocusHandoff()
        focus.begin(unavailable)
        focus.finish(fallback: unavailable)
        XCTAssertEqual(calls, [])
    }

    func testFinishConsumesThePresentationBeforeCallingOut() {
        let focus = FocusHandoff()
        let fallback = target("fallback")
        focus.begin(FocusReturnTarget(isAvailable: { true }, requestFocus: { [unowned self] in
            self.calls.append("launcher")
            focus.finish(fallback: fallback) // re-entrant: already consumed
            return true
        }))
        focus.finish(fallback: fallback)
        XCTAssertEqual(calls, ["launcher"])
    }

    func testALauncherBegunOnAnotherRouteIsSkipped() {
        let focus = FocusHandoff()
        focus.begin(target("launcher"), route: "person/mem-2")
        focus.finish(fallback: target("people-heading"), route: "people")
        XCTAssertEqual(calls, ["people-heading"])
        // Only a launcher begun without a route (the shell's Add) crosses routes.
        let root = FocusHandoff()
        root.begin(target("add"))
        root.finish(fallback: target("never"), route: "measurements/mem-1")
        XCTAssertEqual(calls, ["people-heading", "add"])
    }

    // MARK: - the host (Android FocusHandoffHostTest)

    /// Add → quick add → a page's form (routed). Twin: Android `routedLaunch`.
    private func routedLaunch(_ host: FocusHandoffHost, to destination: String) -> FocusAnchor {
        host.routeChanged("me", arrival: false)
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd, path: destination)
        host.dismissed(quickAdd)
        host.routeChanged(destination)
        host.registerHeading("destination", route: destination, target: target("heading"))
        turns(3)
        XCTAssertEqual(calls, [], "nothing takes focus between the sheet and the page's form")
        return add
    }

    /// After the launch ended, the next dialog on the route keeps its own launch, never Add's.
    private func nextDialogReturnsLocally(_ host: FocusHandoffHost, on route: String) {
        let next = FocusPresentation()
        host.open(next, from: nil, route: route)
        host.dismissed(next)
        turns(2)
    }

    func testRootLaunchCrossesRoutesAndReturnsToAddOnlyOnTheFinalClose() {
        let host = makeHost()
        _ = routedLaunch(host, to: "measurements/mem-1")
        let reading = FocusPresentation()
        host.open(reading, from: nil, route: "measurements/mem-1") // ConsumeQuickAdd's trigger claims it
        turns(2)
        XCTAssertEqual(calls, [])
        host.dismissed(reading)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
    }

    /// Android: aRoutedLaunchBegunOnARouteEndsOnTheDestinationHeadingNotItsLauncher.
    func testRoutedLaunchBegunOnARouteEndsOnTheDestinationHeading() {
        let host = makeHost()
        host.routeChanged("supplements/mem-1", arrival: false)
        host.registerHeading("supplements", route: "supplements/mem-1", target: target("supplements-heading"))
        let logDose = anchor("launcher")
        let doseSheet = FocusPresentation()
        host.open(doseSheet, from: logDose.target, route: "supplements/mem-1")
        host.handoff(from: doseSheet, path: "medications/mem-1")
        host.dismissed(doseSheet)
        host.routeChanged("medications/mem-1")
        host.registerHeading("medications", route: "medications/mem-1", target: target("medications-heading"))
        turns(3)
        XCTAssertEqual(calls, [])
        let form = FocusPresentation()
        host.open(form, from: nil, route: "medications/mem-1")
        turns()
        XCTAssertEqual(calls, [])
        host.dismissed(form)
        turns(2)
        XCTAssertEqual(calls, ["medications-heading"])
    }

    func testAFinalCloseThatLeavesItsRouteFocusesTheArrivalHeadingNotTheDepartingLauncher() {
        let host = makeHost()
        host.routeChanged("person/mem-2", arrival: false)
        let manage = anchor("launcher")
        let confirm = FocusPresentation()
        host.open(confirm, from: manage.target, route: "person/mem-2")
        host.dismissed(confirm)
        host.routeChanged("people") // the confirmation popped its page in the same update
        host.registerHeading("people", route: "people", target: target("people-heading"))
        turns(3)
        XCTAssertEqual(calls, ["people-heading"])
    }

    func testAnArrivalHeadingThatRegistersLateStillTakesTheLeavingCloseFocus() {
        let host = makeHost()
        host.routeChanged("person/mem-2", arrival: false)
        let manage = anchor("launcher")
        let confirm = FocusPresentation()
        host.open(confirm, from: manage.target, route: "person/mem-2")
        host.dismissed(confirm)
        host.routeChanged("people")
        turns(2)
        XCTAssertEqual(calls, [])
        host.registerHeading("people", route: "people", target: target("people-heading"))
        turns(2)
        XCTAssertEqual(calls, ["people-heading"])
    }

    func testFinalCloseWaitsForAReattachingLauncherAndHoldsTheArrivalHeading() {
        let host = makeHost()
        host.routeChanged("me", arrival: false)
        host.registerHeading("me", route: "me", target: target("me-heading"))
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd, path: "person/mem-1/reading")
        host.dismissed(quickAdd)
        host.routeChanged("person/mem-1/reading")
        let page = FocusPresentation()
        host.open(page, from: nil, route: "person/mem-1/reading")
        turns()
        // That route was pushed: the bottom bar holding Add is gone until the page pops.
        add.detach()
        host.dismissed(page)
        host.routeChanged("me")
        turns(3)
        XCTAssertEqual(calls, [], "no arrival heading while the final close still owes Add a return")
        attach(add, "launcher")
        turns(3)
        XCTAssertEqual(calls, ["launcher"])
    }

    func testALauncherThatNeverReattachesFallsBackToTheHeadingAfterTheBound() {
        let host = makeHost()
        host.routeChanged("track", arrival: false)
        host.registerHeading("track", route: "track", target: target("track-heading"))
        let launcher = anchor("launcher")
        let dialog = FocusPresentation()
        host.open(dialog, from: launcher.target, route: "track")
        launcher.detach()
        host.dismissed(dialog)
        turns(FOCUS_LAUNCHER_REATTACH_TURNS + 3)
        XCTAssertEqual(calls, ["track-heading"])
        // A disabled launcher is not waited for at all: it will not come back by re-attaching.
        calls.removeAll()
        attach(launcher, "launcher")
        launcher.enabled = false
        let next = FocusPresentation()
        host.open(next, from: launcher.target, route: "track")
        host.dismissed(next)
        turns(2)
        XCTAssertEqual(calls, ["track-heading"])
    }

    func testUnclaimedTransferFinishesOnceAndCannotDonateItsLauncherToTheNextDialog() {
        let host = makeHost()
        host.routeChanged("me", arrival: false)
        host.registerHeading("me", route: "me", target: target("heading"))
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd) // Dose was picked but its sheet never claimed the flow
        host.dismissed(quickAdd)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
        nextDialogReturnsLocally(host, on: "me")
        XCTAssertEqual(calls, ["launcher", "heading"])
    }

    func testClaimedTransferDoesNotReturnUntilItsDestinationCloses() {
        let host = makeHost()
        host.routeChanged("me", arrival: false)
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        let dose = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd)
        host.open(dose, from: nil, route: nil) // MainShell onDose: the dose sheet claims at once
        host.dismissed(quickAdd)
        turns(2)
        XCTAssertEqual(calls, [])
        host.dismissed(dose)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
    }

    func testInlineConsumptionExpiresTheLaunchAndFocusesTheArrivalHeading() {
        let host = makeHost()
        _ = routedLaunch(host, to: "cycle/mem-1")
        host.destinationConsumed(route: "cycle/mem-1", inline: true)
        turns(3)
        XCTAssertEqual(calls, ["heading"])
        nextDialogReturnsLocally(host, on: "cycle/mem-1")
        XCTAssertEqual(calls, ["heading", "heading"])
    }

    func testADeclinedConsumptionReturnsToTheLauncher() {
        let host = makeHost()
        _ = routedLaunch(host, to: "supplements/mem-1")
        host.destinationConsumed(route: "supplements/mem-1") // a viewer: the trigger opened nothing
        turns(3)
        XCTAssertEqual(calls, ["launcher"])
    }

    func testAClaimingConsumerIsNotExpiredByItsConsumption() {
        let host = makeHost()
        _ = routedLaunch(host, to: "nutrition/mem-1")
        let addFood = FocusPresentation()
        host.open(addFood, from: nil, route: "nutrition/mem-1")
        host.destinationConsumed(route: "nutrition/mem-1")
        turns(3)
        XCTAssertEqual(calls, [])
        host.dismissed(addFood)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
    }

    /// Add opened on the page it adds to: no route change follows the sheet. Android:
    /// explicitlyRoutedSamePathAlsoWaitsForResume.
    func testARoutedLaunchOntoTheRouteAlreadyShownReturnsToAdd() {
        let host = makeHost()
        host.routeChanged("tree", arrival: false)
        host.registerHeading("tree", route: "tree", target: target("heading"))
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd, path: "tree")
        host.dismissed(quickAdd)
        let person = FocusPresentation()
        host.open(person, from: nil, route: "tree")
        host.destinationConsumed(route: "tree")
        turns(3)
        XCTAssertEqual(calls, [])
        host.dismissed(person)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
        nextDialogReturnsLocally(host, on: "tree")
        XCTAssertEqual(calls, ["launcher", "heading"])
    }

    /// Every quick-add form claims Add's launch as it opens. A trigger that only flips its own flag
    /// sends focus back to Add behind the sheet, and nowhere when the sheet closes.
    func testThePersonFormClaimsAndEndsItsLaunch() throws {
        let source = try String(contentsOf: URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/TreeScreen.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("focusHost?.open(addSheet, from: launcher?.target, route: focusRoute)"))
        XCTAssertTrue(source.contains("focusHost?.dismissed(addSheet)"))
        // A save must leave the sheet's host mounted until onDismiss, or focus never returns.
        XCTAssertTrue(source.contains("if addFinished { addFinished = false; addMembers = nil }"))
        XCTAssertTrue(source.contains(".routeFocusFallback()"))
    }

    func testAGateExpiresTheRoutedLaunch() {
        let host = makeHost()
        _ = routedLaunch(host, to: "medications/mem-1")
        host.destinationGated(route: "other") // another route's gate has no effect
        turns(2)
        XCTAssertEqual(calls, [])
        host.destinationGated(route: "medications/mem-1")
        turns(2)
        XCTAssertEqual(calls, ["heading"])
        nextDialogReturnsLocally(host, on: "medications/mem-1")
        XCTAssertEqual(calls, ["heading", "heading"])
    }

    func testANavigationCloseFocusesTheArrivalHeadingNotItsLauncher() {
        let host = makeHost()
        host.routeChanged("me", arrival: false)
        let menu = anchor("menu")
        let sheet = FocusPresentation()
        host.open(sheet, from: menu.target, route: nil)
        host.closeForNavigation(sheet)
        host.routeChanged("journal") // the menu is still on screen: no arrival focus yet
        host.registerHeading("journal", route: "journal", target: target("journal-heading"))
        turns(2)
        XCTAssertEqual(calls, [])
        host.dismissed(sheet)
        turns(3)
        XCTAssertEqual(calls, ["journal-heading"])
    }

    func testAnOrdinaryNavigationFocusesItsHeadingButTheFirstAppearanceDoesNot() {
        let host = makeHost()
        host.registerHeading("me", route: "me", target: target("me-heading"))
        host.routeChanged("me", arrival: false)
        turns(2)
        XCTAssertEqual(calls, [])
        host.registerHeading("journal", route: "journal", target: target("journal-heading"))
        host.routeChanged("journal")
        turns(2)
        XCTAssertEqual(calls, ["journal-heading"])
    }

    func testSessionClearCancelsPendingReturnsAndReleasesPresentations() {
        let host = makeHost()
        host.routeChanged("me", arrival: false)
        host.registerHeading("me", route: "me", target: target("heading"))
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        host.dismissed(quickAdd)
        let open = FocusPresentation()
        host.open(open, from: add.target, route: "me")
        XCTAssertTrue(host.isAlive)
        host.clear()
        // A login/family change clears the host and installs a fresh one (`replaceFocusHost`).
        XCTAssertFalse(host.isAlive)
        turns(3)
        XCTAssertEqual(calls, [])
        XCTAssertFalse(open.mounted, "a released presentation can be tracked by the next session's host")
        let next = makeHost()
        next.open(open, from: nil, route: "me")
        XCTAssertTrue(open.mounted)
    }

    // MARK: - named host-policy cases

    func testNutritionFinalDismissFinishesOnce() {
        let host = makeHost()
        host.routeChanged("nutrition/mem-1", arrival: false)
        host.registerHeading("nutrition", route: "nutrition/mem-1", target: target("heading"))
        let targets = anchor("launcher")
        let sheet = FocusPresentation()
        host.open(sheet, from: targets.target, route: "nutrition/mem-1")
        host.open(sheet, from: targets.target, route: "nutrition/mem-1") // a re-render: one flow
        // A refused close (Save failed, Cancel blocked while busy) never dismisses: nothing returns.
        turns(2)
        XCTAssertEqual(calls, [])
        host.dismissed(sheet)
        host.dismissed(sheet) // a duplicate onDismiss is ignored
        turns(3)
        XCTAssertEqual(calls, ["launcher"])
    }

    func testWorkoutChildDismissDoesNotFinishOuterFlow() {
        let host = makeHost()
        let route = "exercise/mem-1"
        host.routeChanged(route, arrival: false)
        host.registerHeading("exercise", route: route, target: target("heading"))
        let log = anchor("launcher")
        let cover = FocusPresentation()
        host.open(cover, from: log.target, route: route)
        cover.heading = target("editor-title")
        // Finish → summary, closed with Back: the summary's launcher, inside the editor.
        let finish = anchor("child-launcher")
        let summary = FocusPresentation()
        host.open(summary, from: finish.target, route: route, parent: cover)
        host.dismissed(summary)
        turns(2)
        XCTAssertEqual(calls, ["child-launcher"])
        // Custom exercise, whose launcher row has gone: the editor's own title, never the page.
        let custom = anchor("custom-launcher")
        let customSheet = FocusPresentation()
        host.open(customSheet, from: custom.target, route: route, parent: cover)
        custom.detach()
        custom.enabled = false
        host.dismissed(customSheet)
        turns(2)
        XCTAssertEqual(calls, ["child-launcher", "editor-title"])
        XCTAssertTrue(cover.mounted, "a child's close never retires the workout's own flow")
        host.dismissed(cover)
        turns(2)
        XCTAssertEqual(calls, ["child-launcher", "editor-title", "launcher"])
    }

    // MARK: - review cases

    /// A `.fullScreenCover` makes the shell disappear and reappear; MainShell no longer clears its
    /// host for that (only a login/family change does). The cover, a child inside it, and the
    /// cover's own final close all keep working, and the present deadline never releases them.
    func testACoverOverTheShellKeepsTheHostAndItsChildren() {
        let host = makeHost()
        let route = "exercise/mem-1"
        host.routeChanged(route, arrival: false)
        host.registerHeading("exercise", route: route, target: target("heading"))
        let log = anchor("launcher")
        let cover = FocusPresentation()
        host.open(cover, from: log.target, route: route)
        cover.markShown()
        log.detach() // the page under the cover is off screen
        cover.heading = target("editor-title")
        let readiness = anchor("child-launcher")
        let child = FocusPresentation()
        host.open(child, from: readiness.target, route: route, parent: cover)
        child.markShown()
        deadlinePasses()
        XCTAssertTrue(host.isAlive)
        XCTAssertTrue(cover.mounted && child.mounted, "shown presentations are never released")
        host.dismissed(child)
        turns(2)
        XCTAssertEqual(calls, ["child-launcher"])
        attach(log, "launcher") // the cover is gone: the page and its Log button are back
        host.dismissed(cover)
        turns(2)
        XCTAssertEqual(calls, ["child-launcher", "launcher"])
    }

    func testAPresentationThatNeverAppearsIsReleasedAndBlocksNothing() {
        let host = makeHost()
        host.routeChanged("track", arrival: false)
        let launcher = anchor("launcher")
        let refused = FocusPresentation()
        host.open(refused, from: launcher.target, route: "track") // SwiftUI never presents it
        host.registerHeading("journal", route: "journal", target: target("journal-heading"))
        host.routeChanged("journal")
        turns(2)
        XCTAssertEqual(calls, [], "an open presentation holds arrival focus")
        deadlinePasses()
        XCTAssertFalse(refused.mounted)
        XCTAssertEqual(calls, [], "focus never left the page: nothing is restored")
        host.routeChanged("track")
        host.registerHeading("track", route: "track", target: target("track-heading"))
        turns(2)
        XCTAssertEqual(calls, ["track-heading"], "arrivals resume once it is released")
        // A late onDismiss for it is a no-op.
        host.dismissed(refused)
        turns(2)
        XCTAssertEqual(calls, ["track-heading"])
    }

    func testAStaleDeadlineCannotReleaseALaterOpen() {
        let host = makeHost()
        host.routeChanged("track", arrival: false)
        let launcher = anchor("launcher")
        let dialog = FocusPresentation()
        host.open(dialog, from: launcher.target, route: "track")
        dialog.markShown()
        host.dismissed(dialog)
        turns(2)
        host.open(dialog, from: launcher.target, route: "track") // reopened; not shown yet
        let first = delayed.removeFirst()
        first() // the FIRST open's deadline
        XCTAssertTrue(dialog.mounted)
        deadlinePasses() // its own deadline
        XCTAssertFalse(dialog.mounted)
    }

    func testARoutedClaimThatNeverPresentsFocusesTheArrivalHeading() {
        let host = makeHost()
        _ = routedLaunch(host, to: "sleep/mem-1")
        let logger = FocusPresentation()
        host.open(logger, from: nil, route: "sleep/mem-1") // claims, but the sheet body was empty
        deadlinePasses()
        turns(2)
        XCTAssertEqual(calls, ["heading"])
    }

    func testAPresentationWhoseOwnerWentAwayBlocksNothing() {
        let host = makeHost()
        host.routeChanged("supplements/mem-1", arrival: false)
        do {
            let pageSheet = FocusPresentation() // the page's @StateObject
            host.open(pageSheet, from: anchor("launcher").target, route: "supplements/mem-1")
            pageSheet.markShown()
        } // the page was popped: SwiftUI dropped the sheet without onDismiss
        host.registerHeading("people", route: "people", target: target("people-heading"))
        host.routeChanged("people")
        turns(2)
        XCTAssertEqual(calls, ["people-heading"])
    }

    /// "Keep editing" on a dirty Settings draft: the picked page never opens. MainShell withdraws
    /// the routed handoff, so the sheet's dismissal returns to Add and later arrivals are unblocked.
    func testAWithdrawnHandoffIsAFinalCloseAndArrivalsResume() {
        let host = makeHost()
        host.routeChanged("settings", arrival: false)
        let add = anchor("launcher")
        let quickAdd = FocusPresentation()
        host.begin(add.target)
        host.open(quickAdd, from: nil, route: nil)
        quickAdd.markShown()
        host.handoff(from: quickAdd, path: "medications/mem-1")
        host.withdrawHandoff(from: quickAdd)
        host.dismissed(quickAdd)
        turns(2)
        XCTAssertEqual(calls, ["launcher"])
        host.registerHeading("journal", route: "journal", target: target("journal-heading"))
        host.routeChanged("journal")
        turns(2)
        XCTAssertEqual(calls, ["launcher", "journal-heading"], "no routed launch is left suppressing arrivals")
    }

    func testWithoutWithdrawalAnUnreachedRoutedLaunchStillWaits() {
        // Characterises what the withdrawal prevents: the routed launch holds arrivals.
        let host = makeHost()
        host.routeChanged("settings", arrival: false)
        let quickAdd = FocusPresentation()
        host.begin(anchor("launcher").target)
        host.open(quickAdd, from: nil, route: nil)
        host.handoff(from: quickAdd, path: "medications/mem-1")
        host.dismissed(quickAdd)
        host.registerHeading("journal", route: "journal", target: target("journal-heading"))
        host.routeChanged("journal")
        turns(3)
        XCTAssertEqual(calls, [])
    }

    func testANestedTitleNeverTakesOrClearsTheParentsFallback() {
        let parent = FocusPresentation()
        let parentTitle = target("parent-title")
        let childTitle = target("child-title")
        parent.claimHeading(parentTitle)
        parent.claimHeading(childTitle) // a nested sheet that inherited the parent's presentation
        XCTAssertTrue(parent.heading === parentTitle)
        parent.releaseHeading(childTitle)
        XCTAssertTrue(parent.heading === parentTitle)
        parent.releaseHeading(parentTitle)
        XCTAssertNil(parent.heading)
    }

    func testAHeadingReRegistersWhenTheHostChanges() {
        let first = makeHost()
        let second = makeHost()
        let onFirst = HeadingRegistration(host: ObjectIdentifier(first), route: "me")
        XCTAssertEqual(onFirst, HeadingRegistration(host: ObjectIdentifier(first), route: "me"))
        XCTAssertNotEqual(onFirst, HeadingRegistration(host: ObjectIdentifier(second), route: "me"),
                          "a family switch on the same route installs a new host")
        XCTAssertNotEqual(onFirst, HeadingRegistration(host: ObjectIdentifier(first), route: "people"))
        // The new host then serves the re-registered heading on the next arrival.
        second.routeChanged("journal", arrival: false)
        second.registerHeading("me", route: "me", target: target("me-heading"))
        second.routeChanged("me")
        turns(2)
        XCTAssertEqual(calls, ["me-heading"])
    }

    func testWorkoutRemovedRowUsesHeading() {
        let host = makeHost()
        let route = "exercise/mem-1"
        host.routeChanged(route, arrival: false)
        host.registerHeading("exercise", route: route, target: target("heading"))
        let row = anchor("row-launcher")
        let editor = FocusPresentation()
        host.open(editor, from: row.target, route: route)
        row.detach() // the session row is gone when the editor closes (deleted, or another day)
        host.dismissed(editor)
        turns(FOCUS_LAUNCHER_REATTACH_TURNS + 3)
        XCTAssertEqual(calls, ["heading"])
    }
}
