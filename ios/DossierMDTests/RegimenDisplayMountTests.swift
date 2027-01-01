import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

@MainActor private final class ReminderOwner: ObservableObject {
    @Published var session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya"), activeFamilyId: "family-1", selfMemberId: "mem-1", role: "owner")
    @Published var unlocked = true
    @Published var linked = true
}
@MainActor private struct ReminderMount: View {
    @ObservedObject var owner: ReminderOwner
    let repo: DossierMDRepository
    var calendar = false
    var body: some View {
        if calendar {
            CalendarScreen(repo: repo, session: owner.session, onOpenReminders: {}, unlocked: owner.unlocked)
        } else {
            RemindersScreen(repo: repo, session: owner.session, unlocked: owner.unlocked, todayDate: "2026-09-07")
        }
    }
}
@MainActor private struct DetailsFeedbackMount: View {
    @ObservedObject var owner: ReminderOwner
    let repo: DossierMDRepository
    var body: some View {
        RegimenDisplayOwner(repo: repo, session: owner.session) { _ in
            RegimenDisplayFeedback(hasLinkedRegimen: owner.linked)
            Text("Visible content")
        }
    }
}
// TWIN: Android ReminderPrivateDisplayTest / web RegimenDisplayMounts.test.tsx.
@MainActor final class RegimenDisplayMountTests: XCTestCase {
    private func labels(in root: NSObject) -> [String] {
        var values: [String] = [], visited = Set<ObjectIdentifier>()
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            if let label = object.accessibilityLabel { values.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count { if let child = object.accessibilityElement(at: index) as? NSObject { collect(child) } }
            }
        }
        collect(root); return values
    }
    private func awaitLabel(_ text: String, in view: UIView, present: Bool = true) async {
        let deadline = Date().addingTimeInterval(30)
        while labels(in: view).contains(where: { $0.contains(text) }) != present && Date() < deadline {
            view.layoutIfNeeded(); await Task.yield()
        }
        XCTAssertEqual(labels(in: view).contains { $0.contains(text) }, present, text)
    }
    private func install(_ kind: String = "medication", status: Int = 200, contentType: String = "application/json", gate: RecoveryResponseGate? = nil,
                         supplements: (() -> RepoStubURLProtocol.Reply)? = nil, events: String? = nil,
                         hidePast: Bool = false) -> (TokenStore, DossierMDRepository) {
        let tokens = TokenStore()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if path.hasSuffix("/supplements") {
                if let supplements { return supplements() }
                return .init(status: status, contentType: contentType, body: """
                [{"id":"m1","member_id":"mem-1","kind":"\(kind)","name":"Zinnia private name","active":false,"frequency":"daily","exclude_from_processing":true}]
                """, gate: gate)
            }
            let body: String
            // A 401 first renews the sign-in; only a second 401 is a refusal of this record.
            if path.hasSuffix("/auth/refresh") { body = #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"# }
            else if path.hasSuffix("/members") { body = #"[{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Sam"}]"# }
            else if path.hasSuffix("/events") { body = events ?? """
                [{"id":"e1","member_id":"mem-1","supplement_id":"m1","event_type":"supplement","title":"\(kind == "medication" ? "Medication" : "Supplement") reminder","scheduled_for":"2026-09-07","status":"scheduled"},{"id":"public","member_id":"mem-1","event_type":"measurement","title":"Public control","scheduled_for":"2026-09-07","status":"scheduled"}]
                """ }
            else if path.hasSuffix("/usage") { body = "{\"hide_past_reminders\":\(hidePast)}" }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        return (tokens, DossierMDRepository(api: api, rawApi: api, tokens: tokens))
    }
    func testRemindersSelfOtherMissingSelfAndLock() async throws {
        for kind in ["medication", "supplement"] {
            let (tokens, repo) = install(kind)
            defer { tokens.clear(); RepoStubURLProtocol.reset() }
            let owner = ReminderOwner()
            let host = UIHostingController(rootView: ReminderMount(owner: owner, repo: repo))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
            window.rootViewController = host; window.makeKeyAndVisible()
            defer { window.isHidden = true }
            await awaitLabel("Take Zinnia private name", in: host.view)
            await awaitLabel("Kept private", in: host.view)
            for selfId in ["mem-2", nil, "mem-1"] as [String?] {
                owner.session = Session(me: owner.session.me, activeFamilyId: "family-1", selfMemberId: selfId, role: "owner")
                owner.unlocked = selfId != "mem-1"
                await awaitLabel("Zinnia private name", in: host.view, present: false)
                await awaitLabel("Public control", in: host.view)
            }
            XCTAssertFalse(RepoStubURLProtocol.requests.contains { ["POST", "PATCH", "DELETE"].contains($0.request.httpMethod ?? "") })
        }
    }
    func testRemindersCurrentDenialReachesOwnerForJSONAndPortalResponses() async {
        for contentType in ["application/json", "text/html"] {
            // Native isSessionRejected includes captive-portal 403; no destructive logout here.
            let (tokens, repo) = install(status: 403, contentType: contentType)
            defer { tokens.clear(); RepoStubURLProtocol.reset() }
            let host = UIHostingController(rootView: ReminderMount(owner: ReminderOwner(), repo: repo))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
            window.rootViewController = host; window.makeKeyAndVisible()
            defer { window.isHidden = true }
            await awaitLabel("Access to this record was rejected", in: host.view)
            XCTAssertFalse(labels(in: host.view).contains { $0.contains("Public control") || $0.contains("Zinnia private name") })
        }
    }
    func testCalendarAdapterCurrentDenialReachesOwner() async {
        let (tokens, repo) = install(status: 401, contentType: "text/html")
        let host = DecimalFormHost(ReminderMount(owner: ReminderOwner(), repo: repo, calendar: true))
        defer { host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
        do { try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Access to this record was rejected") } } }
        catch { XCTFail("Calendar did not route current denial: \(error)") }
    }
    func testTransientDetailsFailureNeedsVisibleLinkedReminderAndCanRetry() async throws {
        for linked in [false, true] {
            let reply = RegimenRefreshReply(.init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#))
            let publicOnly = #"[{"id":"public","member_id":"mem-1","event_type":"measurement","title":"Public control","scheduled_for":"2026-09-07","status":"scheduled"},{"id":"hidden","member_id":"mem-1","supplement_id":"m1","event_type":"supplement","title":"Hidden past reminder","scheduled_for":"2026-09-01","status":"scheduled"}]"#
            let (tokens, repo) = install(supplements: { reply.get() }, events: linked ? nil : publicOnly, hidePast: true)
            let host = DecimalFormHost(ReminderMount(owner: ReminderOwner(), repo: repo))
            defer { host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Public control") } }
            if linked {
                try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Couldn't load private reminder details.") } }
                reply.set(.init(status: 200, contentType: "application/json", body: #"[{"id":"m1","member_id":"mem-1","kind":"medication","active":true,"frequency":"daily","name":"Recovered private name","exclude_from_processing":true}]"#))
                try await host.activate("Retry")
                try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Recovered private name") } }
            } else {
                try await host.waitFor { RepoStubURLProtocol.requests.contains { $0.request.url?.path.hasSuffix("/supplements") == true } }
                await Task.yield()
                XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Couldn't load private reminder details.") })
                XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Hidden past reminder") })
            }
        }
    }
    func testPrivateDetailsFeedbackDisappearsWhenLinkedRowsAreHidden() async throws {
        let (tokens, repo) = install(status: 503)
        let owner = ReminderOwner()
        let host = DecimalFormHost(DetailsFeedbackMount(owner: owner, repo: repo))
        defer { host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Couldn't load private reminder details.") } }
        owner.linked = false
        try await host.waitFor { !host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Couldn't load private reminder details.") } }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry" })
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Visible content" })
        owner.linked = true
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Couldn't load private reminder details.") } }
    }
    func testMountedRegimenRefreshRenamesDeletesAndRejectsAccess() async throws {
        for calendar in [false, true] {
            let initial = #"[{"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia private name","active":false,"frequency":"daily","exclude_from_processing":true}]"#
            let reply = RegimenRefreshReply(.init(status: 200, contentType: "application/json", body: initial))
            let (tokens, repo) = install(supplements: { reply.get() })
            let host = DecimalFormHost(ReminderMount(owner: ReminderOwner(), repo: repo, calendar: calendar))
            defer { host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Zinnia private name") } }
            reply.set(.init(status: 200, contentType: "application/json", body: initial.replacingOccurrences(of: "Zinnia private name", with: "Updated private name")))
            applyMainShellRealtimeResource("supplements", notifications: {}, reloadSession: {}, measurements: {})
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Updated private name") } }
            XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") })
            reply.set(.init(status: 200, contentType: "application/json", body: "[]"))
            applyMainShellRealtimeResource("supplements", notifications: {}, reloadSession: {}, measurements: {})
            try await host.waitFor { !host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Updated private name") } }
            XCTAssertTrue(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Medication reminder") })
            reply.set(.init(status: 200, contentType: "application/json", body: initial))
            applyMainShellRealtimeResource("supplements", notifications: {}, reloadSession: {}, measurements: {})
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Zinnia private name") } }
            reply.set(.init(status: 403, contentType: "application/json", body: #"{"detail":"refused"}"#))
            applyMainShellRealtimeResource("supplements", notifications: {}, reloadSession: {}, measurements: {})
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Access to this record was rejected") } }
            XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") || ($0.accessibilityLabel ?? "").contains("Public control") })
            XCTAssertFalse(RepoStubURLProtocol.requests.contains { ["POST", "PATCH", "DELETE"].contains($0.request.httpMethod ?? "") })
        }
    }
    func testRegimenRefreshRetiresPendingRead() async throws {
        let gate = RecoveryResponseGate()
        let initial = #"[{"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia private name","active":false,"frequency":"daily","exclude_from_processing":true}]"#
        let reply = RegimenRefreshReply(.init(status: 200, contentType: "application/json", body: initial, gate: gate))
        let (tokens, repo) = install(supplements: { reply.get() })
        let host = DecimalFormHost(ReminderMount(owner: ReminderOwner(), repo: repo))
        defer { gate.release(); host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
        try await host.waitFor { gate.isPending }
        reply.set(.init(status: 200, contentType: "application/json", body: initial.replacingOccurrences(of: "Zinnia private name", with: "Updated private name")))
        applyMainShellRealtimeResource("supplements", notifications: {}, reloadSession: {}, measurements: {})
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Updated private name") } }
        XCTAssertGreaterThan(RepoStubURLProtocol.aborted(pathSuffix: "/supplements"), 0)
        gate.release()
        await Task.yield()
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") })
    }
    func testPendingReminderReadRetiresAtAccountFamilySelfAndLockBoundaries() async throws {
        for boundary in ["account", "family", "self", "lock"] {
            let gate = RecoveryResponseGate()
            let (tokens, repo) = install(gate: gate)
            let owner = ReminderOwner()
            let host = DecimalFormHost(ReminderMount(owner: owner, repo: repo))
            defer { gate.release(); host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
            try await host.waitFor { gate.isPending }
            var me = owner.session.me
            if boundary == "account" { me.id = "new-account" }
            owner.session = Session(me: me, activeFamilyId: boundary == "family" ? "new-family" : "family-1", selfMemberId: nil, role: "owner")
            if boundary == "lock" { owner.unlocked = false }
            try await host.waitFor { RepoStubURLProtocol.aborted(pathSuffix: "/supplements") > 0 }
            gate.release()
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Public control") } }
            XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") })
        }
    }
    func testMeAdapterCurrentDenialReachesOwner() async throws {
        let (tokens, repo) = install(status: 403)
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(MeScreen(vm: vm, session: ReminderOwner().session, onOpenPerson: { _ in },
            onOpenMedications: { _ in }, onOpenSupplements: { _ in }, onOpenAllergies: { _ in },
            onOpenCalendar: { _ in }, onOpenMeasurements: { _ in }, onOpenHistory: { _ in },
            onOpenDocuments: { _ in }, onOpenImmunizations: { _ in }, onOpenDashboard: {}))
        defer { host.close(); vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Access to this record was rejected") } }
    }

    func testNotificationSummaryNeutralAndOpenedPrivateRecordMatchesPerson() async throws {
        let (tokens, repo) = install()
        RepoStubURLProtocol.respond { request in
            let body: String
            if request.url!.path.hasSuffix("/notifications") {
                body = #"[{"id":"n1","member_id":"mem-1","member_name":"Maya","kind":"reminder","event_type":"supplement","supplement_id":"m1","title":"Medication reminder","read":false,"scheduled_for":"2026-09-07"}]"#
            } else if request.url!.path.hasSuffix("/supplements") {
                body = #"[{"id":"m1","member_id":"wrong-person","name":"Wrong record sentinel","active":true},{"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia private name","dose":7.5,"dose_unit":"mg","active":false,"frequency":"daily","exclude_from_processing":true}]"#
            } else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        // The shell's sheet opens over the page, as in the app.
        let session = ReminderOwner().session
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        PendingDose.shared.target = nil
        let host = DecimalFormHost(NotificationsScreen(repo: repo, session: session, onChanged: {}, onNavigate: { _ in })
            .dueDoseSheet(vm, session, [], navigate: { _ in }))
        defer { host.close(); vm.onAppBackgrounded(); PendingDose.shared.target = nil; tokens.clear(); RepoStubURLProtocol.reset() }
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Medication reminder") } }
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") })
        let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Medication reminder") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
        try await host.activate(label)
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Kept private") } }
        XCTAssertTrue(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zinnia private name") })
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Wrong record sentinel") })
        XCTAssertFalse(RepoStubURLProtocol.requests.contains { ["POST", "PATCH"].contains($0.request.httpMethod ?? "") })
    }

}

// URLProtocol reads on its own queue; fixture changes happen on the main actor.
final class RegimenRefreshReply: @unchecked Sendable {
    private let lock = NSLock()
    private var reply: RepoStubURLProtocol.Reply
    init(_ reply: RepoStubURLProtocol.Reply) { self.reply = reply }
    func get() -> RepoStubURLProtocol.Reply { lock.lock(); defer { lock.unlock() }; return reply }
    func set(_ value: RepoStubURLProtocol.Reply) { lock.lock(); defer { lock.unlock() }; reply = value }
}
