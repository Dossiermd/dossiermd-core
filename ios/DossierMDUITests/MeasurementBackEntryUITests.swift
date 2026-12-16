import XCTest

/// Actual-app workflow over a disposable FICTIONAL account (same prerequisites and
/// production refusal as `FocusNavigationAccessibilityTests`; without them every test SKIPS).
@MainActor
final class MeasurementBackEntryUITests: XCTestCase {
    private var app: XCUIApplication!

    private func launchSignedIn() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let email = env["E2E_TEST_EMAIL"], !email.isEmpty, let password = env["E2E_TEST_PASSWORD"], !password.isEmpty,
              let server = FocusNavigationAccessibilityTests.testServer(env["E2E_TEST_SERVER"]) else {
            throw XCTSkip("Set TEST_RUNNER_E2E_TEST_SERVER/_EMAIL/_PASSWORD for a disposable fictional account")
        }
        app = XCUIApplication()
        app.launchArguments += FocusNavigationAccessibilityTests.serverArguments(server)
        app.launch()
        let emailField = app.textFields["Email"]
        if emailField.waitForExistence(timeout: 10) {
            emailField.tap(); emailField.typeText(email)
            let passwordField = app.secureTextFields["Password"]
            passwordField.tap(); passwordField.typeText(password)
            app.buttons["Sign in"].tap()
        }
        let notNow = app.buttons["Not now"]
        if notNow.waitForExistence(timeout: 5) { notNow.tap() }
    }

    private func openMeasurements() {
        let tab = app.buttons["Track"].firstMatch
        if tab.waitForExistence(timeout: 10) { tab.tap() }
        let row = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Measurements")).firstMatch
        if row.waitForExistence(timeout: 10) { row.tap() }
    }

    func testKeepOpenRetainsUnitAndFocusesTheNextValue() throws {
        try launchSignedIn()
        openMeasurements()
        app.buttons["Log a reading"].firstMatch.tap()
        let value = app.textFields["measurement-entry-value"]
        XCTAssertTrue(value.waitForExistence(timeout: 10))
        let unitBefore = app.otherElements["measurement-entry-unit"].firstMatch.label
        value.tap(); value.typeText("72.5")
        app.buttons["measurement-entry-save-another"].tap()
        XCTAssertTrue(app.staticTexts["Reading saved. Add the next reading."].waitForExistence(timeout: 15))
        XCTAssertEqual(value.value as? String ?? "", "")
        XCTAssertEqual(app.otherElements["measurement-entry-unit"].firstMatch.label, unitBefore)
        XCTAssertTrue(value.hasFocus)
    }

    func testDaySheetValidatesBeforeSendingAndShowsTheImportNote() throws {
        try launchSignedIn()
        openMeasurements()
        app.buttons["Enter several readings"].firstMatch.tap()
        XCTAssertTrue(app.otherElements["measurement-day-row-1"].waitForExistence(timeout: 10))
        let save = app.buttons["measurement-day-save"]
        XCTAssertGreaterThanOrEqual(save.frame.height, 44)
        save.tap()
        XCTAssertTrue(app.staticTexts["Enter a time for this reading."].waitForExistence(timeout: 5))
        // The fictional account has no file-import flag unless the owner enabled it.
        let note = app.staticTexts["File import isn't available here. You can still enter readings above."]
        let link = app.buttons["Import readings from a file"]
        XCTAssertTrue(note.exists || link.exists)
    }
}
