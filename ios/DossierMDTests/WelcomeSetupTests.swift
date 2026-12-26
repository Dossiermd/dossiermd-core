import SwiftUI
import XCTest
@testable import DossierMD

/// First-run setup over a server that remembers what it saved, and the first steps it leaves on Me.
/// TWIN: Android OnboardingActualShellTest ↔ web WelcomeSetup.test.tsx + FirstStepsCard.test.tsx.
@MainActor final class WelcomeSetupTests: XCTestCase {
    private var fixture: VMFixture!
    private let unitsQuestion = "Which units do you use? You can change this later."

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        WelcomeWizard.shared.close()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"user_id":"user-1","journal_visibility":"private"}]"#))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"medications":true,"labs":true,"documents":true}"#))
        for path in ["/records", "/documents", "/supplements", "/measurements", "/lab-panels"] {
            RecoveryURLProtocol.route(path, .init(body: "[]"))
        }
    }

    override func tearDown() async throws {
        WelcomeWizard.shared.close()
        await RecoveryURLProtocol.cancelAll()
        fixture.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func profile(_ fields: [String: Any]) throws -> String {
        var me = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(RecoveryURLProtocol.me("Sam Rivera").utf8)) as? [String: Any])
        me["disclaimer_acknowledged_at"] = "2026-10-19T12:00:00Z"
        me.merge(fields) { _, new in new }
        return String(decoding: try JSONSerialization.data(withJSONObject: me), as: UTF8.self)
    }

    private func signIn(_ fields: [String: Any] = [:]) async throws -> (MainViewModel, Session) {
        RecoveryURLProtocol.route("/me", .init(body: try profile(fields)))
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        for _ in 0..<1500 {
            if case .LoggedIn(let session) = vm.auth { return (vm, session) }
            if vm.restoreError != nil { vm.retryRestore() }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        throw NSError(domain: "WelcomeSetupTests.signIn", code: 1)
    }

    /// What the app's root does: setup while it is open, the app once it closes.
    private struct Host: View {
        @ObservedObject var vm: MainViewModel
        @ObservedObject private var welcome = WelcomeWizard.shared
        var body: some View {
            if case .LoggedIn(let session) = vm.auth, welcome.isOpen(session.me) {
                WelcomeSetup(vm: vm, session: session).environmentObject(vm)
            } else {
                Text("The app")
            }
        }
    }

    private func patches(_ suffix: String) throws -> [[String: Any]] {
        try RecoveryURLProtocol.requests().filter { $0.httpMethod == "PATCH" && $0.url?.path.hasSuffix(suffix) == true }.map { request in
            var data = request.httpBody ?? Data()
            if data.isEmpty, let stream = request.httpBodyStream {
                stream.open(); defer { stream.close() }
                var buffer = [UInt8](repeating: 0, count: 4096)
                while case let count = stream.read(&buffer, maxLength: buffer.count), count > 0 { data.append(contentsOf: buffer[0..<count]) }
            }
            return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        }
    }

    func testThreeQuestionsThenTheApp() async throws {
        let (vm, session) = try await signIn()
        WelcomeWizard.shared.open(session.me)
        let host = DecimalFormHost(Host(vm: vm))
        defer { host.close() }
        try await host.reveal("Welcome, Sam")
        try await host.reveal(unitsQuestion)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Back" }, "the units are required")
        try await host.reveal("Sign out")
        add(host.picture("setup-1-units"))

        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile(["unit_system": "metric", "onboarding": [FIRST_STEPS_KEY: "done"]])))
        try await host.activate("Metric, kg, cm, °C")
        try await host.activate("Continue")
        try await host.reveal("About you")
        RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"birth_year":1990,"sex":"male","journal_visibility":"private"}"#))
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Birth year" } }
        try await host.paste("1990", into: host.field("Birth year"))
        try await host.activate("Male")
        add(host.picture("setup-2-about-you"))
        try await host.activate("Continue")

        try await host.reveal("What brings you here?")
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile([
            "unit_system": "metric", "goals": ["condition"], "onboarding": [FIRST_STEPS_KEY: "done", "welcome": "done"]])))
        try await host.activate("Manage a condition, Medicines, results, appointments")
        add(host.picture("setup-3-goals"))
        try await host.activate("Open DossierMD")
        try await host.reveal("The app")

        let saved = try patches("/me")
        XCTAssertEqual(saved.count, 2)
        XCTAssertEqual(saved.first?["unit_system"] as? String, "metric")
        XCTAssertEqual(saved.first?["temperature_unit"] as? String, "c")
        XCTAssertEqual(saved.first?["onboarding"] as? [String: String], [FIRST_STEPS_KEY: "done"])
        XCTAssertEqual(saved.last?["goals"] as? [String], ["condition"])
        XCTAssertEqual(saved.last?["onboarding"] as? [String: String], ["welcome": "done"])
        let person = try XCTUnwrap(patches("/members/member-1").first)
        XCTAssertEqual(person["birth_year"] as? Int, 1990)
        XCTAssertEqual(person["sex"] as? String, "male")
    }

    func testAFailedSaveStaysOnItsPageAndBackLeavesASetupOpenedAgain() async throws {
        let (vm, session) = try await signIn(["unit_system": "imperial", "onboarding": ["welcome": "done"]])
        WelcomeWizard.shared.open(session.me)
        let host = DecimalFormHost(Host(vm: vm))
        defer { host.close() }
        try await host.reveal(unitsQuestion)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Sign out" })
        RecoveryURLProtocol.routeOncePatched("/me", .init(status: 503, body: "{}"))
        try await host.activate("Continue")
        try await host.reveal("Couldn't save your units. Try again.")
        try await host.reveal(unitsQuestion)
        let sent = try XCTUnwrap(patches("/me").first)
        XCTAssertNil(sent["temperature_unit"], "the same units again leave the chosen temperature unit alone")
        try await host.activate("Back")
        try await host.reveal("The app")
    }

    func testAClearedAnswerIsSentAsNull() throws {
        let body = String(decoding: try JSONEncoder().encode(MemberAboutUpdate(birth_year: nil, sex: nil)), as: UTF8.self)
        XCTAssertTrue(body.contains(#""birth_year":null"#) && body.contains(#""sex":null"#), body)
    }

    func testOnlyAnAccountWithoutUnitsIsAsked() async throws {
        let (_, new) = try await signIn()
        XCTAssertTrue(welcomeSetupMayBeDue(new))
        for fields: [String: Any] in [["unit_system": "metric"], ["onboarding": ["welcome": "skipped"]], ["disclaimer_acknowledged_at": NSNull()]] {
            let (_, session) = try await signIn(fields)
            XCTAssertFalse(welcomeSetupMayBeDue(session), "\(fields)")
        }
    }

    func testAnAccountInUseIsNotNewAndAFailedReadIsNoAnswer() async throws {
        let (_, session) = try await signIn()
        let api = fixture.repository.rawApi
        let empty = try await accountIsNew(api, session)
        XCTAssertTrue(empty)
        RecoveryURLProtocol.route("/measurements", .init(status: 503, body: "{}"))
        do {
            _ = try await accountIsNew(api, session)
            XCTFail("a failed read counted as an empty account")
        } catch {}
        RecoveryURLProtocol.route("/measurements", .init(body: #"[{"id":"r1","member_id":"member-1","metric_type":"weight","value":72,"unit":"kg","measured_at":"2026-10-19T08:05:00Z"}]"#))
        let used = try await accountIsNew(api, session)
        XCTAssertFalse(used)
    }

    func testTheStepsDoneAreReadFromTheAccount() async throws {
        let (_, session) = try await signIn()
        let api = fixture.repository.rawApi
        let none = try await doneFirstSteps(api, session)
        XCTAssertEqual(none, [])
        func reading(_ source: String, _ sourceId: String) -> RecoveryURLProtocol.Reply {
            .init(body: #"[{"id":"r1","member_id":"member-1","metric_type":"weight","value":72,"unit":"kg","measured_at":"2026-10-19T08:05:00Z","source":"\#(source)","source_id":\#(sourceId)}]"#)
        }
        RecoveryURLProtocol.route("/measurements", reading("manual", "null"))
        let typed = try await doneFirstSteps(api, session)
        XCTAssertEqual(typed, ["reading"])
        RecoveryURLProtocol.route("/measurements", reading("health_app", #""w1""#))
        let synced = try await doneFirstSteps(api, session)
        XCTAssertEqual(synced, ["reading", "device"])
    }

    func testTheCardListsWhatIsLeftAndHidesItself() async throws {
        let (_, session) = try await signIn(["unit_system": "metric", "goals": ["condition"], "onboarding": ["welcome": "done", FIRST_STEPS_KEY: "done"]])
        XCTAssertTrue(firstStepsWanted(session))
        var opened: [String] = [], hidden = 0
        let host = DecimalFormHost(ScrollView {
            FirstStepsCard(session: session, done: ["document"], onStep: { opened.append($0) }, onHide: { hidden += 1 }).padding()
        }.background(Color.brandBackground).dossierMDTheme(mode: .LIGHT))
        defer { host.close() }
        try await host.reveal("1 of 4 done")
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").hasPrefix("Upload a document") })
        add(host.picture("setup-4-first-steps"))
        try await host.activate("Add a lab result, Type one in, or upload the report")
        try await host.activate("Hide this list")
        XCTAssertEqual(opened, ["lab"])
        XCTAssertEqual(hidden, 1)
    }

    func testEachStepOpensThePageThatHoldsItsForm() {
        let expected = ["medication": "medications/m1", "lab": "labs/m1", "person": "people", "document": "documents",
                        "device": "integrations", "reading": "measurements/m1"]
        XCTAssertEqual(Set(expected.keys), Set(FIRST_STEP_COPY.keys))
        for (step, route) in expected { XCTAssertEqual(firstStepRoute(step, selfId: "m1").route, route) }
        XCTAssertNil(firstStepRoute("device", selfId: "m1").key)
    }

    func testBirthYear() {
        for ok in ["", "1850", "1990", "2026"] { XCTAssertTrue(birthYearOk(ok, thisYear: 2026), ok) }
        for bad in ["1", "199", "1849", "2027"] { XCTAssertFalse(birthYearOk(bad, thisYear: 2026), bad) }
    }
}
