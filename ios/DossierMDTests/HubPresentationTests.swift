import XCTest
import SwiftUI
import UIKit
import CryptoKit
@testable import DossierMD

// Actual-view capability regressions.
final class HubPresentationTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!
    // Each test has its own port, so a late request from an earlier test's screen isn't taken for its own.
    private static var port = 40_000
    override func setUp() async throws {
        try await super.setUp()
        await MainActor.run { OfflineState.shared.markOnline(); ActivePerson.shared.clear() }
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        Self.port += 1
        let port = Self.port
        api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost:\(port)/")! })
        respond()
    }

    private func respond(_ hubs: String = "[]") {
        AuthStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/members/m1/hubs") { body = hubs }
            else if path.hasSuffix("/members/m1") { body = #"{"id":"m1","display_name":"Maya Ellison","is_self":true,"journal_visibility":"private"}"# }
            else if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Maya Ellison","is_self":true,"journal_visibility":"private"}]"# }
            else if path.hasSuffix("/usage") { body = "{}" }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    override func tearDown() async throws {
        await MainActor.run { OfflineState.shared.markOnline(); ActivePerson.shared.clear() }
        tokens.clear()
        AuthStubURLProtocol.reset()
        try await super.tearDown()
    }

    private func session(_ role: String, _ hidden: [String] = [], _ flags: [String: Bool] = ["hub_builder": true, "condition_hubs": true]) throws -> Session {
        let json: [String: Any] = ["id": "u1", "email": "maya@example.test", "display_name": "Maya Ellison", "hidden_features": hidden, "units": [], "onboarding": ["welcome": "done"]]
        let me = try JSONDecoder().decode(Me.self, from: JSONSerialization.data(withJSONObject: json))
        return Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", featureFlags: flags, role: role, flagResolution: .resolved)
    }
    @MainActor private func labels(_ root: UIView) -> [String] {
        AccessibilityTree.labels(root)
    }
    @MainActor private func rendered<V: View>(_ view: V, awaiting text: String) async -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 6000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for _ in 0..<500 {
            host.view.layoutIfNeeded()
            let found = labels(host.view)
            if found.contains(where: { $0.contains(text) }) { return found }
            try? await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Actual view never rendered \(text)")
        return labels(host.view)
    }
    @MainActor func testEmptyAdherenceExplainsTheMissingSchedule() async {
        let labels = await rendered(HubAdherenceBody(
            supplements: [], intakes: [],
            window: ResolvedWindow(start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z"), tz: "UTC"
        ), awaiting: "No schedule to measure against")
        XCTAssertTrue(labels.contains { $0.contains("No schedule to measure against") })
        XCTAssertFalse(labels.contains { $0.contains("Nothing on the regimen in this window.") })
    }

    @MainActor func testPersonCardHonorsSelfHiddenBuilder() async throws {
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        for (role, hidden, expected, builds) in [
            ("owner", ["hub_builder"], "No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.", false),
            ("owner", [], "No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard.", true),
            ("viewer", [], "No hubs for Maya Ellison yet.", false),
        ] {
            let current = try session(role, hidden)
            let labels = await rendered(PersonScreen(vm: vm, session: current, memberId: "m1", onBack: {})
                .environment(\.currentFeatureSession, { current }), awaiting: expected)
            XCTAssertTrue(labels.contains { $0.contains(expected) })
            XCTAssertEqual(labels.contains { $0 == "New hub" }, builds)
            XCTAssertEqual(labels.contains { $0.contains("build your own dashboard") }, builds)
            XCTAssertTrue(labels.contains { $0 == "All hubs" })
        }
        let unexpected = AuthStubURLProtocol.requests.filter {
            $0.url!.port == Self.port && ($0.url!.path.contains("hub-templates") || $0.httpMethod == "POST")
        }
        XCTAssertEqual(unexpected.map { "\($0.httpMethod ?? "") \($0.url!.path)" }, [])
    }

    // TWIN: Android EmergencyShareControlTest `a person DossierMD says is gone is not shown from the saved copy`.
    @MainActor func testAPersonDossierMDRefusesIsReplacedByNotFound() async throws {
        AuthStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/members/m1") { return .init(status: 404, contentType: "application/json", body: #"{"detail":"Member not found"}"#) }
            return .init(status: 200, contentType: "application/json", body: path.hasSuffix("/members")
                ? #"[{"id":"m1","display_name":"Maya Ellison","is_self":true,"journal_visibility":"private"}]"# : path.hasSuffix("/usage") ? "{}" : "[]")
        }
        let vm = MainViewModel(repo: DossierMDRepository(api: api, tokens: tokens), startBackgroundWork: false)
        let labels = await rendered(PersonScreen(vm: vm, session: try session("owner"), memberId: "m1", onBack: {}), awaiting: "Person not found")
        XCTAssertTrue(labels.contains { $0 == "Back to people" })
        XCTAssertFalse(labels.contains { $0.contains("Maya Ellison") || $0.contains("Relationships") })
    }

    @MainActor func testIndexUsesPublishedCapabilityIncludingMissingFlagAndViewer() async throws {
        let repo = DossierMDRepository(api: api, tokens: tokens)
        for (role, flags, builds) in [("owner", [String: Bool](), false), ("owner", ["hub_builder": false], false), ("owner", ["hub_builder": true], true), ("viewer", ["hub_builder": true], false)] {
            let text = builds ? "Start from a condition template or build your own dashboard." : "Dashboards for your recorded conditions, with related readings, results and documents."
            respond(role == "viewer" ? #"[{"id":"saved","member_id":"m1","title":"Saved dashboard","tile_count":1}]"# : "[]")
            let labels = await rendered(HubsScreen(repo: repo, session: try session(role, [], flags)), awaiting: role == "viewer" ? "Saved dashboard" : text)
            XCTAssertTrue(labels.contains { $0.contains(text) })
            XCTAssertEqual(labels.contains { $0 == "New hub" }, builds)
            if role == "viewer" { XCTAssertTrue(labels.contains { $0.contains("Saved dashboard") }) }
        }
    }

    // TWIN: Android ui/HubScreenTest.kt ↔ web HubPage/HubEditor.test.tsx.
    private func respondHub(dataStatus: Int = 200, dataDelay: TimeInterval = 0, preset: String? = nil) {
        AuthStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/hubs/h1") {
                let window = preset.map { #"{"preset":"\#($0)"}"# } ?? #"{"start":"2026-10-01","end":"2026-10-16"}"#
                body = #"{"id":"h1","member_id":"m1","title":"My hub","version":3,"default_window":\#(window),"tiles":[{"id":"n1","kind":"note","text":"My plan"}]}"#
            } else if path.hasSuffix("/hub-data") {
                if dataStatus != 200 {
                    return .init(status: dataStatus, contentType: "application/json", body: #"{"detail":"unavailable"}"#, delay: dataDelay)
                }
                body = #"{"window":{"start":"2026-10-01T00:00:00Z","end":"2026-10-16T23:59:59Z"},"tz":"UTC","generated_at":"2026-10-16T12:00:00Z","tiles":[]}"#
            } else if path.hasSuffix("/members/m1") {
                body = #"{"id":"m1","display_name":"Maya Ellison","is_self":true,"journal_visibility":"private"}"#
            } else if path.hasSuffix("/hub-templates") {
                body = #"[{"key":"asthma","label":"Asthma","title":"Asthma","tiles":[]}]"#
            } else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body, delay: path.hasSuffix("/hub-data") ? dataDelay : 0)
        }
    }

    // TWIN: Android HubScreenTest.scopeDenialSurvivesWindowFailureAndPendingRetry.
    @MainActor func testScopeDenialSurvivesWindowFailureAndPendingRetry() async throws {
        respondHub(preset: "30d")
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let host = UIHostingController(rootView: HubScreen(repo: repo, session: try session("owner"), hubId: "h1"))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.labels(host.view).contains("My plan") }
        try await waitFor { AuthStubURLProtocol.count(pathSuffix: "/hub-data") > 0 }
        respondHub(dataStatus: 403)
        try await choose("90 days", from: "Time range", in: window)
        try await waitFor { self.labels(host.view).contains("You don't have access to this.") }
        XCTAssertFalse(labels(host.view).contains("My plan"))
        respondHub(dataStatus: 503)
        let beforeFailure = AuthStubURLProtocol.count(pathSuffix: "/hub-data")
        try await choose("30 days", from: "Time range", in: window)
        try await waitFor { AuthStubURLProtocol.count(pathSuffix: "/hub-data") > beforeFailure }
        XCTAssertTrue(labels(host.view).contains("You don't have access to this."))
        XCTAssertFalse(labels(host.view).contains("My plan"))
        let before = AuthStubURLProtocol.requests.filter { $0.url!.path.hasSuffix("/hub-data") }.count
        respondHub(dataDelay: 1)
        HubsRefresh.shared.bump(.DATA)
        try await waitFor { AuthStubURLProtocol.requests.filter { $0.url!.path.hasSuffix("/hub-data") }.count > before }
        XCTAssertTrue(labels(host.view).contains("You don't have access to this."))
        XCTAssertFalse(labels(host.view).contains("My plan"))
        try await waitFor { self.labels(host.view).contains("My plan") }
        XCTAssertFalse(labels(host.view).contains("You don't have access to this."))
    }

    // TWIN: Android HubScreenTest.siblingDraftDenialWithdrawsMountedHub.
    @MainActor func testSiblingDraftDenialWithdrawsMountedHub() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let vault = OfflineVault(baseDir: directory, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        vault.setActiveScope("u1", "f1")
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let wrapped = OfflineFallbackApi(tokens: tokens, session: URLSession(configuration: config), vault: vault)
        let repo = DossierMDRepository(api: wrapped, rawApi: api, tokens: tokens, vault: vault)
        respondHub(preset: "30d")
        let host = UIHostingController(rootView: HubScreen(repo: repo, session: try session("owner"), hubId: "h1"))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.labels(host.view).contains("My plan") }
        try await waitFor { vault.read("u1", "f1", VaultDatasets.hubData("h1", "30d")) != nil }
        var preview = HubDataRequest(tiles: [HubTile(id: "preview", kind: "mood")])
        preview.window = HubWindow(preset: "90d")
        respondHub(dataStatus: 403)
        do { _ = try await repo.api.hubData("f1", "m1", preview); XCTFail("Preview must be denied") }
        catch { XCTAssertEqual(403, (error as? ApiError)?.status) }
        try await waitFor { self.labels(host.view).contains("You don't have access to this.") }
        XCTAssertFalse(labels(host.view).contains("My plan"))
        respondHub()
        _ = try await repo.api.hubData("f1", "m1", preview)
        XCTAssertFalse(labels(host.view).contains("My plan"))
        HubsRefresh.shared.bump(.DATA)
        try await waitFor { self.labels(host.view).contains("My plan") }
    }

    @MainActor private func control(_ label: String, in root: NSObject) -> NSObject? {
        AccessibilityTree.button(root, label)
    }
    @MainActor private func field(in view: UIView) -> UITextField? {
        if let field = view as? UITextField { return field }
        return view.subviews.lazy.compactMap { self.field(in: $0) }.first
    }
    @MainActor private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<500 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Hub editor did not settle")
        throw NSError(domain: "HubPresentationTests", code: 1)
    }
    @MainActor private func tap(_ label: String, in root: NSObject) throws {
        let button = try XCTUnwrap(control(label, in: root))
        XCTAssertFalse(button.accessibilityTraits.contains(.notEnabled))
        if let button = button as? UIButton { button.sendActions(for: .touchUpInside) }
        else { XCTAssertTrue(button.accessibilityActivate()) }
    }

    /// Chooses a row of a SwiftUI Menu, opened first when its button doesn't carry the rows yet.
    @MainActor private func choose(_ row: String, from menu: String, in window: UIWindow) async throws {
        if buttonMenuAction(row, in: window) == nil { try tap(menu, in: window) }
        try await waitFor { buttonMenuAction(row, in: window) != nil }
        await performMenuAction(try XCTUnwrap(buttonMenuAction(row, in: window)))
    }

    // A hub is usually named after its condition; the header must not say the name twice.
    @MainActor func testAHubNamedAfterItsConditionSaysTheNameOnce() async throws {
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let current = try session("owner")
        for (condition, eyebrow) in [("Lung condition", "Maya Ellison · Lung condition"), ("Asthma", "Maya Ellison")] {
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond { request in
                let path = request.url!.path
                let body: String
                if path.hasSuffix("/hubs/h1") {
                    body = #"{"id":"h1","member_id":"m1","record_id":"r1","title":"Asthma","version":3,"default_window":{"preset":"30d"},"tiles":[]}"#
                } else if path.hasSuffix("/members/m1") {
                    body = #"{"id":"m1","display_name":"Maya Ellison","is_self":true,"journal_visibility":"private"}"#
                } else if path.hasSuffix("/records") {
                    body = #"[{"id":"r1","member_id":"m1","record_type":"condition","title":"\#(condition)"}]"#
                } else if path.hasSuffix("/hub-data") {
                    body = #"{"window":{"start":"2026-10-01T00:00:00Z","end":"2026-10-16T23:59:59Z"},"tz":"UTC","generated_at":"2026-10-16T12:00:00Z","tiles":[]}"#
                } else { body = "[]" }
                return .init(status: 200, contentType: "application/json", body: body)
            }
            // The linked condition is read only for the session the app is showing.
            let host = UIHostingController(rootView: HubScreen(repo: repo, session: current, hubId: "h1")
                .environment(\.currentFeatureSession, { current }))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
            window.rootViewController = host
            window.makeKeyAndVisible()
            defer { window.isHidden = true }
            try await waitFor { AuthStubURLProtocol.count(pathSuffix: "/records") > 0 }
            try await waitFor { self.labels(host.view).contains(eyebrow) }
            // Time for the condition's name to arrive and, wrongly, to be added.
            try await Task.sleep(nanoseconds: 500_000_000)
            XCTAssertEqual(Set(labels(host.view).filter { $0.hasPrefix("Maya Ellison") }), [eyebrow])
        }
    }

    @MainActor func testOpenDraftSurvivesCapabilityLossWithoutWrites() async throws {
        respondHub()
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let allowed = try session("owner")
        let host = UIHostingController(rootView: HubScreen(repo: repo, session: allowed, hubId: "h1"))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.control("More actions for My hub", in: window) != nil }
        try await choose("Customize", from: "More actions for My hub", in: window)
        try await waitFor { self.field(in: host.view) != nil }
        let title = try XCTUnwrap(field(in: host.view))
        title.text = "Unsaved name"
        title.sendActions(for: .editingChanged)
        try await waitFor { self.labels(host.view).contains { $0.contains("Unsaved name") } }
        for denied in [try session("viewer"), try session("owner", [], ["hub_builder": false]), try session("owner", ["hub_builder"])] {
            host.rootView = HubScreen(repo: repo, session: denied, hubId: "h1")
            try await waitFor { self.control("Save", in: window)?.accessibilityTraits.contains(.notEnabled) == true }
            XCTAssertEqual(field(in: host.view)?.text, "Unsaved name")
            XCTAssertEqual(field(in: host.view)?.isEnabled, false)
            for label in ["Save", "Add tile", "Start from a template"] {
                let button = try XCTUnwrap(control(label, in: window))
                XCTAssertTrue(button.accessibilityTraits.contains(.notEnabled))
                _ = button.accessibilityActivate()
            }
            XCTAssertFalse(AuthStubURLProtocol.requests.contains { ["PUT", "DELETE", "PATCH"].contains($0.httpMethod ?? "") || $0.url!.path.hasSuffix("/hub-templates") })
            host.rootView = HubScreen(repo: repo, session: allowed, hubId: "h1")
            try await waitFor { self.control("Save", in: window)?.accessibilityTraits.contains(.notEnabled) == false }
            XCTAssertEqual(field(in: host.view)?.text, "Unsaved name")
        }
        try tap("Save", in: window)
        try await waitFor { AuthStubURLProtocol.requests.contains { $0.httpMethod == "PUT" } }
        let writes = AuthStubURLProtocol.requests.filter { $0.httpMethod == "PUT" }
        XCTAssertEqual(writes.count, 1)
        let request = try XCTUnwrap(writes.first)
        // URLSession commonly passes the body to URLProtocol as a stream.
        var body = request.httpBody ?? Data()
        if body.isEmpty, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                body.append(buffer, count: count)
            }
        }
        let update = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(update["title"] as? String, "Unsaved name")
        XCTAssertEqual(update["version"] as? Int, 3)
    }

    @MainActor func testCapabilityLossConcealsAnOpenTemplatePicker() async throws {
        respondHub()
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let allowed = try session("owner")
        let host = UIHostingController(rootView: HubScreen(repo: repo, session: allowed, hubId: "h1"))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.control("More actions for My hub", in: window) != nil }
        try await choose("Customize", from: "More actions for My hub", in: window)
        try await waitFor { self.control("Start from a template", in: window) != nil }
        try tap("Start from a template", in: window)
        try await waitFor { self.labels(window).contains { $0.contains("Asthma") } }
        let reads = AuthStubURLProtocol.requests.filter { $0.url!.path.hasSuffix("/hub-templates") }.count
        host.rootView = HubScreen(repo: repo, session: try session("viewer"), hubId: "h1")
        try await waitFor { !self.labels(window).contains { $0.contains("Asthma") } && self.control("Save", in: window) != nil }
        XCTAssertTrue(try XCTUnwrap(control("Save", in: window)).accessibilityTraits.contains(.notEnabled))
        XCTAssertEqual(AuthStubURLProtocol.requests.filter { $0.url!.path.hasSuffix("/hub-templates") }.count, reads)
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { ["PUT", "DELETE", "PATCH"].contains($0.httpMethod ?? "") })
    }
}
