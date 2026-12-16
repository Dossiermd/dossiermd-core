import XCTest

/// The ONE "Share with a doctor" journey through the ACTUAL app shell: Reports,
/// Sharing & access, a person's page, that person's Documents "Share these with a physician", and a
/// hub's Share all reach the same `doctor.flow` root, review exactly their scope and stay held
/// (NATIVE_RENDERER_COMPLETE = false): nothing is minted, saved or scheduled.
/// TWIN: Android ui/DoctorSharingShellTest.kt.
///
/// Prerequisites (the owner's Apple run against a DISPOSABLE, non-production API; never CI or
/// production): pass to the test runner, with the `TEST_RUNNER_` prefix xcodebuild strips,
/// `DOCTOR_SHARING_TEST_API_URL`, `DOCTOR_SHARING_TEST_EMAIL`, `DOCTOR_SHARING_TEST_PASSWORD` (a fictional account),
/// `DOCTOR_SHARING_TEST_PERSON_NAME`, `DOCTOR_SHARING_TEST_CONDITION_TITLE` (Condition A — the fixture also holds an
/// unrelated condition and one document linked to each) and `DOCTOR_SHARING_TEST_HUB_TITLE` (a hub holding the
/// note HUB_ONLY_INCLUDED, saved default window 90D). Setup FAILS when any is absent — this suite is
/// never a passing skip. No authentication or renderer bypass exists in the app.
@MainActor
final class DoctorSharingTests: XCTestCase {
    private var app: XCUIApplication!
    private var api: URL!
    private var email = ""
    private var password = ""
    private var personName = ""
    private var conditionTitle = ""
    private var hubTitle = ""
    private var accessToken = ""

    private func configure() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        let raw = try XCTUnwrap(env["DOCTOR_SHARING_TEST_API_URL"], "DOCTOR_SHARING_TEST_API_URL")
        email = try XCTUnwrap(env["DOCTOR_SHARING_TEST_EMAIL"], "DOCTOR_SHARING_TEST_EMAIL")
        password = try XCTUnwrap(env["DOCTOR_SHARING_TEST_PASSWORD"], "DOCTOR_SHARING_TEST_PASSWORD")
        personName = try XCTUnwrap(env["DOCTOR_SHARING_TEST_PERSON_NAME"], "DOCTOR_SHARING_TEST_PERSON_NAME")
        conditionTitle = try XCTUnwrap(env["DOCTOR_SHARING_TEST_CONDITION_TITLE"], "DOCTOR_SHARING_TEST_CONDITION_TITLE")
        hubTitle = try XCTUnwrap(env["DOCTOR_SHARING_TEST_HUB_TITLE"], "DOCTOR_SHARING_TEST_HUB_TITLE")
        let server = try XCTUnwrap(FocusNavigationAccessibilityTests.testServer(raw),
                                   "DOCTOR_SHARING_TEST_API_URL must be a non-production https API URL, or http://localhost:7400/")
        api = try XCTUnwrap(URL(string: server))
        accessToken = try signInToApi()
        app = XCUIApplication()
        app.launchArguments += FocusNavigationAccessibilityTests.serverArguments(server)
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
        let agree = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label BEGINSWITH %@", "I understand DossierMD does not provide medical advice")).firstMatch
        if agree.waitForExistence(timeout: 10) {
            agree.tap()
            app.buttons["I understand — continue"].tap()
        }
        let notNow = app.buttons["Not now"]
        if notNow.waitForExistence(timeout: 3) { notNow.tap() }
        XCTAssertTrue(app.staticTexts["route-heading"].firstMatch.waitForExistence(timeout: 30))
    }

    // MARK: the account's own authorized inventory (before/after every journey)

    private func signInToApi() throws -> String {
        var request = URLRequest(url: api.appendingPathComponent("auth/login"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["email": email, "password": password, "transport": "native"])
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: try fetch(request)) as? [String: Any])
        return try XCTUnwrap(object["access_token"] as? String)
    }

    private func fetch(_ request: URLRequest) throws -> Data {
        var result: Result<Data, Error>?
        let done = expectation(description: request.url?.path ?? "request")
        URLSession.shared.dataTask(with: request) { data, response, error in
            if let error { result = .failure(error) }
            else if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
                result = .failure(NSError(domain: "DoctorSharingTests", code: http.statusCode))
            } else { result = .success(data ?? Data()) }
            done.fulfill()
        }.resume()
        wait(for: [done], timeout: 30)
        return try XCTUnwrap(result).get()
    }

    private func get(_ path: String) throws -> Any {
        var request = URLRequest(url: api.appendingPathComponent(path))
        request.setValue("Bearer \(accessToken)", forHTTPHeaderField: "Authorization")
        return try JSONSerialization.jsonObject(with: fetch(request))
    }

    /// Counts of this account's report links (all of its people), templates and schedules.
    private func inventory() throws -> [Int] {
        let me = try XCTUnwrap(try get("me") as? [String: Any])
        let units = try XCTUnwrap(me["units"] as? [[String: Any]])
        var counts = [0, 0, 0]
        for unit in units {
            let family = try XCTUnwrap(unit["id"] as? String)
            for member in (try get("families/\(family)/members") as? [[String: Any]]) ?? [] {
                guard let id = member["id"] as? String else { continue }
                counts[0] += ((try? get("families/\(family)/members/\(id)/report-links")) as? [Any])?.count ?? 0
            }
            counts[1] += ((try? get("families/\(family)/report-templates")) as? [Any])?.count ?? 0
            counts[2] += ((try? get("families/\(family)/report-schedules")) as? [Any])?.count ?? 0
        }
        return counts
    }

    // MARK: shell helpers

    private func openFromMenu(_ label: String) {
        app.buttons["shell-menu"].firstMatch.tap()
        let row = app.buttons[label].firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10), label)
        row.tap()
    }

    private func openPerson() {
        openFromMenu("People")
        let person = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", personName)).firstMatch
        XCTAssertTrue(person.waitForExistence(timeout: 15), personName)
        person.tap()
    }

    private func flowRoot() -> XCUIElementQuery {
        app.descendants(matching: .any).matching(identifier: "doctor.flow")
    }

    /// Person (preset or chosen) → Continue → Review what your doctor will see.
    private func reachReview(choosePerson: Bool) {
        if choosePerson {
            let picker = app.descendants(matching: .any)["doctor.person"].firstMatch
            XCTAssertTrue(picker.waitForExistence(timeout: 15))
            picker.tap()
            let option = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", personName)).firstMatch
            XCTAssertTrue(option.waitForExistence(timeout: 10))
            option.tap()
        }
        let next = app.buttons["Continue"].firstMatch
        XCTAssertTrue(next.waitForExistence(timeout: 15))
        next.tap()
        let review = app.buttons["Review what your doctor will see"].firstMatch
        XCTAssertTrue(review.waitForExistence(timeout: 15))
        review.tap()
    }

    func assertReviewHeld(_ app: XCUIApplication) {
        XCTAssertTrue(app.staticTexts["Review what your doctor will see"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.otherElements["doctor.renderer-hold"].exists)
        for title in ["Create protected link", "Send protected link", "Print / Save PDF"] {
            let button = app.buttons[title]
            if button.exists { XCTAssertFalse(button.isEnabled) }
        }
        let delivery = app.buttons["Continue to delivery"]
        if delivery.exists { XCTAssertFalse(delivery.isEnabled) }
    }

    private func assertCommon() {
        XCTAssertEqual(flowRoot().count, 1)
        XCTAssertTrue(app.staticTexts[personName].exists)
        assertReviewHeld(app)
    }

    private func close() {
        app.buttons["Close"].firstMatch.tap()
        XCTAssertTrue(XCTWaiter().wait(for: [XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "count == 0"), object: flowRoot())], timeout: 10) == .completed)
    }

    // MARK: the three entries

    func testReportsSharingAndPersonEntriesReachTheSameHeldReview() throws {
        try configure()
        let before = try inventory()

        openFromMenu("Reports")
        app.buttons["doctor.entry"].firstMatch.tap()
        reachReview(choosePerson: false)
        assertCommon()
        close()

        openFromMenu("Sharing & access")
        app.buttons["doctor.entry"].firstMatch.tap()
        // Sharing names no person: nothing is preselected.
        reachReview(choosePerson: true)
        assertCommon()
        close()

        openPerson()
        app.buttons["More"].firstMatch.tap()
        app.buttons["doctor.entry"].firstMatch.tap()
        reachReview(choosePerson: false)
        assertCommon()
        close()

        XCTAssertEqual(try inventory(), before, "viewing, reviewing and navigating create nothing")
    }

    // MARK: the document and hub callers

    func testDocumentCallerPreservesConditionsAndCanonicalHold() throws {
        try configure()
        let before = try inventory()
        openPerson()
        // iOS shows Documents as a card on the person page (Android: a Docs tab).
        let documents = app.staticTexts["Documents"].firstMatch
        for _ in 0..<12 where !documents.isHittable { app.swipeUp() }
        let chip = app.buttons[conditionTitle].firstMatch
        for _ in 0..<6 where !chip.isHittable { app.swipeUp() }
        chip.tap()
        let share = app.buttons["Share these with a physician"].firstMatch
        XCTAssertTrue(share.waitForExistence(timeout: 10))
        share.tap()
        XCTAssertEqual(flowRoot().count, 1)
        app.buttons["Continue"].firstMatch.tap()
        // Documents alone is selected, and the chosen condition stays selected.
        XCTAssertTrue(app.switches["Documents"].waitForExistence(timeout: 10))
        XCTAssertEqual(app.switches["Documents"].value as? String, "1")
        for other in ["Conditions & records", "Measurements", "Lab / test results", "Profile & demographics"] {
            let toggle = app.switches[other]
            if toggle.exists { XCTAssertEqual(toggle.value as? String, "0", other) }
        }
        XCTAssertTrue(app.buttons[conditionTitle].firstMatch.isSelected)
        let review = app.buttons["Review what your doctor will see"].firstMatch
        for _ in 0..<6 where !review.isHittable { app.swipeUp() }
        review.tap()
        assertCommon()
        close()
        XCTAssertEqual(try inventory(), before)
    }

    func testHubCallerPreservesHubOnlyScopeAndCanonicalHold() throws {
        try configure()
        let before = try inventory()
        for window in [nil, "30D"] as [String?] {
            openPerson()
            let hub = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", hubTitle)).firstMatch
            for _ in 0..<12 where !hub.isHittable { app.swipeUp() }
            hub.tap()
            XCTAssertTrue(app.staticTexts["HUB_ONLY_INCLUDED"].waitForExistence(timeout: 20))
            if let window { app.buttons[window].firstMatch.tap() }
            app.buttons["Share"].firstMatch.tap()
            XCTAssertEqual(flowRoot().count, 1)
            app.buttons["Continue"].firstMatch.tap()
            // Hub-only: no ordinary section toggles; the hub's title stands in for them.
            XCTAssertTrue(app.staticTexts[hubTitle].waitForExistence(timeout: 10))
            XCTAssertFalse(app.switches["Conditions & records"].exists)
            let review = app.buttons["Review what your doctor will see"].firstMatch
            XCTAssertTrue(review.waitForExistence(timeout: 15))
            review.tap()
            assertCommon()
            // The reviewed window: the hub's saved default, or the selected 30 days.
            XCTAssertTrue(app.staticTexts[window == nil ? "Default windows" : "Last 30 days"].waitForExistence(timeout: 10))
            close()
            app.navigationBars.buttons.firstMatch.tap()
        }
        XCTAssertEqual(try inventory(), before)
    }
}
