import XCTest

/// Actual-host focus, target and navigation checks over the NORMAL app.
///
/// Prerequisites (a local Mac run, never CI or production):
/// - a disposable FICTIONAL account on a non-production API, passed to the test runner as
///   `TEST_RUNNER_E2E_TEST_SERVER` / `TEST_RUNNER_E2E_TEST_EMAIL` / `TEST_RUNNER_E2E_TEST_PASSWORD`
///   (xcodebuild strips the prefix). Without all three every test SKIPS, so a plain
///   `xcodebuild test -scheme DossierMD` stays clean. The server is always set explicitly — the app
///   reads `api_env` / `api_custom_url` from UserDefaults, and launch arguments fill its volatile
///   argument domain without touching the stored setting — and a production host is refused, so
///   the suite can never reach production by accident. No authentication bypass;
/// - Nutrition, Exercise and Medications switched on for it; the nutrition and workout tests save
///   one fictional food and use the account's own Exercise page.
///
/// These assert what XCUITest can see: hittable launchers and headings, real frames, selected
/// traits, a host that disappears only after an accepted close and a child that leaves its parent
/// on screen. Whether VoiceOver or a hardware keyboard actually moved is the device pass.
///
/// The whole case is main-actor isolated (XCUIApplication is a UI-actor type), so each test signs in
/// through `launchSignedIn()` rather than a nonisolated `setUpWithError` override.
@MainActor
final class FocusNavigationAccessibilityTests: XCTestCase {
    private var app: XCUIApplication!

    /// Production API hosts (web `lib/regions.ts` ↔ Android `data/Environments.kt`, plus the bare
    /// region and apex names). The suite refuses them outright.
    static let productionHosts: Set<String> = [
        "app.eu.dossiermd.com", "app.us.dossiermd.com", "eu.dossiermd.com", "us.dossiermd.com",
        "app.dossiermd.com", "dossiermd.com", "www.dossiermd.com",
    ]

    /// The configured test server, or nil when it is absent, unparseable or a production host.
    static func testServer(_ raw: String?) -> String? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty,
              let url = URL(string: raw), let scheme = url.scheme, ["http", "https"].contains(scheme),
              let host = url.host?.lowercased(), !productionHosts.contains(host)
        else { return nil }
        // The app takes http only for the local dev stack; any other server must be https.
        if scheme == "http" && raw != localDevServer { return nil }
        return raw
    }

    static let localDevServer = "http://localhost:7400/"

    /// The launch arguments that select [server] through the settings the app actually reads
    /// (`api_env`, `api_custom_url` in Data/Environments.swift): the local dev stack, which
    /// exists only in the Debug build the scheme tests, or the server as "Your own server".
    static func serverArguments(_ server: String) -> [String] {
        server == localDevServer ? ["-api_env", "dev"] : ["-api_env", "custom", "-api_custom_url", server]
    }

    /// Launch the normal app against the configured server and sign in with the owner's disposable
    /// fictional account. Skips (never fails) when the run is not configured for it.
    private func launchSignedIn() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let email = env["E2E_TEST_EMAIL"], !email.isEmpty,
              let password = env["E2E_TEST_PASSWORD"], !password.isEmpty
        else {
            throw XCTSkip("Set TEST_RUNNER_E2E_TEST_SERVER/_EMAIL/_PASSWORD for a disposable fictional account")
        }
        guard let server = Self.testServer(env["E2E_TEST_SERVER"]) else {
            throw XCTSkip("TEST_RUNNER_E2E_TEST_SERVER must be a non-production https API URL, or http://localhost:7400/")
        }
        app = XCUIApplication()
        app.launchArguments += Self.serverArguments(server)
        app.launch()
        let emailField = app.textFields["Email"]
        if emailField.waitForExistence(timeout: 10) {
            emailField.tap()
            emailField.typeText(email)
            let passwordField = app.secureTextFields["Password"]
            passwordField.tap()
            passwordField.typeText(password)
            app.buttons["Sign in"].tap()
        }
        // First sign-in: the mandatory disclaimer, then the optional Face ID offer.
        let agree = element(labelStartingWith: "I understand DossierMD does not provide medical advice")
        if agree.waitForExistence(timeout: 10) {
            agree.tap()
            app.buttons["I understand — continue"].tap()
        }
        let notNow = app.buttons["Not now"]
        if notNow.waitForExistence(timeout: 3) { notNow.tap() }
        XCTAssertTrue(routeHeading.waitForExistence(timeout: 30), "the authenticated route heading")
    }

    // MARK: helpers

    private var routeHeading: XCUIElement { app.staticTexts["route-heading"].firstMatch }
    private var isCompact: Bool { app.buttons["shell-add"].waitForExistence(timeout: 5) }

    private func element(labelStartingWith prefix: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@", prefix)).firstMatch
    }

    private func button(labelStartingWith prefix: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", prefix)).firstMatch
    }

    private func assertTarget(_ element: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(element.waitForExistence(timeout: 5), "exists", file: file, line: line)
        XCTAssertTrue(element.isHittable, "hittable", file: file, line: line)
        XCTAssertGreaterThanOrEqual(element.frame.width, 44, "width", file: file, line: line)
        XCTAssertGreaterThanOrEqual(element.frame.height, 44, "height", file: file, line: line)
    }

    /// The final close left a usable return: the launcher if it is still here, else the heading.
    private func assertLauncherOrHeadingReachable(_ launcher: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(launcher.isHittable || routeHeading.isHittable, file: file, line: line)
    }

    private func quickAdd(_ card: String) {
        app.buttons["shell-add"].tap()
        let pick = button(labelStartingWith: card)
        XCTAssertTrue(pick.waitForExistence(timeout: 5), card)
        pick.tap()
    }

    /// The shared sheet chrome's heading; it is gone once the host has actually dismissed.
    private var presentationHeading: XCUIElement { app.staticTexts["presentation-heading"].firstMatch }

    private func cancelPresentation() {
        app.buttons["Cancel"].firstMatch.tap()
    }

    private func waitGone(_ element: XCUIElement, timeout: TimeInterval = 5) -> Bool {
        let gone = NSPredicate(format: "exists == false")
        return XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: gone, object: element)], timeout: timeout) == .completed
    }

    // MARK: configuration (no app launch, no account)

    func testTheSuiteNeverTargetsAProductionServer() {
        for prod in ["https://app.eu.dossiermd.com/api/", "https://APP.US.dossiermd.com/api/",
                     "https://dossiermd.com/", "https://eu.dossiermd.com"] {
            XCTAssertNil(Self.testServer(prod), prod)
        }
        for missing in [nil, "", "  ", "not a url", "ftp://localhost:7400/"] {
            XCTAssertNil(Self.testServer(missing), String(describing: missing))
        }
        XCTAssertEqual(Self.testServer("http://localhost:7400/"), "http://localhost:7400/")
        XCTAssertNil(Self.testServer("http://staging.example.test/api/"))
        XCTAssertEqual(Self.serverArguments("http://localhost:7400/"), ["-api_env", "dev"])
        XCTAssertEqual(Self.serverArguments("https://staging.example.test/api/"),
                       ["-api_env", "custom", "-api_custom_url", "https://staging.example.test/api/"])
        XCTAssertEqual(Self.testServer("https://staging.example.test/api/"),
                       "https://staging.example.test/api/")
    }

    // MARK: shell

    func testCompactAddTarget() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "compact width only: the iPad sidebar has no Add")
        let add = app.buttons["shell-add"]
        XCTAssertTrue(add.waitForExistence(timeout: 10))
        XCTAssertEqual(add.label, "Add")
        XCTAssertTrue(add.isHittable)
        XCTAssertFalse(add.isSelected)
        XCTAssertGreaterThanOrEqual(add.frame.width, 44)
        XCTAssertGreaterThanOrEqual(add.frame.height, 44)
        add.tap()
        XCTAssertTrue(button(labelStartingWith: "Measurement").waitForExistence(timeout: 5))
    }

    func testSheetCancelAndSaveKeepTheLauncherReachable() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "the quick-add chain is compact chrome")
        // Add → Measurement → the reading form (routed): Cancel returns to Add, never the page body.
        quickAdd("Measurement")
        let date = app.buttons["measurement-date"]
        assertTarget(date) // the native date control stands in for web's "Now"
        cancelPresentation()
        XCTAssertTrue(waitGone(date))
        XCTAssertTrue(app.buttons["shell-add"].isHittable)
        // The page's own "Log a reading": a confirmed save returns to it.
        let log = app.buttons["Log a reading"]
        XCTAssertTrue(log.waitForExistence(timeout: 10))
        log.tap()
        XCTAssertTrue(date.waitForExistence(timeout: 5))
        let value = app.textFields["Value"].firstMatch
        XCTAssertTrue(value.waitForExistence(timeout: 5))
        value.tap()
        value.typeText("72")
        // A Save that is refused (disabled while invalid, or the first tap acknowledging a soft
        // prompt) keeps the sheet and the typed value.
        let save = button(labelStartingWith: "Save")
        save.tap()
        if date.exists {
            XCTAssertEqual(value.value as? String, "72")
            let anyway = app.buttons["Save anyway"]
            if anyway.exists { anyway.tap() }
        }
        XCTAssertTrue(waitGone(date, timeout: 15))
        assertLauncherOrHeadingReachable(log)
    }

    func testCompactAndRegularSelectionAndTargets() throws {
        try launchSignedIn()
        if isCompact {
            // A solo account's people item reads "My profile" (AppBottomBar `familyLabel`).
            let family = app.buttons["Family"].exists ? "Family" : "My profile"
            let items = ["Home", family, "Schedule", "Me"]
            for name in items {
                let item = app.buttons[name].firstMatch
                assertTarget(item)
                item.tap()
                XCTAssertTrue(routeHeading.waitForExistence(timeout: 15))
                for other in items {
                    XCTAssertEqual(app.buttons[other].firstMatch.isSelected, other == name, "\(other) on \(name)")
                }
                XCTAssertFalse(app.buttons["shell-add"].isSelected, "Add is an action, never a destination")
            }
            assertTarget(app.buttons["shell-menu"])
        } else {
            // Regular width: the sidebar list is the ONE navigation structure; its selection follows.
            let calendar = app.cells.containing(.staticText, identifier: "Calendar").firstMatch
            XCTAssertTrue(calendar.waitForExistence(timeout: 10))
            calendar.tap()
            XCTAssertTrue(routeHeading.waitForExistence(timeout: 15))
            XCTAssertTrue(calendar.isSelected)
            XCTAssertGreaterThanOrEqual(calendar.frame.height, 44)
            XCTAssertFalse(app.buttons["shell-add"].exists, "no compact Add beside the sidebar")
        }
    }

    func testRemovedLauncherUsesTheCurrentHeading() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "reaches Exercise through quick add")
        // Start a live workout and park it: the page then offers "Resume".
        quickAdd("Workout")
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10))
        cancelPresentation()
        let later = app.buttons["Resume later"]
        if later.waitForExistence(timeout: 3) { later.tap() }
        let start = button(labelStartingWith: "Start")
        XCTAssertTrue(start.waitForExistence(timeout: 10))
        start.tap()
        cancelPresentation()
        if later.waitForExistence(timeout: 3) { later.tap() }
        let resume = app.buttons["Resume"]
        XCTAssertTrue(resume.waitForExistence(timeout: 10))
        resume.tap()
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10))
        // Discarding removes the banner, so the launcher is gone when the cover closes.
        cancelPresentation()
        let discard = button(labelStartingWith: "Discard")
        XCTAssertTrue(discard.waitForExistence(timeout: 5))
        discard.tap()
        XCTAssertTrue(waitGone(presentationHeading, timeout: 10))
        XCTAssertFalse(resume.exists)
        XCTAssertTrue(routeHeading.isHittable, "the Exercise heading takes the return")
    }

    // MARK: actual hosts

    func testNutritionSheetDismissal() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "reaches Nutrition through quick add")
        quickAdd("Food")
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10))
        cancelPresentation()
        XCTAssertTrue(waitGone(presentationHeading))
        XCTAssertTrue(app.buttons["shell-add"].isHittable)
        for id in ["nutrition-targets", "nutrition-meals", "nutrition-add-food", "nutrition-saved-meal"] {
            let launcher = app.buttons[id].firstMatch
            XCTAssertTrue(launcher.waitForExistence(timeout: 10), id)
            if !launcher.isHittable { app.swipeUp() }
            launcher.tap()
            XCTAssertTrue(presentationHeading.waitForExistence(timeout: 5), id)
            cancelPresentation()
            XCTAssertTrue(waitGone(presentationHeading), "\(id) closes only on its accepted Cancel")
            assertLauncherOrHeadingReachable(launcher)
        }
        // One valid fictional food, saved: the host closes and its launcher stays reachable.
        let addFood = app.buttons["nutrition-add-food"].firstMatch
        addFood.tap()
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 5))
        app.buttons["Custom"].firstMatch.tap()
        let name = app.textFields["Food name"].firstMatch
        XCTAssertTrue(name.waitForExistence(timeout: 5))
        name.tap()
        name.typeText("Fictional oat bar")
        app.buttons["Add to diary"].tap()
        XCTAssertTrue(waitGone(presentationHeading, timeout: 15))
        assertLauncherOrHeadingReachable(addFood)
    }

    func testWorkoutFullScreenDismissal() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "reaches Exercise through quick add")
        quickAdd("Workout")
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10))
        let title = app.textFields["Workout name"].firstMatch
        XCTAssertTrue(title.waitForExistence(timeout: 5))
        title.tap()
        title.typeText("Fictional session")
        // A dirty close is refused with Keep training: the cover and the typed title stay.
        cancelPresentation()
        let keep = app.buttons["Keep training"]
        XCTAssertTrue(keep.waitForExistence(timeout: 5))
        keep.tap()
        XCTAssertTrue(presentationHeading.exists)
        XCTAssertEqual(title.value as? String, "Fictional session")
        // Accepting the discard closes it; the final close returns to Add.
        cancelPresentation()
        button(labelStartingWith: "Discard").tap()
        XCTAssertTrue(waitGone(presentationHeading, timeout: 10))
        XCTAssertTrue(app.buttons["shell-add"].isHittable)
        // The page's own Log, then (when this day has one) a session's Edit and a routine's Edit.
        for id in ["workout-log", "workout-edit", "workout-routine-edit"] {
            let launcher = app.buttons[id].firstMatch
            guard launcher.waitForExistence(timeout: 5) else { continue }
            if !launcher.isHittable { app.swipeUp() }
            launcher.tap()
            XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10), id)
            cancelPresentation()
            let discard = button(labelStartingWith: "Discard")
            if discard.waitForExistence(timeout: 2) { discard.tap() }
            XCTAssertTrue(waitGone(presentationHeading, timeout: 10), id)
            assertLauncherOrHeadingReachable(launcher)
        }
    }

    func testWorkoutChildSheetDismissal() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "reaches the workout editor through quick add")
        quickAdd("Workout")
        XCTAssertTrue(presentationHeading.waitForExistence(timeout: 10))
        let editorTitle = presentationHeading.label
        // Readiness, when this account offers it: a child sheet; the editor stays underneath.
        let readiness = button(labelStartingWith: "How ready are you today?")
        if readiness.waitForExistence(timeout: 3) {
            readiness.tap()
            let close = app.buttons["Cancel"].firstMatch
            XCTAssertTrue(close.waitForExistence(timeout: 5))
            close.tap()
            XCTAssertTrue(readiness.waitForExistence(timeout: 5), "the child returns inside the editor")
        }
        // A custom exercise: type a name the catalogue answers without, then dismiss the child.
        let search = app.textFields.matching(NSPredicate(format: "placeholderValue CONTAINS[c] 'exercise' OR label CONTAINS[c] 'exercise'")).firstMatch
        if search.waitForExistence(timeout: 3) {
            search.tap()
            search.typeText("Fictional drill")
            let custom = button(labelStartingWith: "Add “Fictional drill”")
            if custom.waitForExistence(timeout: 10) {
                custom.tap()
                let cancel = app.buttons["Cancel"].firstMatch
                XCTAssertTrue(cancel.waitForExistence(timeout: 5))
                cancel.tap()
                XCTAssertTrue(app.staticTexts[editorTitle].firstMatch.waitForExistence(timeout: 5), "the editor stays")
            }
        }
        XCTAssertTrue(presentationHeading.exists, "no child dismissal finishes the workout's own cover")
        cancelPresentation()
        let discard = button(labelStartingWith: "Discard")
        if discard.waitForExistence(timeout: 3) { discard.tap() }
        XCTAssertTrue(waitGone(presentationHeading, timeout: 10))
        XCTAssertTrue(app.buttons["shell-add"].isHittable)
    }

    func testQuickDoseAddNewHandoff() throws {
        try launchSignedIn()
        try XCTSkipUnless(isCompact, "the dose chain is compact chrome")
        for (link, title) in [("Add a new medication", "Add medication"), ("Add a new supplement", "Add supplement")] {
            quickAdd("Dose")
            let add = app.buttons[link]
            guard add.waitForExistence(timeout: 10) else { continue } // that page is switched off
            assertTarget(add)
            add.tap()
            // The page's add form opens with no Add activation in between, and closes on Cancel.
            let form = element(labelStartingWith: title)
            XCTAssertTrue(form.waitForExistence(timeout: 15), title)
            XCTAssertFalse(button(labelStartingWith: "Measurement").exists, "the quick-add sheet did not reopen")
            app.buttons["Cancel"].firstMatch.tap()
            XCTAssertTrue(waitGone(form, timeout: 10))
            XCTAssertTrue(app.buttons["shell-add"].isHittable, "the chain's final close returns to Add")
        }
    }
}
