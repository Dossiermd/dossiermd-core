import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

// TWIN: Android FeatureReadRoutesTest. These host production leaves and the route registry
// over the same real repository/URLProtocol fixtures as recovery and Settings journeys.
@MainActor final class FeatureReadRoutesTests: XCTestCase {
    private final class Owner: ObservableObject {
        @Published var session: Session
        /// Which mount is live. The test sets `session` before it mounts the next screen, so the
        /// screen it replaces would otherwise re-render with the new session and read once more.
        @Published var mounted = 0
        init(_ session: Session) { self.session = session }
    }
    private final class DebounceClock {
        var pending: [CheckedContinuation<Void, Error>] = []
        func delay(_ nanoseconds: UInt64) async throws {
            XCTAssertEqual(nanoseconds, 280_000_000)
            try await withCheckedThrowingContinuation { pending.append($0) }
        }
        func advance() { let waiters = pending; pending = []; waiters.forEach { $0.resume() } }
    }
    private struct Hosted: View {
        @ObservedObject var owner: Owner
        let generation: Int
        let content: (Session) -> AnyView
        var body: some View {
            if owner.mounted == generation {
                content(owner.session).environment(\.currentFeatureSession, { owner.session })
                    .environment(\.scenePhase, .active)
            }
        }
    }
    private final class HistoryPath: ObservableObject { @Published var routes: [String] = [] }
    private struct HistoryStack: View {
        @ObservedObject var path: HistoryPath
        let repo: DossierMDRepository
        let session: Session
        var body: some View {
            NavigationStack(path: $path.routes) {
                FamilyHistoryEntryRoute(repo: repo, session: session, onOpenRelative: { _, _ in })
                    .navigationDestination(for: String.self) { _ in Text("A page over the history") }
            }
        }
    }
    private func variants(_ base: Session, _ flag: String) throws -> [Session] {
        var pending = base; pending.flagResolution = .pending
        var error = base; error.flagResolution = .error
        var off = base; off.featureFlags[flag] = false
        var json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(base.me)) as? [String: Any])
        json["hidden_features"] = [flag]
        let hiddenMe = try JSONDecoder().decode(Me.self, from: JSONSerialization.data(withJSONObject: json))
        let hidden = Session(me: hiddenMe, activeFamilyId: base.activeFamilyId, selfMemberId: base.selfMemberId,
            featureFlags: base.featureFlags, role: base.role, usage: base.usage,
            featureFlagsLive: base.featureFlagsLive, flagResolution: .resolved)
        return [pending, error, off, hidden, base]
    }
    private func mount(_ shell: SettingsShellHarness, _ owner: Owner, _ content: @escaping (Session) -> AnyView) async {
        owner.mounted += 1
        shell.window.rootViewController = UIHostingController(rootView: Hosted(owner: owner, generation: owner.mounted, content: content).environmentObject(shell.vm))
        shell.window.layoutIfNeeded()
        // Let SwiftUI install every task before inspecting the transport ledger.
        for _ in 0..<40 { await Task.yield() }
    }
    private func base(_ shell: SettingsShellHarness) throws -> Session {
        guard case .LoggedIn(var s) = shell.vm.auth else { throw SettingsQueueError.retired }
        s.featureFlags["labs"] = true; s.featureFlags["genetics"] = true
        s.featureFlags["family_history"] = true; s.featureFlags["screening"] = true
        s.featureFlags["documents"] = true; s.featureFlags["lab_extraction"] = true
        s.flagResolution = .resolved
        return s
    }
    private func assertRequest(_ suffix: String, count: Int, member: String? = nil) {
        let requests = RecoveryURLProtocol.requests().filter { $0.url?.path.hasSuffix(suffix) == true }
        // The whole ledger in order, so a stray read names the request that came with it.
        let ledger = RecoveryURLProtocol.requests().map { "\($0.httpMethod ?? "") \($0.url?.path ?? "")?\($0.url?.query ?? "")" }
        XCTAssertEqual(requests.count, count, "\(suffix) — requests: \(ledger)")
        for r in requests {
            XCTAssertEqual(r.httpMethod, "GET")
            XCTAssertTrue(r.url!.path.contains("/families/family-1/"))
            if let member { XCTAssertEqual(URLComponents(url: r.url!, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "member_id" }?.value, member) }
        }
    }
    func testBiologicalAgeLeafWaitsForResolvedVisibleLabs() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        RecoveryURLProtocol.route("/biological-age", .init(status: 404, body: #"{"detail":"not computable"}"#))
        let enabled = try base(shell)
        let owner = Owner(enabled)
        for (index, s) in try variants(enabled, "labs").enumerated() {
            owner.session = s
            await mount(shell, owner) { session in AnyView(BiologicalAgeCard(repo: shell.fixture.repository,
                session: session, memberId: "member-1", currentSession: { owner.session })) }
            if index == 4 { try await waitUntil { RecoveryURLProtocol.count("/biological-age") >= 1 } }
            assertRequest("/members/member-1/biological-age", count: index == 4 ? 1 : 0)
            XCTAssertFalse(shell.containsText("Biological age"), "Missing-marker 404 remains quiet")
        }
    }
    func testBiologicalAgeLeafAndPersonRespectReadiness() async throws {
        try await testBiologicalAgeLeafWaitsForResolvedVisibleLabs()
        try await routeMatrix("person/member-1", flag: "labs", suffix: "/biological-age")
    }
    func testPersonHereditaryRiskRespectsReadiness() async throws {
        try await routeMatrix("person/member-1", flag: "family_history", suffix: "/hereditary-risk")
    }
    func testScreeningHereditaryRiskRespectsReadiness() async throws {
        try await routeMatrix("screening/member-1", flag: "family_history", suffix: "/hereditary-risk")
    }
    func testFamilyHistoryAndTreeAnnotationsRespectReadiness() async throws {
        // iOS Tree has no history annotation reader; it must not acquire one.
        try await routeMatrix("history", flag: "family_history", suffix: "/family-history")
    }
    private func routeMatrix(_ route: String, flag: String, suffix: String) async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let enabled = try base(shell)
        RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"birth_year":1980,"sex":"female","journal_visibility":"private"}"#))
        RecoveryURLProtocol.route("/biological-age", .init(status: 404, body: #"{"detail":"not computable"}"#))
        if route == "document/doc-1" {
            RecoveryURLProtocol.route("/documents/doc-1", .init(body: #"{"id":"doc-1","member_id":"member-1","filename":"report.txt","content_type":"text/plain","document_type":"lab","scan_status":"clean"}"#))
        }
        if route == "collection/col-1" {
            RecoveryURLProtocol.route("/collections/col-1", .init(body: #"{"id":"col-1","member_id":"member-1","name":"Synthetic collection","document_type":"lab","documents":[]}"#))
        }
        if suffix == "/hereditary-risk" {
            RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"birth_year":1960,"sex":"female","journal_visibility":"private"}]"#))
            RecoveryURLProtocol.route("/hereditary-risk", .init(body: #"[{"title":"Breast cancer","relative_id":"relative-1","relative_name":"Synthetic relative","degree":1,"occurred_on":"2026-10-16"}]"#))
        }
        let owner = Owner(enabled)
        let initial = RecoveryURLProtocol.count(suffix)
        for (index, s) in try variants(enabled, flag).enumerated() {
            owner.session = s
            await mount(shell, owner) { session in AnyView(RouteView(route: route, session: session,
                navigate: { _ in }, goTop: { _ in }, notifChanged: {})) }
            if index == 4 { try await waitUntil { RecoveryURLProtocol.count(suffix) >= initial + 1 } }
            XCTAssertEqual(RecoveryURLProtocol.count(suffix), initial + (index == 4 ? 1 : 0),
                "\(route): state \(index) — requests: \(RecoveryURLProtocol.requests().map { "\($0.httpMethod ?? "") \($0.url?.path ?? "")" })")
        }
        if suffix == "/hereditary-risk" {
            if route.hasPrefix("person/") { try await shell.assertText("Breast cancer") }
            else { try await shell.assertText("A first-degree relative has a related condition — guidelines often suggest starting earlier; discuss timing with your doctor.") }
        }
        for request in shell.requests.filter({ $0.url?.path.hasSuffix(suffix) == true }) {
            XCTAssertEqual(request.httpMethod, "GET")
            XCTAssertTrue(request.url!.path.contains("/families/family-1/"))
            if suffix == "/hereditary-risk" || suffix == "/biological-age" { XCTAssertTrue(request.url!.path.contains("/members/member-1/")) }
        }
    }
    func testMedicalHistoryResolvedLabsOffOrHiddenCompletesWithoutLabRead() async throws {
        for index in [2, 3] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            // The records step already skipped avoids first-run setup while every history source
            // is empty. (An undated record would be on the timeline under "Date unknown", which is
            // not an empty history.)
            let variant = try variants(base(shell), "labs")[index]
            var json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(variant.me)) as? [String: Any])
            json["onboarding"] = ["records": "skipped"]
            let me = try JSONDecoder().decode(Me.self, from: JSONSerialization.data(withJSONObject: json))
            let owner = Owner(Session(me: me, activeFamilyId: variant.activeFamilyId, selfMemberId: variant.selfMemberId,
                featureFlags: variant.featureFlags, role: variant.role, usage: variant.usage,
                featureFlagsLive: variant.featureFlagsLive, flagResolution: variant.flagResolution))
            RecoveryURLProtocol.route("/records", .init(body: "[]"))
            for path in ["/events", "/immunizations", "/episodes", "/lab-panels"] {
                RecoveryURLProtocol.route(path, .init(body: "[]"))
            }
            let before = RecoveryURLProtocol.count("/lab-panels")
            await mount(shell, owner) { s in AnyView(MedicalHistoryScreen(vm: shell.vm, session: s, preselectMemberId: "member-1")) }
            try await shell.assertText("No dated history yet")
            XCTAssertEqual(RecoveryURLProtocol.count("/lab-panels"), before)
            XCTAssertTrue(shell.requests.contains { $0.httpMethod == "GET" && $0.url?.path.hasSuffix("/families/family-1/records") == true })
        }
    }
    func testMedicalHistoryPendingOrErrorDoesNotClaimEmptyHistory() async throws {
        for index in [0, 1] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            let owner = Owner(try variants(base(shell), "labs")[index])
            for path in ["/records", "/events", "/immunizations", "/episodes", "/lab-panels"] {
                RecoveryURLProtocol.route(path, .init(body: "[]"))
            }
            let before = RecoveryURLProtocol.count("/lab-panels")
            let eventsBefore = RecoveryURLProtocol.count("/events")
            await mount(shell, owner) { s in AnyView(MedicalHistoryScreen(vm: shell.vm, session: s, preselectMemberId: "member-1")) }
            try await waitUntil { RecoveryURLProtocol.count("/events") > eventsBefore }
            for _ in 0..<40 { await Task.yield() }
            XCTAssertEqual(RecoveryURLProtocol.count("/lab-panels"), before)
            XCTAssertFalse(shell.containsText("No dated history yet"))
        }
    }
    func testRecordCatalogueWaitsForResolutionWithoutOptionalPaywall() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let enabled = try base(shell)
        RecoveryURLProtocol.route("/condition-catalog", .init(body: #"{"concepts":[]}"#))
        let owner = Owner(enabled)
        for (index, s) in try variants(enabled, "labs").enumerated() {
            owner.session = s
            let before = RecoveryURLProtocol.count("/condition-catalog")
            let clock = DebounceClock()
            await mount(shell, owner) { session in AnyView(AddRecordDialog(memberId: "member-1", repo: shell.fixture.repository,
                familyId: "family-1", session: session, currentSession: { owner.session }, onDismiss: {}, onSave: { _, _ in },
                preferredTaxonomy: "icd10", defaultTitle: "asthma").environment(\.conditionCatalogDelay, { try await clock.delay($0) })) }
            if index >= 1 {
                try await waitUntil { !clock.pending.isEmpty }
                XCTAssertEqual(RecoveryURLProtocol.count("/condition-catalog"), before)
                clock.advance()
                try await waitUntil { RecoveryURLProtocol.count("/condition-catalog") == before + 1 }
            }
            XCTAssertEqual(RecoveryURLProtocol.count("/condition-catalog"), before + (index >= 1 ? 1 : 0))
        }
        for r in RecoveryURLProtocol.requests().filter({ $0.url?.path.hasSuffix("/condition-catalog") == true }) {
            XCTAssertEqual(r.httpMethod, "GET")
            let q = URLComponents(url: r.url!, resolvingAgainstBaseURL: false)?.queryItems
            XCTAssertEqual(q?.first { $0.name == "q" }?.value, "asthma")
            XCTAssertEqual(q?.first { $0.name == "category" }?.value, "Condition")
            XCTAssertTrue(r.url!.path.contains("/families/family-1/"))
        }
    }
    func testGeneticsCompactFailureOffersRealRetry() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/genetic-variants", .init(status: 503), .init(body: "[]"))
        await mount(shell, owner) { session in AnyView(GeneticsPersonSection(repo: shell.fixture.repository,
            session: session, memberId: "member-1", currentSession: { owner.session })) }
        try await shell.assertText("Couldn't load genetics information")
        let before = RecoveryURLProtocol.count("/genetic-variants")
        try await shell.activate("Try again")
        try await waitUntil { RecoveryURLProtocol.count("/genetic-variants") == before + 1 }
        try await shell.assertAbsent("Couldn't load genetics information")
    }
    func testSecondaryRoutesRetainPendingAndErrorDestinations() async throws {
        for route in ["documents", "document/doc-1", "collection/col-1", "labs/member-1", "genetics", "history", "extract/doc-1"] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
            let enabled = try base(shell)
            let owner = Owner(enabled)
            var redirects: [String] = []
            for resolution in [FlagResolution.pending, .error] {
                var s = enabled; s.flagResolution = resolution; owner.session = s
                await mount(shell, owner) { session in AnyView(RouteView(route: route, session: session,
                    navigate: { _ in }, goTop: { redirects.append($0) }, notifChanged: {})) }
                XCTAssertTrue(redirects.isEmpty, route)
            }
            shell.close()
        }
    }
    func testHeldBiologicalAgeCannotPublishAfterHide() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let gate = RecoveryResponseGate()
        RecoveryURLProtocol.route("/biological-age", .init(body: #"{"phenotypic_age":39,"chronological_age":46,"age_delta":-7,"headline":"Synthetic age sentinel","contributors":[]}"#, gate: gate))
        let enabled = try base(shell); let owner = Owner(enabled)
        await mount(shell, owner) { s in AnyView(BiologicalAgeCard(repo: shell.fixture.repository,
            session: s, memberId: "member-1", currentSession: { owner.session })) }
        try await waitUntil { RecoveryURLProtocol.count("/biological-age") == 1 }
        owner.session = try variants(enabled, "labs")[3]
        for _ in 0..<40 { await Task.yield() }
        gate.release()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("Biological age"))
    }
    private let documentBody = #"[{"id":"doc-1","member_id":"member-1","filename":"report.txt","content_type":"text/plain","document_type":"lab","document_date":"2026-10-16","parse_status":"parsed","scan_status":"clean","exclude_from_processing":false}]"#
    private var documentMetadata: String { String(documentBody.dropFirst().dropLast()) }
    private func extractionShell() async throws -> (SettingsShellHarness, Owner) {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        RecoveryURLProtocol.route("/documents", .init(body: documentBody))
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata))
        RecoveryURLProtocol.route("/extract", .init(body: #"{"document_id":"doc-1","member_id":"member-1","candidates":[],"text_preview":"Synthetic review text"}"#))
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"document_id":"doc-1","member_id":"member-1","candidates":[],"panel_type_guess":"custom"}"#))
        return (shell, Owner(try base(shell)))
    }
    func testSameScopeFlagRevalidationKeepsManualDraftAndRequiredKeyProjection() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L"}]}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.activate("Review 1 lab result")
        try await shell.edit("Value", value: "144")
        owner.session.featureFlags["genetics"] = false
        for _ in 0..<40 { await Task.yield() }
        try await shell.assertFieldValue("Value", "144")
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 1)
        owner.session.featureFlagsError = true
        for _ in 0..<40 { await Task.yield() }
        try await shell.assertFieldValue("Value", "144")
        try await shell.assertText("Couldn't check whether this page is available. Try again.")
        let save = try await shell.retainedAction("Save results")
        _ = save()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
        owner.session.featureFlagsError = false
        for _ in 0..<40 { await Task.yield() }
        try await shell.assertEnabled("Save results")
        try await shell.assertFieldValue("Value", "144")
    }

    func testNonFlagProfileSaveKeepsConfirmedAvailabilityWhileRechecking() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let before = try XCTUnwrap(shell.vm.currentFeatureSession())
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"labs":true}"#, gate: held))
        defer { held.release() }
        _ = try await shell.vm.saveProfile(ProfileUpdate(timezone: "UTC"))
        let checking = try XCTUnwrap(shell.vm.currentFeatureSession())
        XCTAssertEqual(checking.flagResolution, .resolved)
        XCTAssertEqual(checking.featureFlags, before.featureFlags)
        XCTAssertEqual(checking.featureReadKey(["labs"]), before.featureReadKey(["labs"]))
    }

    func testAdmittedLabSavePublishesThroughAvailabilityError() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L"}]}"#))
        RecoveryURLProtocol.route("/lab-panels", .init(body: "[]"), .init(body: #"{"id":"panel-1","member_id":"member-1","panel_type":"custom","panel_name":"Synthetic panel","collected_on":"2026-10-16","results":[]}"#, gate: held))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.activate("Review 1 lab result")
        try await shell.activate("Save results")
        try await waitUntil { held.isPending }
        owner.session.featureFlagsError = true
        for _ in 0..<40 { await Task.yield() }
        held.release()
        // A panel save never marks the document reviewed, and says the review is still open.
        try await shell.assertText(PANEL_SAVED_REVIEW_OPEN)
    }

    func testCoreReadsCompleteWithNoFlagSnapshot() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        owner.session.flagResolution = .error; owner.session.featureFlags = [:]
        let before = RecoveryURLProtocol.count("/records")
        await mount(shell, owner) { s in AnyView(AllergiesScreen(repo: shell.fixture.repository, session: s)) }
        try await waitUntil { RecoveryURLProtocol.count("/records") > before }
        XCTAssertTrue(owner.session.permitsRead([]))
        XCTAssertFalse(owner.session.permitsRead(["labs"]))
    }

    func testDisabledDocumentsTileHasNoLoadingOrSetupSurface() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let enabled = owner.session
        for variant in try variants(enabled, "documents")[2...3] {
            owner.session = variant
            await mount(shell, owner) { s in AnyView(HubDocumentsBody(ctx: HubTileContext(
                repo: shell.fixture.repository, session: s, familyId: s.activeFamilyId,
                memberId: "member-1", recordId: nil, window: TimeRangeSel(), tz: "Europe/London"))) }
            XCTAssertFalse(shell.containsText("Link this hub to a condition to show the documents linked to it."))
        }
        owner.session = enabled
        try await shell.assertText("Link this hub to a condition to show the documents linked to it.")
    }

    func testExtractionPersonMismatchSettlesInsteadOfSpinning() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        RecoveryURLProtocol.route("/extract", .init(body: #"{"member_id":"another-person","candidates":[]}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.assertText("This document's person changed. Try again.")
        try await shell.assertText("Retry extraction")
    }

    func testPersonLabCreateAndEditRetireOnHiddenOrOffLabs() async throws {
        for edit in [false, true] {
            let (shell, owner) = try await extractionShell(); defer { shell.close() }
            RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"birth_year":1980,"sex":"female"}"#))
            RecoveryURLProtocol.route("/lab-panels", .init(body: edit ? #"[{"id":"panel-1","member_id":"member-1","panel_type":"custom","panel_name":"Synthetic panel","collected_on":"2026-10-16","results":[{"id":"result-1","analyte":"haemoglobin","value":135,"unit":"g/L","flag":"normal"}]}]"# : "[]"))
            await mount(shell, owner) { s in AnyView(RouteView(route: "person/member-1", session: s,
                navigate: { _ in }, goTop: { _ in }, notifChanged: {})) }
            if edit {
                try await shell.activate("Edit panel")
            } else {
                try await shell.activate("Add lab panel")
                try await shell.activate("Add analyte")
                try await shell.edit("Analyte name", value: "Synthetic analyte")
                try await shell.edit("Value", value: "135")
            }
            let save = try await shell.retainedAction(edit ? "Save changes" : "Save results")
            if edit {
                var me = owner.session.me; me.hidden_features = ["labs"]
                let old = owner.session
                owner.session = Session(me: me, activeFamilyId: old.activeFamilyId, selfMemberId: old.selfMemberId,
                    featureFlags: old.featureFlags, role: old.role, flagResolution: .resolved, sessionEpoch: old.sessionEpoch)
            }
            else { owner.session.featureFlags["labs"] = false }
            for _ in 0..<40 { await Task.yield() }
            _ = save()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { ["POST", "PATCH"].contains($0.httpMethod ?? "") && $0.url?.path.contains("/lab-panels") == true })
            var me = owner.session.me; me.hidden_features = []
            let old = owner.session
            var enabled = old.featureFlags; enabled["labs"] = true
            owner.session = Session(me: me, activeFamilyId: old.activeFamilyId, selfMemberId: old.selfMemberId,
                featureFlags: enabled, role: old.role, flagResolution: .resolved, sessionEpoch: old.sessionEpoch)
            try await shell.activate(edit ? "Edit panel" : "Add lab panel")
            _ = save() // Reopening the same editor must never revive its retired callback.
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { ["POST", "PATCH"].contains($0.httpMethod ?? "") && $0.url?.path.contains("/lab-panels") == true })
        }
    }

    func testEnabledRunsEachPreviewOnce() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        for r in RecoveryURLProtocol.requests().filter({ $0.url?.path.hasSuffix("/extract") == true || $0.url?.path.hasSuffix("/lab-extract") == true }) {
            XCTAssertEqual(r.httpMethod, "POST")
            XCTAssertTrue(r.url!.path.contains("/families/family-1/documents/doc-1/"))
        }
    }
    func testMetadataBeforePreview() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let metadata = RecoveryResponseGate()
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata, gate: metadata))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { metadata.isPending }
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
        metadata.release()
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
    }
    func testPrivatePendingBlockedNeverPreview() async throws {
        for body in [documentMetadata.replacingOccurrences(of: "\"exclude_from_processing\":false", with: "\"exclude_from_processing\":true"),
                     documentMetadata.replacingOccurrences(of: "clean", with: "pending"),
                     documentMetadata.replacingOccurrences(of: "clean", with: "blocked")] {
            let (shell, owner) = try await extractionShell()
            RecoveryURLProtocol.route("/documents/doc-1", .init(body: body))
            await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
                session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
            try await waitUntil { RecoveryURLProtocol.count("/documents/doc-1") >= 1 }
            for _ in 0..<40 { await Task.yield() }
            XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 0)
            XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
            shell.close()
        }
    }
    func testSelectedDocumentOutsideListUsesExactMetadata() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        RecoveryURLProtocol.route("/documents", .init(body: documentBody.replacingOccurrences(of: "doc-1", with: "recent-doc")))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.assertText("View original document")
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        // One read for the selected document's metadata (it is not in the list) and one LIVE read
        // that pins its review (DocumentReview pinReview: never from a cache).
        assertRequest("/documents/doc-1", count: 2)
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        for request in shell.requests.filter({ $0.url?.path.hasSuffix("/extract") == true || $0.url?.path.hasSuffix("/lab-extract") == true }) {
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertTrue(request.url!.path.contains("/families/family-1/documents/doc-1/"))
        }
    }
    func testMissingOrMismatchedSelectedMetadataNeverPreviews() async throws {
        for reply in [RecoveryURLProtocol.Reply(status: 404, body: #"{"detail":"not found"}"#),
                      RecoveryURLProtocol.Reply(body: documentMetadata.replacingOccurrences(of: "doc-1", with: "another-doc"))] {
            let (shell, owner) = try await extractionShell(); defer { shell.close() }
            RecoveryURLProtocol.route("/documents/doc-1", reply)
            await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
                session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
            try await shell.assertText("This document couldn't be loaded. Try again.")
            assertRequest("/documents/doc-1", count: 1)
            XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 0)
            XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
        }
    }
    func testHeldSelectedMetadataCannotFollowAnotherDocument() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let held = RecoveryResponseGate()
        let other = documentMetadata.replacingOccurrences(of: "doc-1", with: "doc-2").replacingOccurrences(of: "report.txt", with: "other.txt")
        RecoveryURLProtocol.route("/documents", .init(body: "[\(documentMetadata),\(other)]"))
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata, gate: held))
        RecoveryURLProtocol.route("/documents/doc-2", .init(body: other))
        RecoveryURLProtocol.route("/extract", .init(body: #"{"document_id":"doc-2","member_id":"member-1","candidates":[],"text_preview":"Other synthetic review"}"#))
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"document_id":"doc-2","member_id":"member-1","candidates":[],"panel_type_guess":"custom"}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { held.isPending }
        try await shell.activate("other.txt")
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        held.release()
        for _ in 0..<40 { await Task.yield() }
        try await shell.assertText("Extract: other.txt")
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 1)
        for request in shell.requests.filter({ $0.url?.path.hasSuffix("/extract") == true || $0.url?.path.hasSuffix("/lab-extract") == true }) {
            XCTAssertTrue(request.url!.path.contains("/documents/doc-2/"))
        }
    }
    func testSameDocumentMetadataRefreshPreservesMeasurementCorrections() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let refreshed = RecoveryResponseGate()
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata),
            .init(body: documentMetadata.replacingOccurrences(of: "report.txt", with: "renamed.txt"), gate: refreshed))
        RecoveryURLProtocol.route("/extract", .init(body: #"{"member_id":"member-1","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Synthetic reading"}],"text_preview":"Synthetic reading"}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        try await shell.edit("Value", value: "72.5")
        OfflineState.shared.markOffline(nil); OfflineState.shared.markOnline()
        try await waitUntil { refreshed.isPending }
        try await shell.assertFieldValue("Value", "72.5")
        refreshed.release()
        try await shell.assertText("Extract: renamed.txt")
        try await shell.assertFieldValue("Value", "72.5")
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 1)
    }
    func testSameDocumentMetadataRefreshPreservesOpenLabDraft() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let refreshed = RecoveryResponseGate()
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata),
            .init(body: documentMetadata.replacingOccurrences(of: "report.txt", with: "renamed.txt"), gate: refreshed))
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L","label":"Haemoglobin","context":"Synthetic report"}]}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        try await shell.activate("Review 1 lab result")
        try await shell.edit("Value", value: "144")
        OfflineState.shared.markOffline(nil); OfflineState.shared.markOnline()
        try await waitUntil { refreshed.isPending }
        try await shell.assertFieldValue("Value", "144")
        refreshed.release()
        for _ in 0..<40 { await Task.yield() }
        try await shell.assertEnabled("Save results")
        try await shell.assertFieldValue("Value", "144")
        try await shell.activate("Cancel")
        try await shell.assertText("Extract: renamed.txt")
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 1)
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
    }
    func testManualLabNeedsNoExtraction() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        owner.session.featureFlags["lab_extraction"] = false
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.activate("Add lab results by hand")
        try await waitUntil { RecoveryURLProtocol.count("/lab-catalog") >= 1 }
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
    }
    func testFlagFlipDropsLateSeedsAndDialog() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/extract", .init(body: #"{"document_id":"doc-1","member_id":"member-1","candidates":[],"text_preview":"Retired clinical sentinel"}"#, gate: held))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { held.isPending }
        owner.session.featureFlags["lab_extraction"] = false
        for _ in 0..<40 { await Task.yield() }
        held.release()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
        XCTAssertFalse(shell.containsText("Retired clinical sentinel"))
        XCTAssertFalse(shell.requests.contains { ["PUT", "PATCH", "POST"].contains($0.httpMethod ?? "GET") && $0.url?.path.hasSuffix("/extract") != true })
    }

    func testRecordCatalogueUsesActualPersonHistoryAndAllergyEditors() async throws {
        for (route, action) in [("person/member-1", "Add record"), ("medical-history/member-1", "Add a record"), ("allergies/member-1", "Add allergy or intolerance")] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [], operatorFlags: ["labs": false])
            defer { shell.close() }
            RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"journal_visibility":"private"}"#))
            RecoveryURLProtocol.route("/condition-catalog", .init(body: #"{"concepts":[]}"#))
            shell.go(route)
            try await shell.activate(action)
            try await shell.edit("Title", value: "asthma")
            // A feature-flag refresh behind the form may send the same search again.
            try await waitUntil {
                shell.requests.contains { $0.url?.path.hasSuffix("/condition-catalog") == true && $0.url?.query?.contains("asthma") == true }
            }
            XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" })
        }
    }
    func testActualShellDocumentsOpensExtractionReview() async throws {
        // The Extract entry point is gated on the plan-tiered lab_extraction flag.
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [],
            operatorFlags: ["email_in": true, "support": true, "public_api": true, "lab_extraction": true])
        defer { shell.close() }
        RecoveryURLProtocol.route("/documents", .init(body: documentBody))
        RecoveryURLProtocol.route("/documents/doc-1", .init(body: documentMetadata))
        RecoveryURLProtocol.route("/extract", .init(body: #"{"member_id":"member-1","candidates":[],"text_preview":"Synthetic review"}"#))
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","candidates":[]}"#))
        shell.go("documents")
        try await shell.activate("Extract measurements from a document")
        try await shell.activate("report.txt")
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
    }
    func testBiologicalAgeEnabledEstimateIsVisible() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/biological-age", .init(body: #"{"phenotypic_age":39,"chronological_age":46,"age_delta":-7,"headline":"Synthetic estimate","contributors":[]}"#))
        await mount(shell, owner) { session in AnyView(BiologicalAgeCard(repo: shell.fixture.repository,
            session: session, memberId: "member-1", currentSession: { owner.session })) }
        try await shell.assertText("Biological age")
        assertRequest("/members/member-1/biological-age", count: 1)
    }

    func testCompactGeneticsRespectsFiveStates() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let enabled = try base(shell); let owner = Owner(enabled)
        RecoveryURLProtocol.route("/genetic-variants", .init(body: #"[{"id":"variant-1","member_id":"member-1","gene":"SYNTHETIC_GENE","exclude_from_processing":true}]"#))
        for (index, session) in try variants(enabled, "genetics").enumerated() {
            owner.session = session
            await mount(shell, owner) { s in AnyView(GeneticsPersonSection(repo: shell.fixture.repository,
                session: s, memberId: "member-1", currentSession: { owner.session })) }
            if index == 4 { try await shell.assertText("SYNTHETIC_GENE") }
            else { XCTAssertFalse(shell.containsText("SYNTHETIC_GENE")) }
            assertRequest("/genetic-variants", count: index == 4 ? 1 : 0, member: "member-1")
        }
    }
    func testScreeningRiskFailureWithholdsAdviceAndRealRetryRechecks() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"sex":"female","birth_year":1980,"journal_visibility":"private"}]"#))
        RecoveryURLProtocol.route("/hereditary-risk", .init(status: 503), .init(body: "[]"))
        await mount(shell, owner) { s in AnyView(ScreeningScreen(repo: shell.fixture.repository, session: s, preselectMemberId: "member-1")) }
        try await shell.assertText("Family history is unavailable. Screening advice is incomplete.")
        XCTAssertFalse(shell.containsText("Suggested for Sam Rivera"))
        let before = RecoveryURLProtocol.count("/hereditary-risk")
        try await shell.activate("Try again")
        try await waitUntil { RecoveryURLProtocol.count("/hereditary-risk") == before + 1 }
        try await shell.assertText("Suggested for Sam Rivera")
        XCTAssertTrue(RecoveryURLProtocol.count("/events") >= 1)
    }
    func testFamilyHistoryRealRetryRechecksAvailability() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [])
        defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/family-history", .init(status: 503), .init(body: #"{"entries":[]}"#))
        await mount(shell, owner) { s in AnyView(FamilyHistoryScreen(repo: shell.fixture.repository, session: s)) }
        try await shell.activate("Try again")
        try await waitUntil { RecoveryURLProtocol.count("/family-history") == 2 }
        owner.session.featureFlags["family_history"] = false
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("No hereditary conditions among your blood relatives yet."))
    }
    func testWrappedReviewUnmountRetiresRealCallbacksEvenAfterReenable() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        await mount(shell, owner) { s in AnyView(RequireFlag("lab_extraction", session: s, vm: shell.vm,
            onRedirect: {}, onManageFeatures: {}) {
                ParseDocumentScreen(repo: shell.fixture.repository, session: s,
                    currentSession: { owner.session }, preselectDocumentId: "doc-1")
            }) }
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 }
        let oldExtract = try await shell.retainedAction("Extract lab results")
        owner.session.featureFlags["lab_extraction"] = false
        for _ in 0..<40 { await Task.yield() }
        let before = RecoveryURLProtocol.count("/lab-extract")
        _ = oldExtract()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), before)
        owner.session.featureFlags["lab_extraction"] = true
        try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == before + 1 }
        let after = RecoveryURLProtocol.count("/lab-extract")
        _ = oldExtract()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), after)
    }
    func testRetainedExtractedPanelSaveCannotWriteAfterLabsOff() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L","label":"Haemoglobin","context":"Synthetic report"}]}"#))
        await mount(shell, owner) { s in AnyView(ExtractSection(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, documentId: doc.id, documentLabel: doc.displayName, doc: doc)) }
        try await shell.activate("Review 1 lab result")
        try await shell.assertEnabled("Save results")
        let oldSave = try await shell.retainedAction("Save results")
        owner.session.featureFlags["labs"] = false
        for _ in 0..<40 { await Task.yield() }
        let before = shell.requests.filter { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true }.count
        _ = oldSave()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(shell.requests.filter { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true }.count, before)
        XCTAssertFalse(shell.containsText(PANEL_SAVED_REVIEW_OPEN) || shell.containsText(PANEL_SAVED))
        owner.session.featureFlags["labs"] = true
        try await shell.assertText("Review 1 lab result")
        _ = oldSave()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(shell.requests.filter { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true }.count, before)
        XCTAssertFalse(shell.containsText(PANEL_SAVED_REVIEW_OPEN) || shell.containsText(PANEL_SAVED))
    }
    func testOwnedInboxHistoryWaitsForResolutionAndSurvivesReceivingOff() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [], operatorFlags: ["email_in": false])
        defer { shell.close() }
        let enabled = try base(shell); let owner = Owner(enabled)
        let initial = RecoveryURLProtocol.count("/inbox")
        for (index, session) in try variants(enabled, "email_in").enumerated() {
            owner.session = session
            await mount(shell, owner) { s in AnyView(InboxScreen(repo: shell.fixture.repository, session: s,
                onOpenItem: { _ in }, onOpenHelp: {})) }
            if index >= 1 { try await waitUntil { RecoveryURLProtocol.count("/inbox") == initial + index } }
            XCTAssertEqual(RecoveryURLProtocol.count("/inbox"), initial + index)
        }
    }

    func testExtractionDirectLeafRespectsFiveStates() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let enabled = owner.session
        let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
        for (index, session) in try variants(enabled, "lab_extraction").enumerated() {
            owner.session = session
            await mount(shell, owner) { current in AnyView(ExtractSection(repo: shell.fixture.repository,
                session: current, currentSession: { owner.session }, documentId: doc.id, documentLabel: doc.displayName,
                doc: doc, editable: true)) }
            if index == 4 { try await waitUntil { RecoveryURLProtocol.count("/lab-extract") == 1 } }
            XCTAssertEqual(RecoveryURLProtocol.count("/extract"), index == 4 ? 1 : 0)
            XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), index == 4 ? 1 : 0)
        }
    }
    func testLabsOffPreservesIndependentMeasurementPreview() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        owner.session.featureFlags["labs"] = false
        let panelsBefore = RecoveryURLProtocol.count("/lab-panels")
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await waitUntil { RecoveryURLProtocol.count("/extract") == 1 }
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-extract"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-panels"), panelsBefore)
    }
    func testRetainedManualPanelSaveCannotFollowAnotherDocument() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
        final class DocumentOwner: ObservableObject { @Published var doc: DocumentOut; init(_ doc: DocumentOut) { self.doc = doc } }
        struct Manual: View {
            @ObservedObject var docs: DocumentOwner
            let shell: SettingsShellHarness
            let owner: Owner
            var body: some View { DocumentLabPanelButton(repo: shell.fixture.repository, fid: "family-1", doc: docs.doc,
                session: owner.session, currentSession: { owner.session }) }
        }
        let docs = DocumentOwner(doc)
        await mount(shell, owner) { _ in AnyView(Manual(docs: docs, shell: shell, owner: owner)) }
        try await shell.activate("Add lab results by hand")
        try await shell.activate("Add analyte")
        try await shell.edit("Analyte name", value: "Synthetic analyte")
        try await shell.edit("Value", value: "135")
        try await shell.assertEnabled("Save results")
        let oldSave = try await shell.retainedAction("Save results")
        var next = doc; next.id = "doc-2"; docs.doc = next
        for _ in 0..<40 { await Task.yield() }
        _ = oldSave()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
    }

    func testRetainedManualPanelSaveRetiresForSameDocumentPrivacyAndScanChanges() async throws {
        for (privateSource, scan) in [(true, "clean"), (false, "pending"), (false, "blocked")] {
            let (shell, owner) = try await extractionShell(); defer { shell.close() }
            let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
            final class DocumentOwner: ObservableObject { @Published var doc: DocumentOut; init(_ doc: DocumentOut) { self.doc = doc } }
            struct Manual: View {
                @ObservedObject var docs: DocumentOwner
                let shell: SettingsShellHarness; let owner: Owner
                var body: some View { DocumentLabPanelButton(repo: shell.fixture.repository, fid: "family-1", doc: docs.doc,
                    session: owner.session, currentSession: { owner.session }) }
            }
            let docs = DocumentOwner(doc)
            await mount(shell, owner) { _ in AnyView(Manual(docs: docs, shell: shell, owner: owner)) }
            try await shell.activate("Add lab results by hand")
            try await shell.activate("Add analyte")
            try await shell.edit("Analyte name", value: "Synthetic analyte")
            try await shell.edit("Value", value: "135")
            try await shell.assertEnabled("Save results")
            let oldSave = try await shell.retainedAction("Save results")
            var changed = doc; changed.exclude_from_processing = privateSource; changed.scan_status = scan; docs.doc = changed
            for _ in 0..<40 { await Task.yield() }
            _ = oldSave()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
            docs.doc = doc
            for _ in 0..<40 { await Task.yield() }
            _ = oldSave()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
        }
    }

    func testManualSourcePanelRequiresLiveFlagsEvenWhenConnectionReportsOnline() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        OfflineState.shared.markOnline()
        let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
        await mount(shell, owner) { s in AnyView(DocumentLabPanelButton(repo: shell.fixture.repository,
            fid: "family-1", doc: doc, session: s, currentSession: { owner.session })) }
        try await shell.activate("Add lab results by hand")
        try await shell.activate("Add analyte")
        try await shell.edit("Analyte name", value: "Synthetic analyte")
        try await shell.edit("Value", value: "135")
        try await shell.assertEnabled("Save results")
        let oldSave = try await shell.retainedAction("Save results")
        owner.session.featureFlagsLive = false
        for _ in 0..<40 { await Task.yield() }
        _ = oldSave()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
        owner.session.featureFlagsLive = true
        try await shell.assertEnabled("Add lab results by hand")
        _ = oldSave()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
        owner.session.featureFlagsLive = false
        await mount(shell, owner) { s in AnyView(DocumentLabPanelButton(repo: shell.fixture.repository,
            fid: "family-1", doc: doc, session: s, currentSession: { owner.session })) }
        try await shell.assertDisabled("Add lab results by hand")
        let disabledOpen = try await shell.retainedAction("Add lab results by hand")
        _ = disabledOpen()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("Record test results"))
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
    }

    func testRetainedExtractedPanelSaveRetiresForSameDocumentPrivacyAndScanChanges() async throws {
        for (privateSource, scan) in [(true, "clean"), (false, "pending"), (false, "blocked")] {
            let (shell, owner) = try await extractionShell(); defer { shell.close() }
            let doc = try XCTUnwrap(JSONDecoder().decode([DocumentOut].self, from: Data(documentBody.utf8)).first)
            RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L","label":"Haemoglobin","context":"Synthetic report"}]}"#))
            final class DocumentOwner: ObservableObject { @Published var doc: DocumentOut; init(_ doc: DocumentOut) { self.doc = doc } }
            struct Review: View {
                @ObservedObject var docs: DocumentOwner
                let shell: SettingsShellHarness; let owner: Owner
                var body: some View { ExtractSection(repo: shell.fixture.repository, session: owner.session,
                    currentSession: { owner.session }, documentId: docs.doc.id, documentLabel: docs.doc.displayName, doc: docs.doc) }
            }
            let docs = DocumentOwner(doc)
            await mount(shell, owner) { _ in AnyView(Review(docs: docs, shell: shell, owner: owner)) }
            try await shell.activate("Review 1 lab result")
            try await shell.assertEnabled("Save results")
            let oldSave = try await shell.retainedAction("Save results")
            var changed = doc; changed.exclude_from_processing = privateSource; changed.scan_status = scan; docs.doc = changed
            for _ in 0..<40 { await Task.yield() }
            _ = oldSave()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
            docs.doc = doc
            try await shell.assertText("Review 1 lab result")
            _ = oldSave()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && $0.url?.path.hasSuffix("/lab-panels") == true })
            XCTAssertFalse(shell.containsText(PANEL_SAVED_REVIEW_OPEN) || shell.containsText(PANEL_SAVED))
        }
    }
    func testCatalogueDropsHeldResultsAfterTitleChangeAndDismissal() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let owner = Owner(try base(shell)); let clock = DebounceClock(); let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/condition-catalog", .init(body: #"{"concepts":[{"label":"Retired asthma suggestion","icd10":"J45","category":"Condition"}]}"#, gate: held), .init(body: #"{"concepts":[]}"#))
        await mount(shell, owner) { session in AnyView(AddRecordDialog(memberId: "member-1", repo: shell.fixture.repository,
            familyId: "family-1", session: session, currentSession: { owner.session }, onDismiss: {}, onSave: { _, _ in },
            preferredTaxonomy: "icd10", defaultTitle: "asthma").environment(\.conditionCatalogDelay, { try await clock.delay($0) })) }
        try await waitUntil { !clock.pending.isEmpty }; clock.advance()
        try await waitUntil { held.isPending }
        try await shell.edit("Title", value: "diabetes")
        held.release()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("Retired asthma suggestion"))
        shell.window.rootViewController = UIHostingController(rootView: Text("Editor closed"))
        clock.advance()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/condition-catalog"), 1)
    }
    /// The header's switcher changes whose history it is, until the page is left; coming back selects
    /// the subject again. Twin: Android FamilyHistorySubjectTest.
    func testTheHistoryPageFollowsTheSwitcherWhileItShows() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "family", hidden: []); defer { shell.close() }
        let session = try base(shell); let owner = Owner(session); let person = ActivePerson.shared
        person.bindScope(PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId))
        person.memberId = "member-1"
        defer { person.clear() }
        func root() -> String? {
            RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/family-history") == true }
                .flatMap { URLComponents(url: $0.url!, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "root_member_id" }?.value }
        }
        let path = HistoryPath()
        await mount(shell, owner) { s in AnyView(HistoryStack(path: path, repo: shell.fixture.repository, session: s)) }
        try await waitUntil { root() == "member-1" }
        person.memberId = "member-2"
        try await waitUntil { root() == "member-2" }
        path.routes = ["relative"]
        try await shell.assertText("A page over the history")
        person.memberId = "member-1"
        for _ in 0..<40 { await Task.yield() }
        path.routes = []
        try await waitUntil { person.memberId == "member-2" }
        XCTAssertEqual(root(), "member-2")
    }
    /// A refused read hides what the other reads brought. Twin: Android FamilyHistoryAuthorizationOwner.
    func testARefusedFamilyHistoryReadShowsNoProtectedSection() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/family-history", .init(status: 403, body: #"{"detail":"Forbidden"}"#))
        await mount(shell, owner) { s in AnyView(FamilyHistoryScreen(repo: shell.fixture.repository, session: s)) }
        try await shell.assertText("Access to this family history was rejected. Try again before showing protected family records.")
        XCTAssertFalse(shell.containsText("Shared family history"))
        XCTAssertFalse(shell.containsText("Your hereditary risk"))
    }
    /// A captive portal answers for DossierMD with its own page: one failed read, not a refusal.
    func testACaptivePortalPageKeepsTheOtherFamilyHistorySections() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let owner = Owner(try base(shell))
        RecoveryURLProtocol.route("/family-history", .init(status: 403, contentType: "text/html", body: "<html>Sign in</html>"))
        await mount(shell, owner) { s in AnyView(FamilyHistoryScreen(repo: shell.fixture.repository, session: s)) }
        try await shell.assertText("Your hereditary risk")
        // The failed read feeds two sections, and each says so with its own Try again.
        try await shell.assertText(emergencySectionError("the hereditary conditions in this family"))
        try await shell.assertText(LIST_READ_ERROR)
        XCTAssertFalse(shell.containsText("Access to this family history was rejected. Try again before showing protected family records."))
    }
    func testStandaloneFamilyHistoryRespectsFiveStates() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let enabled = try base(shell); let owner = Owner(enabled)
        let before = RecoveryURLProtocol.count("/family-history")
        for (index, session) in try variants(enabled, "family_history").enumerated() {
            owner.session = session
            await mount(shell, owner) { s in AnyView(FamilyHistoryScreen(repo: shell.fixture.repository, session: s)) }
            if index == 4 { try await waitUntil { RecoveryURLProtocol.count("/family-history") == before + 1 } }
            XCTAssertEqual(RecoveryURLProtocol.count("/family-history"), before + (index == 4 ? 1 : 0))
        }
    }
    func testOtherClinicalRoutesRespectFiveStates() async throws {
        for (route, flag, path) in [("documents", "documents", "/documents"), ("labs/member-1", "labs", "/lab-panels"), ("genetics", "genetics", "/genetic-variants"), ("document/doc-1", "documents", "/documents/doc-1"), ("collection/col-1", "documents", "/collections/col-1")] {
            try await routeMatrix(route, flag: flag, suffix: path)
        }
    }

    private struct PreviewFixtures: Decodable {
        struct Row: Decodable { let source_preview: SourcePreviewOut; let explanation: ExplanationOut }
        let cases: [Row]
    }
    private func previewBody(_ kind: SourceKind, _ id: String) throws -> String {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_explanations_v1", withExtension: "json"))
        var preview = try ExplanationJSONCodec.decode(PreviewFixtures.self, from: Data(contentsOf: url)).cases[0].source_preview
        var source = try XCTUnwrap(preview.source)
        source.family_id = "family-1"; source.member_id = "member-1"; source.source = SourceRef(id: id, kind: kind)
        source.title = "Synthetic original"; source.occurred_on = "2026-10-16"
        for index in source.blocks.indices { source.blocks[index].source = source.source }
        preview.source = source; preview.latest_result_id = nil; preview.latest_comparison_result_id = nil; preview.latest_historical_result_id = nil
        return String(decoding: try ExplanationJSONCodec.encode(preview), as: UTF8.self)
    }
    func testEarlierDocumentPickerRetiresCapturedActionAcrossOffAndOn() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
        let owner = Owner(enabled)
        RecoveryURLProtocol.route("/record-explanations/sources/record/record-1", .init(body: try previewBody(.record, "record-1")))
        RecoveryURLProtocol.route("/record-explanations/sources/document/doc-1", .init(body: try previewBody(.document, "doc-1")))
        RecoveryURLProtocol.route("/documents", .init(body: documentBody))
        RecoveryURLProtocol.route("/records", .init(body: #"[{"id":"record-1","member_id":"member-1","record_type":"condition","title":"Synthetic current condition"}]"#))
        await mount(shell, owner) { session in AnyView(RecordExplanation(repo: shell.fixture.repository,
            session: session, source: SourceRef(id: "record-1", kind: .record))) }
        try await shell.activate("Compare with an earlier record")
        let oldChoice = try await shell.retainedAction("report.txt")
        owner.session.featureFlags["documents"] = false
        for _ in 0..<40 { await Task.yield() }
        _ = oldChoice()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/record-explanations/sources/document/doc-1"), 0)
        owner.session.featureFlags["documents"] = true
        for _ in 0..<40 { await Task.yield() }
        _ = oldChoice()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count("/record-explanations/sources/document/doc-1"), 0)
        try await shell.activate("Compare with an earlier record")
        try await shell.activate("report.txt")
        try await waitUntil { RecoveryURLProtocol.count("/record-explanations/sources/document/doc-1") == 1 }
        assertRequest("/record-explanations/sources/document/doc-1", count: 1)
    }
    func testExplanationOriginalsRespectSourceDomainsInFiveStates() async throws {
        for (kind, flag) in [(SourceKind.document, "documents"), (.lab_panel, "labs"), (.record, "record_explanations")] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
            let owner = Owner(enabled)
            let path = "/record-explanations/sources/\(kind.rawValue)/source-1"
            RecoveryURLProtocol.route(path, .init(body: try previewBody(kind, "source-1")))
            RecoveryURLProtocol.route("/documents/source-1", .init(body: #"{"id":"source-1","member_id":"member-1","filename":"report.txt","content_type":"text/plain","document_type":"lab","scan_status":"clean"}"#))
            for (index, session) in try variants(enabled, flag).enumerated() {
                owner.session = session
                await mount(shell, owner) { s in AnyView(RecordExplanationOriginal(repo: shell.fixture.repository,
                    session: s, source: SourceRef(id: "source-1", kind: kind), member: "member-1", ownerId: nil, owner: nil,
                    offline: false, pending: false, refreshKey: "", onDenied: {})) }
                if index == 4 { try await waitUntil { RecoveryURLProtocol.count(path) == 1 } }
                XCTAssertEqual(RecoveryURLProtocol.count(path), index == 4 ? 1 : 0)
            }
        }
    }

    func testOriginalRetryRetiresAcrossAvailabilityChangesAndPreservesSavedPassages() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
        let owner = Owner(enabled), ref = SourceRef(id: "source-1", kind: .document)
        let path = "/record-explanations/sources/document/source-1"
        RecoveryURLProtocol.route(path, .init(failure: .notConnectedToInternet))
        await mount(shell, owner) { s in AnyView(RecordExplanationOriginal(repo: shell.fixture.repository,
            session: s, source: ref, member: "member-1", ownerId: nil, owner: nil,
            offline: false, pending: false, refreshKey: "", onDenied: {})) }
        let oldRetry = try await shell.retainedAction("Retry original")
        owner.session.featureFlags["documents"] = false
        try await shell.assertText("Checking access…") // The change is on screen before it is undone.
        _ = oldRetry()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count(path), 1)
        owner.session.featureFlags["documents"] = true
        try await shell.assertText("Retry original")
        let restored = RecoveryURLProtocol.count(path)
        XCTAssertEqual(restored, 2)
        _ = oldRetry()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertEqual(RecoveryURLProtocol.count(path), restored)
        try await shell.activate("Retry original")
        try await waitUntil { RecoveryURLProtocol.count(path) == restored + 1 }
        owner.session.featureFlagsLive = false
        for _ in 0..<40 { await Task.yield() }
        let beforeHistorical = RecoveryURLProtocol.count(path)
        await mount(shell, owner) { s in AnyView(RecordExplanationOriginal(repo: shell.fixture.repository,
            session: s, source: ref, member: "member-1", ownerId: nil, owner: nil,
            offline: false, pending: false, refreshKey: "", onDenied: {})) }
        XCTAssertEqual(RecoveryURLProtocol.count(path), beforeHistorical)
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_explanations_v1", withExtension: "json"))
        var saved = try ExplanationJSONCodec.decode(PreviewFixtures.self, from: Data(contentsOf: url)).cases[0].explanation
        var source = try XCTUnwrap(saved.result?.sources.first)
        source.family_id = "family-1"; source.member_id = "member-1"; source.source = ref
        for index in source.blocks.indices { source.blocks[index].source = ref }
        saved.result!.sources = [source]
        owner.session.featureFlags["documents"] = false
        await mount(shell, owner) { s in AnyView(RecordExplanationOriginal(repo: shell.fixture.repository,
            session: s, source: ref, member: "member-1", ownerId: saved.id, owner: saved,
            offline: true, pending: false, refreshKey: "", onDenied: { XCTFail("An authorized saved copy was denied") })) }
        try await shell.assertText("Saved selected passages — not a current complete original")
        XCTAssertEqual(RecoveryURLProtocol.count(path), beforeHistorical)
    }

    func testPrimaryExplanationDiscoveryRespectsSourceDomainsInFiveStates() async throws {
        for (kind, flag) in [(SourceKind.document, "documents"), (.lab_panel, "labs"), (.record, "record_explanations")] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
            let owner = Owner(enabled)
            let path = "/record-explanations/sources/\(kind.rawValue)/source-1"
            RecoveryURLProtocol.route(path, .init(body: try previewBody(kind, "source-1")))
            for (index, session) in try variants(enabled, flag).enumerated() {
                owner.session = session
                await mount(shell, owner) { s in AnyView(RecordExplanation(repo: shell.fixture.repository,
                    session: s, source: SourceRef(id: "source-1", kind: kind))) }
                if index == 4 { try await shell.assertText("Using this record") }
                XCTAssertEqual(RecoveryURLProtocol.count(path), index == 4 ? 1 : 0)
            }
            assertRequest(path, count: 1)
        }
    }

    func testPrimaryExplanationGenerateRetiresCallbackAcrossSourceOffAndOn() async throws {
        for (kind, flag) in [(SourceKind.document, "documents"), (.lab_panel, "labs")] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
            let owner = Owner(enabled)
            RecoveryURLProtocol.route("/record-explanations/sources/\(kind.rawValue)/source-1", .init(body: try previewBody(kind, "source-1")))
            RecoveryURLProtocol.route("/record-explanations", .init(status: 503))
            await mount(shell, owner) { s in AnyView(RecordExplanation(repo: shell.fixture.repository,
                session: s, source: SourceRef(id: "source-1", kind: kind))) }
            let label = "Read original text and details"
            let oldGenerate = try await shell.retainedAction(label)
            owner.session.featureFlags[flag] = false
            for _ in 0..<40 { await Task.yield() }
            _ = oldGenerate()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertEqual(RecoveryURLProtocol.count("/record-explanations"), 0)
            owner.session.featureFlags[flag] = true
            try await shell.assertText("Using this record")
            _ = oldGenerate()
            for _ in 0..<40 { await Task.yield() }
            XCTAssertEqual(RecoveryURLProtocol.count("/record-explanations"), 0)
            try await shell.activate(label)
            try await waitUntil { RecoveryURLProtocol.count("/record-explanations") == 1 }
            let request = try XCTUnwrap(shell.requests.first { $0.url?.path.hasSuffix("/record-explanations") == true })
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertTrue(request.url!.path.contains("/families/family-1/"))
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: shell.body(request)) as? [String: Any])
            let source = try XCTUnwrap(body["source"] as? [String: Any])
            XCTAssertEqual(source["kind"] as? String, kind.rawValue)
            XCTAssertEqual(source["id"] as? String, "source-1")
        }
    }

    func testSavedPrimaryCopyRemainsLocalWhenLiveSourceIsUnavailable() async throws {
        for (kind, flag) in [(SourceKind.document, "documents"), (.lab_panel, "labs")] {
            let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
            var enabled = try base(shell); enabled.featureFlags["record_explanations"] = true
            let owner = Owner(enabled)
            let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_explanations_v1", withExtension: "json"))
            var out = try ExplanationJSONCodec.decode(PreviewFixtures.self, from: Data(contentsOf: url)).cases[0].explanation
            let ref = SourceRef(id: "saved-source", kind: kind)
            var source = try XCTUnwrap(out.result?.sources.first)
            source.family_id = "family-1"; source.member_id = "member-1"; source.source = ref
            for index in source.blocks.indices { source.blocks[index].source = ref }
            out.result!.sources = [source]
            let vault = shell.fixture.vault
            try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
            for var unavailable in try variants(enabled, flag) {
                unavailable.featureFlagsLive = false
                owner.session = unavailable
                await mount(shell, owner) { s in AnyView(RecordExplanation(repo: shell.fixture.repository, session: s, source: ref)) }
                try await shell.assertText(SAVED_EXPLANATION_BANNER)
                XCTAssertFalse(shell.containsText("Using this record"),
                    "\(kind) \(unavailable.flagResolution) off=\(unavailable.featureFlags[flag] == false) hidden=\(unavailable.me.hidden_features) — requests: \(shell.requests.map { $0.url?.path ?? "" })")
                // The shell's background vault sweep revalidates saved ids (cache-status) whatever
                // screen is open; that is not this screen reaching for the live source.
                XCTAssertFalse(shell.requests.contains { $0.url?.path.contains("/record-explanations/") == true && $0.url?.path.hasSuffix("/cache-status") == false },
                    "\(kind) \(unavailable.flagResolution) — live explanation requests: \(shell.requests.compactMap { r in r.url.flatMap { $0.path.contains("/record-explanations/") ? "\(r.httpMethod ?? "GET") \($0.path)?\($0.query ?? "")" : nil } })")
            }
            XCTAssertNotNil(try RecordExplanationCache(vault).primary(vault.scopeStamp(), ref))
        }
    }

    func testSelfHiddenLabsRestoresThroughTheActualShell() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: ["labs"])
        defer { shell.close() }
        guard case .LoggedIn(let session) = shell.vm.auth else { return XCTFail("No accepted session") }
        shell.vm.onAppBackgrounded(); OfflineState.shared.markOnline()
        var restored = session.me; restored.hidden_features = []
        // The app can read the profile in the background too, so the change follows its PATCH.
        RecoveryURLProtocol.route("/me", .init(body: String(decoding: try JSONEncoder().encode(session.me), as: UTF8.self)))
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: String(decoding: try JSONEncoder().encode(restored), as: UTF8.self)))
        let before = RecoveryURLProtocol.count("/lab-panels")
        shell.go("labs/member-1")
        let label = try XCTUnwrap(HIDEABLE_FEATURES.first { $0.key == "labs" }?.label)
        try await shell.assertText("\(label) is switched off")
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-panels"), before)
        try await shell.activate("Turn \(label) on")
        try await waitUntil { shell.confirmedHidden.isEmpty && RecoveryURLProtocol.count("/lab-panels") == before + 1 }
        let patch = try XCTUnwrap(shell.requests.first { $0.httpMethod == "PATCH" && $0.url?.path.hasSuffix("/me") == true })
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: shell.body(patch)) as? [String: Any])
        XCTAssertEqual(body["hidden_features"] as? [String], [])
    }
    func testPolicy404OnRealGeneticsRouteKeepsSessionVaultAndQueue() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: [], operatorFlags: ["genetics": true])
        defer { shell.close() }
        let vault = shell.fixture.vault
        XCTAssertTrue(vault.write("user-1", "family-1", VaultDatasets.RECORDS, #"{"rows":[],"complete":true}"#), "The vault has no owner yet, so nothing was saved")
        let queue = vault.queue("user-1")
        try queue.enqueueNow(.init(idempotencyKey: "s07-policy-kept", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1, failureStatus: 409))
        RecoveryURLProtocol.route("/genetic-variants", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        shell.go("genetics")
        try await waitUntil { RecoveryURLProtocol.count("/genetic-variants") == 1 }
        for _ in 0..<40 { await Task.yield() }
        guard case .LoggedIn = shell.vm.auth else { return XCTFail("A product-policy 404 ended the session") }
        XCTAssertTrue(shell.fixture.repository.hasSession())
        // A refresh may have saved it again, with its keys in any order.
        let saved = try JSONDecoder().decode(RecordsSnapshot.self, from: Data(XCTUnwrap(vault.read("user-1", "family-1", VaultDatasets.RECORDS)?.json).utf8))
        XCTAssertTrue(saved.rows.isEmpty && saved.complete)
        let pending = await queue.snapshot()
        XCTAssertTrue(pending.contains { $0.idempotencyKey == "s07-policy-kept" })
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
    }
    func testMissingOfflineFlagsOffersActualAvailabilityRetryWithoutLosingHistory() async throws {
        RecoveryURLProtocol.reset(); OfflineState.shared.markOnline()
        ActivePerson.shared.clear(); PendingNav.shared.route = nil
        let fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        var me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Saved account").utf8))
        me.disclaimer_acknowledged_at = "2026-10-16T12:00:00Z"
        let meBody = String(decoding: try JSONEncoder().encode(me), as: UTF8.self)
        fixture.vault.setActiveScope("user-1", "family-1")
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, meBody)
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEMBERS, #"[{"id":"member-1","display_name":"Saved person","is_self":true,"journal_visibility":"private"}]"#)
        fixture.vault.write("user-1", "family-1", VaultDatasets.RECORDS, #"{"rows":[],"complete":true}"#)
        let queue = fixture.vault.queue("user-1")
        try queue.enqueueNow(.init(idempotencyKey: "s07-missing-flags-kept", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1, failureStatus: 409))
        RecoveryURLProtocol.configure(status: 503)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn(let s) = vm.auth { return s.flagResolution == .error }; return false }
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = UIHostingController(rootView: LiveSettingsShell(vm: vm).environmentObject(vm).environment(\.scenePhase, .inactive))
        window.makeKeyAndVisible(); window.layoutIfNeeded()
        let shell = SettingsShellHarness(fixture: fixture, vm: vm, window: window)
        defer { shell.close() }
        shell.go("labs/member-1")
        try await shell.assertText("Couldn't check which pages are available. Try again.")
        XCTAssertEqual(RecoveryURLProtocol.count("/lab-panels"), 0)
        let flags = RecoveryResponseGate()
        RecoveryURLProtocol.route("/me", .init(body: meBody))
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Saved person","is_self":true,"journal_visibility":"private"}]"#))
        RecoveryURLProtocol.route("/usage", .init(body: "{}"))
        RecoveryURLProtocol.route("/feature-flags", .init(status: 503, gate: flags))
        vm.onAppForegrounded()
        try await waitUntil { flags.isPending }
        flags.release()
        try await waitUntil { if case .LoggedIn(let s) = vm.auth { return s.flagResolution == .error }; return false }
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"labs":true}"#))
        RecoveryURLProtocol.route("/lab-panels", .init(body: "[]"))
        RecoveryURLProtocol.route("/lab-catalog", .init(body: #"{"panels":[],"analytes":[]}"#))
        let before = RecoveryURLProtocol.count("/feature-flags")
        try await shell.activate("Try again")
        try await waitUntil { if case .LoggedIn(let s) = vm.auth { return s.flagResolution == .resolved && RecoveryURLProtocol.count("/feature-flags") > before }; return false }
        XCTAssertTrue(fixture.repository.hasSession())
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.RECORDS))
        let pending = await queue.snapshot()
        XCTAssertTrue(pending.contains { $0.idempotencyKey == "s07-missing-flags-kept" })
    }

    func testScreeningDropsHeldRiskAfterFamilySwitch() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let enabled = try base(shell); let owner = Owner(enabled); let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"birth_year":1960,"sex":"female","journal_visibility":"private"}]"#))
        RecoveryURLProtocol.route("/hereditary-risk", .init(body: #"[{"title":"Breast cancer","degree":1,"relative_name":"Retired family risk"}]"#, gate: held), .init(body: "[]"))
        await mount(shell, owner) { s in AnyView(ScreeningScreen(repo: shell.fixture.repository, session: s, preselectMemberId: "member-1")) }
        try await waitUntil { held.isPending }
        owner.session = Session(me: enabled.me, activeFamilyId: "family-2", selfMemberId: "member-1", featureFlags: enabled.featureFlags,
            role: enabled.role, usage: enabled.usage, featureFlagsLive: true, flagResolution: .resolved)
        for _ in 0..<40 { await Task.yield() }
        held.release()
        try await waitUntil { shell.requests.contains { $0.url?.path.hasSuffix("/families/family-2/members/member-1/hereditary-risk") == true } }
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("A first-degree relative has a related condition — guidelines often suggest starting earlier; discuss timing with your doctor."))
    }
    func testOwnedInboxDetailAndPartUseCoreReadinessInFiveStates() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        let enabled = try base(shell); let owner = Owner(enabled)
        let itemPath = "/inbox/item-1", partPath = "/inbox/item-1/parts/part-1"
        RecoveryURLProtocol.route(itemPath, .init(body: #"{"id":"item-1","status":"ready","received_at":"2026-10-16T12:00:00Z","expires_at":"2026-11-16T12:00:00Z","subject":"Synthetic owned history","parts":[{"part_id":"part-1","filename":"Synthetic.txt","content_type":"text/plain","kind":"attachment"}]}"#))
        RecoveryURLProtocol.route(partPath, .init(contentType: "text/plain", body: "Synthetic attachment"))
        for (index, session) in try variants(enabled, "email_in").enumerated() {
            owner.session = session
            await mount(shell, owner) { s in AnyView(InboxItemScreen(repo: shell.fixture.repository, session: s, itemId: "item-1", onDone: {})) }
            if index >= 1 {
                try await shell.activate("Preview Synthetic.txt")
                try await waitUntil { RecoveryURLProtocol.count(partPath) == index }
            }
            XCTAssertEqual(RecoveryURLProtocol.count(itemPath), index)
            XCTAssertEqual(RecoveryURLProtocol.count(partPath), index)
        }
        assertRequest(partPath, count: 4)
    }

    func testViewerPreviewHasNoImportOrPanelSaveAction() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        owner.session.role = "viewer"
        RecoveryURLProtocol.route("/extract", .init(body: #"{"member_id":"member-1","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Synthetic report"}]}"#))
        await mount(shell, owner) { s in AnyView(ParseDocumentScreen(repo: shell.fixture.repository,
            session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")) }
        try await shell.assertText("Preview of the readings detected in this document.")
        XCTAssertEqual(RecoveryURLProtocol.count("/extract"), 1)
        XCTAssertFalse(shell.containsText("Import 1 reading(s)"))
        XCTAssertFalse(shell.containsText("Add lab results by hand"))
        XCTAssertFalse(shell.requests.contains { $0.httpMethod == "POST" && ($0.url?.path.hasSuffix("/measurements") == true || $0.url?.path.hasSuffix("/lab-panels") == true) })
    }
    func testHeldLabPreviewCannotSeedAfterWrappedReviewUnmounts() async throws {
        let (shell, owner) = try await extractionShell(); defer { shell.close() }
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/lab-extract", .init(body: #"{"member_id":"member-1","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L"}]}"#, gate: held))
        await mount(shell, owner) { s in AnyView(RequireFlag("lab_extraction", session: s, vm: shell.vm,
            onRedirect: {}, onManageFeatures: {}) {
                ParseDocumentScreen(repo: shell.fixture.repository, session: s, currentSession: { owner.session }, preselectDocumentId: "doc-1")
            }) }
        try await waitUntil { held.isPending }
        owner.session.featureFlags["lab_extraction"] = false
        for _ in 0..<40 { await Task.yield() }
        held.release()
        for _ in 0..<40 { await Task.yield() }
        XCTAssertFalse(shell.containsText("Review 1 lab result"))
        XCTAssertFalse(shell.containsText("Record test results"))
        XCTAssertFalse(shell.containsText(PANEL_SAVED_REVIEW_OPEN) || shell.containsText(PANEL_SAVED))
    }
    func testResolvedOperatorOffConcealsDocumentSecondaryRoutes() async throws {
        let shell = try await SettingsShellHarness.open(usageCase: "solo", hidden: []); defer { shell.close() }
        var session = try base(shell); session.featureFlags["documents"] = false
        let owner = Owner(session)
        for route in ["documents", "document/doc-1", "collection/col-1", "extract/doc-1"] {
            var redirects: [String] = []
            await mount(shell, owner) { s in AnyView(RouteView(route: route, session: s,
                navigate: { _ in }, goTop: { redirects.append($0) }, notifChanged: {})) }
            try await waitUntil { !redirects.isEmpty }
            XCTAssertEqual(redirects, [Dest.Me.route])
            XCTAssertFalse(shell.containsText("Automatic suggestions aren't available here. You can add lab results by hand."))
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/documents/doc-1"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/collections/col-1"), 0)
    }

}
